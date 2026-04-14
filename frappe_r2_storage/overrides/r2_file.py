"""
frappe_r2_storage.overrides.r2_file
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Drop-in replacement for Frappe's built-in ``File`` document class.

How it works
------------
Frappe's File doctype already has a well-structured ``save_file()`` method.
We override only the three things that touch the filesystem:

1. ``save_file()``      – upload to R2 instead of writing to disk
2. ``delete_file()``    – delete from R2 in addition to (or instead of) disk
3. ``download_file()``  – redirect to CDN / signed URL instead of reading disk

Everything else (metadata, naming, deduplication hash, thumbnail generation …)
is inherited from the Frappe base class untouched.
"""

import logging
import mimetypes
import os

import frappe
from frappe import _
from frappe.core.doctype.file.file import File
from frappe.utils import get_files_path
from werkzeug.wrappers import Response

from frappe_r2_storage.overrides import r2_client

logger = logging.getLogger(__name__)


class R2File(File):
    """
    Frappe File subclass that stores file content in Cloudflare R2.

    Falls back to local storage if:
      - ``use_r2`` is falsy in site_config.json, OR
      - the R2 upload raises an exception (graceful degradation).
    """

    # ------------------------------------------------------------------
    # 1. UPLOAD  –  called by Frappe when a new file is attached
    # ------------------------------------------------------------------

    def save_file(
        self,
        content=None,
        decode=False,
        ignore_existing_file_check=False,
        overwrite=False,
    ):
        """
        Intercept Frappe's save_file().

        If R2 is enabled *and* we have byte content to upload, push to R2
        and set ``self.file_url`` accordingly.  Otherwise delegate to the
        standard Frappe implementation (local disk).
        """
        if not r2_client.is_r2_enabled():
            # R2 not configured – behave exactly like stock Frappe
            return super().save_file(
                content=content,
                decode=decode,
                ignore_existing_file_check=ignore_existing_file_check,
                overwrite=overwrite,
            )

        # ----------------------------------------------------------
        # Resolve raw bytes (Frappe may hand us a str or bytes)
        # ----------------------------------------------------------
        if content is None:
            # No content supplied – could be a URL-only record; let Frappe
            # handle it (it will just store the external URL as-is).
            return super().save_file(
                content=content,
                decode=decode,
                ignore_existing_file_check=ignore_existing_file_check,
                overwrite=overwrite,
            )

        if decode:
            import base64
            if isinstance(content, str):
                content = content.encode("utf-8")
            content = base64.b64decode(content)

        if isinstance(content, str):
            content = content.encode("utf-8")

        # ----------------------------------------------------------
        # Resolve the file name
        # ----------------------------------------------------------
        file_name = self._get_clean_file_name()

        # ----------------------------------------------------------
        # Content-type
        # ----------------------------------------------------------
        content_type, _ = mimetypes.guess_type(file_name)
        content_type = content_type or "application/octet-stream"

        # ----------------------------------------------------------
        # Upload to R2
        # ----------------------------------------------------------
        try:
            r2_client.upload_file(
                content=content,
                file_name=file_name,
                is_private=bool(self.is_private),
                content_type=content_type,
            )
        except Exception as exc:
            logger.error(
                "R2 upload failed for %s – falling back to local storage. Error: %s",
                file_name,
                exc,
            )
            # Graceful fallback: write to local disk via parent class
            return super().save_file(
                content=content,
                decode=False,          # already decoded above
                ignore_existing_file_check=ignore_existing_file_check,
                overwrite=overwrite,
            )

        # ----------------------------------------------------------
        # Set metadata so ERPNext thinks the file is "local"
        # The file_url format /files/<name> is what ERPNext stores in
        # the database and embeds in HTML.  Our download hook (below)
        # intercepts requests to that URL and redirects to R2.
        # ----------------------------------------------------------
        self.file_name = file_name
        self.file_url  = f"/files/{file_name}"   # keeps ERPNext happy
        self.file_size = len(content)

        # Store content hash for deduplication (same as Frappe does)
        self.content_hash = self._compute_hash(content)

        # Mark that this file lives in R2 so delete/serve logic knows
        # We piggyback on the unused ``upload_id`` field to stash the key.
        site   = r2_client.get_site_name()
        folder = "private" if self.is_private else "public"
        self._r2_key = f"{site}/{folder}/{file_name}"   # runtime-only attr

        logger.info(
            "File '%s' stored in R2  key=%s  private=%s",
            file_name,
            self._r2_key,
            bool(self.is_private),
        )

    # ------------------------------------------------------------------
    # 2. SERVE  –  called when a user requests a private file
    # ------------------------------------------------------------------

    def download_file(self):
        """
        Redirect to the appropriate URL instead of streaming bytes from disk.

        For *public* files  → CDN URL (permanent redirect)
        For *private* files → pre-signed R2 URL (temporary, 5-minute TTL)

        This method is invoked by Frappe's web layer when the route
        /private/files/<name> is requested.
        """
        if not r2_client.is_r2_enabled():
            return super().download_file()

        file_name = self.file_name or os.path.basename(self.file_url or "")
        if not file_name:
            frappe.throw(_("Cannot determine file name for download."))

        try:
            if self.is_private:
                redirect_url = r2_client.get_signed_url(file_name, expiry=300)
            else:
                redirect_url = r2_client.get_public_url(file_name)
        except Exception as exc:
            logger.error("R2 URL generation failed for %s: %s", file_name, exc)
            frappe.throw(_("File temporarily unavailable. Please try again later."))

        # Frappe expects download_file() to either return a Response or
        # call frappe.local.response directly.
        frappe.local.response["type"]     = "redirect"
        frappe.local.response["location"] = redirect_url

    # ------------------------------------------------------------------
    # 3. DELETE  –  called by Frappe when the File document is deleted
    # ------------------------------------------------------------------

    def after_delete(self):
        """
        Remove the object from R2 when the File document is deleted.
        Inherits any parent class post-delete logic first.
        """
        super().after_delete()

        if not r2_client.is_r2_enabled():
            return

        file_name = self.file_name or os.path.basename(self.file_url or "")
        if not file_name:
            return

        site   = r2_client.get_site_name()
        folder = "private" if self.is_private else "public"
        key    = f"{site}/{folder}/{file_name}"

        try:
            r2_client.delete_file(key)
        except Exception as exc:
            # Log but don't crash – the DB record is already gone
            logger.error(
                "R2 delete failed for key=%s  error=%s  "
                "(object may need manual cleanup)",
                key,
                exc,
            )

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    def _get_clean_file_name(self) -> str:
        """
        Derive a safe file name, mirroring what Frappe's File class does
        internally so we stay consistent.
        """
        from frappe.utils.file_manager import get_file_name

        # ``self.file_name`` may already be set by the upload handler
        if self.file_name:
            return frappe.utils.file_manager.get_file_name(
                self.file_name, self.content_hash
            ) if self.content_hash else self.file_name

        # Fall back to the original file name passed via the form
        return frappe.utils.file_manager.get_file_name(
            self.file_name or "upload", None
        )

    @staticmethod
    def _compute_hash(content: bytes) -> str:
        import hashlib
        return hashlib.md5(content, usedforsecurity=False).hexdigest()
