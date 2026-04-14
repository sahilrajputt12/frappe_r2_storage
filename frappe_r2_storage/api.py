"""
frappe_r2_storage.api
~~~~~~~~~~~~~~~~~~~~~~
Whitelisted endpoint that Frappe's web layer calls when a user requests
a private file ( /private/files/<filename> ).

Frappe already has its own private-file handler, but by overriding
``download_file()`` on the R2File class we intercept requests at the
doctype level, which is cleaner and requires no URL routing changes.

This module is kept as a convenience for any direct API calls or testing.
"""

import frappe
from frappe import _
from frappe.utils.file_manager import get_file_doc

from frappe_r2_storage.overrides import r2_client


@frappe.whitelist(allow_guest=False)
def get_r2_file_url(file_name: str, expiry: int = 300) -> dict:
    """
    Return a signed URL (private files) or CDN URL (public files) for the
    given *file_name*.

    Usage (from browser / Frappe client):
        frappe.call("frappe_r2_storage.api.get_r2_file_url",
                    { file_name: "salary_slip.pdf" })
    """
    if not r2_client.is_r2_enabled():
        frappe.throw(_("R2 storage is not enabled on this site."))

    # Look up the File document to determine visibility
    doc = frappe.get_doc("File", {"file_name": file_name})
    if not doc:
        frappe.throw(_("File not found: {0}").format(file_name))

    if doc.is_private:
        url = r2_client.get_signed_url(file_name, expiry=int(expiry))
    else:
        url = r2_client.get_public_url(file_name)

    return {"url": url, "is_private": bool(doc.is_private)}


@frappe.whitelist(allow_guest=False)
def r2_storage_status() -> dict:
    """
    Health-check endpoint – returns R2 connectivity status.
    Useful for verifying the configuration without uploading a real file.
    """
    if not r2_client.is_r2_enabled():
        return {"enabled": False, "status": "R2 not configured"}

    try:
        cfg    = r2_client.get_r2_config()
        client = r2_client.get_s3_client()
        # A cheap operation: list at most 1 object to confirm connectivity
        client.list_objects_v2(Bucket=cfg["bucket"], MaxKeys=1)
        return {"enabled": True, "status": "ok", "bucket": cfg["bucket"]}
    except Exception as exc:
        return {"enabled": True, "status": "error", "detail": str(exc)}
