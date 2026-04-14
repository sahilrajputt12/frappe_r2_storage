"""
frappe_r2_storage.overrides.r2_client
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Thin boto3 wrapper.  One S3 client is created per site and cached for the
lifetime of the Frappe request (frappe.local).  Nothing exotic here.

Config precedence (highest → lowest)
--------------------------------------
  sites/<site>/site_config.json          ← site-level  (overrides everything)
  sites/common_site_config.json          ← bench-level (shared default)

Frappe merges these automatically in frappe.get_site_config(), so we just
read that merged dict.  The only special case we handle manually is the
`use_r2` flag: a site can explicitly set `"use_r2": 0` to OPT OUT of a
bench-level `"use_r2": 1` (e.g. a dev site that shouldn't touch production
R2 storage).  We detect this by reading the raw site_config.json separately.
"""

import json
import logging
import os

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

import frappe

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------

def _read_raw_site_config() -> dict:
    """
    Read the site's own site_config.json WITHOUT the bench-level defaults
    merged in.  Used only to detect an explicit `use_r2: 0` opt-out.
    """
    try:
        path = os.path.join(
            frappe.get_site_path(), "site_config.json"
        )
        with open(path) as f:
            return json.load(f)
    except Exception:
        return {}


def get_r2_config() -> dict:
    """
    Return the effective R2 configuration for the current site.

    Merge order (site_config wins over common_site_config):
    ┌─────────────────────────────────────────┬──────────────────────────────┐
    │ common_site_config.json (bench default) │ site_config.json (override)  │
    ├─────────────────────────────────────────┼──────────────────────────────┤
    │ use_r2            = 1                   │ use_r2 = 0  → disables R2    │
    │ r2_bucket         = "shared-bucket"     │ r2_bucket = "site-bucket"    │
    │ r2_endpoint       = "https://…"         │ (omit → inherits bench value)│
    │ r2_access_key     = "…"                 │ r2_access_key = "site-key"   │
    │ r2_secret_key     = "…"                 │                              │
    │ r2_public_base_url= "https://cdn.…"     │                              │
    └─────────────────────────────────────────┴──────────────────────────────┘

    frappe.get_site_config() already performs the merge; we use it for all
    keys.  For `use_r2` we additionally check the raw site_config so that
    an explicit `0` at site level always wins, even when bench level is `1`.
    """
    # Merged config (bench defaults + site overrides)
    conf = frappe.get_site_config()

    # Determine the effective `use_r2` flag.
    # If the site explicitly sets use_r2 (any value), that wins.
    # Otherwise fall back to the bench-level value.
    raw_site = _read_raw_site_config()
    if "use_r2" in raw_site:
        # Site has an explicit opinion – honour it (even if it's 0/false)
        enabled = bool(raw_site["use_r2"])
        logger.debug(
            "R2 enabled=%s (set explicitly in site_config.json)", enabled
        )
    else:
        # No site-level override – use the bench default
        enabled = bool(conf.get("use_r2", False))
        logger.debug(
            "R2 enabled=%s (inherited from common_site_config.json)", enabled
        )

    return {
        "enabled":         enabled,
        "bucket":          conf.get("r2_bucket", ""),
        "endpoint":        conf.get("r2_endpoint", ""),
        "access_key":      conf.get("r2_access_key", ""),
        "secret_key":      conf.get("r2_secret_key", ""),
        "public_base_url": conf.get("r2_public_base_url", "").rstrip("/"),
    }


def is_r2_enabled() -> bool:
    return get_r2_config()["enabled"]


# ---------------------------------------------------------------------------
# Client factory (cached per Frappe request via frappe.local)
# ---------------------------------------------------------------------------

def get_s3_client():
    """
    Return a boto3 S3 client for the current site, creating it once per
    request and caching it on frappe.local to avoid repeated instantiation.
    """
    if not hasattr(frappe.local, "_r2_client"):
        cfg = get_r2_config()
        frappe.local._r2_client = boto3.client(
            "s3",
            endpoint_url=cfg["endpoint"],
            aws_access_key_id=cfg["access_key"],
            aws_secret_access_key=cfg["secret_key"],
            config=Config(signature_version="s3v4"),
            region_name="auto",          # R2 uses "auto"
        )
    return frappe.local._r2_client


# ---------------------------------------------------------------------------
# Site name helper  (used as the key prefix for multi-site isolation)
# ---------------------------------------------------------------------------

def get_site_name() -> str:
    return frappe.local.site


# ---------------------------------------------------------------------------
# Core R2 operations
# ---------------------------------------------------------------------------

def upload_file(
    content: bytes,
    file_name: str,
    is_private: bool = False,
    content_type: str = "application/octet-stream",
) -> str:
    """
    Upload *content* to R2 and return the object key.

    Key format:  <site>/<visibility>/<file_name>
        e.g.     site1.example.com/public/logo.png
                 site1.example.com/private/salary_slip.pdf
    """
    cfg     = get_r2_config()
    client  = get_s3_client()
    site    = get_site_name()
    folder  = "private" if is_private else "public"
    key     = f"{site}/{folder}/{file_name}"

    extra_args: dict = {"ContentType": content_type}

    # Public files get a public-read ACL so they can be served via CDN
    # without a signed URL.  Skip ACL if the bucket doesn't support it
    # (R2 ignores ACLs silently, but some S3-compat stores require them).
    if not is_private:
        extra_args["ACL"] = "public-read"

    client.put_object(
        Bucket=cfg["bucket"],
        Key=key,
        Body=content,
        **extra_args,
    )
    logger.info("R2 upload OK  key=%s  size=%d bytes", key, len(content))
    return key


def delete_file(key: str) -> None:
    """Delete an object from R2 by its full key."""
    cfg    = get_r2_config()
    client = get_s3_client()
    try:
        client.delete_object(Bucket=cfg["bucket"], Key=key)
        logger.info("R2 delete OK  key=%s", key)
    except (BotoCoreError, ClientError) as exc:
        logger.error("R2 delete FAILED  key=%s  error=%s", key, exc)
        raise


def get_public_url(file_name: str) -> str:
    """
    Return the CDN URL for a public file.
    e.g.  https://cdn.example.com/site1/public/logo.png
    """
    cfg  = get_r2_config()
    site = get_site_name()
    return f"{cfg['public_base_url']}/{site}/public/{file_name}"


def get_signed_url(file_name: str, expiry: int = 300) -> str:
    """
    Generate a pre-signed URL for a private file (default TTL = 5 min).
    """
    cfg    = get_r2_config()
    client = get_s3_client()
    site   = get_site_name()
    key    = f"{site}/private/{file_name}"

    url = client.generate_presigned_url(
        "get_object",
        Params={"Bucket": cfg["bucket"], "Key": key},
        ExpiresIn=expiry,
    )
    logger.debug("R2 signed URL generated  key=%s  expiry=%ds", key, expiry)
    return url
