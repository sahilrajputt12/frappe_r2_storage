app_name = "frappe_r2_storage"
app_title = "Frappe R2 Storage"
app_publisher = "Your Company"
app_description = "Replace Frappe/ERPNext local file storage with Cloudflare R2 (S3-compatible)"
app_email = "admin@yourcompany.com"
app_license = "MIT"

# ---------------------------------------------------------------------------
# Override the built-in File doctype with our R2-aware subclass.
# This is the ONLY change needed to redirect all file I/O to R2.
# ---------------------------------------------------------------------------
override_doctype_class = {
    "File": "frappe_r2_storage.overrides.r2_file.R2File"
}

# ---------------------------------------------------------------------------
# Expose the private-file download endpoint so Frappe's router can find it.
# Maps GET /api/method/frappe_r2_storage.api.download_private_file
# ---------------------------------------------------------------------------
# (No extra whitelisted methods needed – we hook into the existing
#  Frappe private-file route via override_whitelisted_methods below.)
