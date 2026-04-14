# frappe_r2_storage

> Minimal Cloudflare R2 (S3-compatible) storage backend for Frappe / ERPNext.  
> **No microservices. No queues. No complexity.**  
> Just a clean override of the `File` doctype class.

---

## How it works

```
Upload                                Delete
──────                                ──────
Browser → Frappe upload handler       User deletes File doc
        → R2File.save_file()          → R2File.after_delete()
        → boto3 PUT → R2 bucket       → boto3 DELETE → R2 bucket

Serve (public)         Serve (private)
──────────────         ───────────────
/files/logo.png        /private/files/slip.pdf
→ R2File.download_file()              ─────────────────────────
→ 302 → CDN URL                       → R2File.download_file()
   https://cdn.you.com/…/logo.png     → 302 → signed URL (5 min TTL)
```

### What is NOT changed
- File doctype fields & metadata
- `file_url` format (`/files/<name>`)
- ERPNext attachment UI
- Permissions & access control
- Thumbnail generation
- Deduplication logic

---

## Folder structure

```
frappe_r2_storage/
├── frappe_r2_storage/
│   ├── __init__.py
│   ├── hooks.py               ← override_doctype_class
│   ├── api.py                 ← optional whitelisted helpers
│   └── overrides/
│       ├── __init__.py
│       ├── r2_client.py       ← thin boto3 wrapper
│       └── r2_file.py         ← R2File(File) subclass
├── scripts/
│   └── test_r2_connection.py  ← standalone connectivity test
├── example_site_config.json
├── setup.py
└── README.md
```

---

## 1. Prerequisites

| Requirement | Notes |
|---|---|
| Frappe / ERPNext | v14 or v15 |
| Python | 3.10+ |
| boto3 | installed automatically via `setup.py` |
| Cloudflare R2 bucket | with an API token that has **Object Read & Write** |

---

## 2. Cloudflare R2 setup

1. Log in to the [Cloudflare dashboard](https://dash.cloudflare.com).
2. **R2 → Create bucket** → choose a name (e.g. `my-erpnext-files`).
3. **R2 → Manage R2 API tokens → Create API Token**  
   - Permissions: **Object Read & Write** on your bucket  
   - Copy the **Access Key ID** and **Secret Access Key**.
4. (Optional but recommended) **Add a custom domain** to your bucket for CDN serving of public files.

---

## 3. Install the app

```bash
# From your bench root
cd /path/to/bench

# Get the app (local path shown; use git URL for a real repo)
bench get-app frappe_r2_storage /path/to/frappe_r2_storage

# Install on your site
bench --site your.site.com install-app frappe_r2_storage

# Restart to pick up the doctype override
bench restart
```

> **Tip:** `bench get-app` accepts a git URL:
> ```bash
> bench get-app frappe_r2_storage https://github.com/yourorg/frappe_r2_storage
> ```

---

## 4. Configure R2 — bench level vs site level

### Precedence (highest → lowest)

```
sites/<site>/site_config.json       ← site-level  (wins over everything)
        ↑ overrides
sites/common_site_config.json       ← bench-level (shared default for all sites)
```

Frappe merges these automatically.  You only need to set a key at the site
level when you want to **differ** from the bench default.

---

### 4a. Bench-level defaults (recommended starting point)

Set once, applies to every site on the bench unless overridden:

```bash
# Enable R2 for the whole bench
bench set-common-config -c use_r2 1
bench set-common-config -c r2_bucket        "my-erpnext-files"
bench set-common-config -c r2_endpoint      "https://<ACCOUNT_ID>.r2.cloudflarestorage.com"
bench set-common-config -c r2_access_key    "<ACCESS_KEY_ID>"
bench set-common-config -c r2_secret_key    "<SECRET_ACCESS_KEY>"
bench set-common-config -c r2_public_base_url "https://cdn.yourdomain.com"
```

This writes to `sites/common_site_config.json`:

```json
{
  "use_r2": 1,
  "r2_bucket": "my-erpnext-files",
  "r2_endpoint": "https://<ACCOUNT_ID>.r2.cloudflarestorage.com",
  "r2_access_key": "<ACCESS_KEY_ID>",
  "r2_secret_key": "<SECRET_ACCESS_KEY>",
  "r2_public_base_url": "https://cdn.yourdomain.com"
}
```

---

### 4b. Site-level overrides

Only set what you want to **change** from the bench default.

**Scenario A — inherit everything (nothing to do)**  
The site gets the bench config automatically. No site-level keys needed.

**Scenario B — site-specific bucket**
```bash
bench --site staging.example.com set-config r2_bucket "staging-files"
bench --site staging.example.com set-config r2_public_base_url "https://cdn-staging.example.com"
```

**Scenario C — site-specific credentials**
```bash
bench --site client-a.example.com set-config r2_access_key "<CLIENT_A_KEY>"
bench --site client-a.example.com set-config r2_secret_key "<CLIENT_A_SECRET>"
bench --site client-a.example.com set-config r2_bucket     "client-a-files"
```

**Scenario D — disable R2 for one site (use local disk)**
```bash
# Even if use_r2=1 is set bench-wide, this site falls back to local storage
bench --site dev.example.com set-config use_r2 0
```

The resulting `sites/dev.example.com/site_config.json` only needs:
```json
{
  "use_r2": 0
}
```

---

### Getting your Cloudflare Account ID and endpoint

Dashboard → **R2 → Overview** → copy your **Account ID**.  
Endpoint = `https://<ACCOUNT_ID>.r2.cloudflarestorage.com`

---

## 5. Object key layout (multi-site)

Every file is stored under a site-namespaced prefix so multiple Frappe
sites can share a single R2 bucket safely:

```
<site-name>/public/<filename>           ← served via CDN
<site-name>/private/<filename>          ← served via signed URL
```

Example:
```
erp.mycompany.com/public/company_logo.png
erp.mycompany.com/private/salary_slip_oct.pdf
```

---

## 6. Testing

### 6a. Standalone R2 connectivity test (no Frappe needed)

```bash
pip install boto3   # if not already installed

python scripts/test_r2_connection.py \
  --endpoint  "https://<ACCOUNT_ID>.r2.cloudflarestorage.com" \
  --access-key "<ACCESS_KEY_ID>" \
  --secret-key "<SECRET_ACCESS_KEY>" \
  --bucket     "my-erpnext-files" \
  --public-url "https://cdn.yourdomain.com"
```

Expected output:
```
1. Listing bucket … OK  (objects found: 0)
2. Uploading test object  key=test-site/public/r2_test_ping.txt … OK
3. Generating signed URL … OK
   https://…r2.cloudflarestorage.com/…?X-Amz-Signature=…
4. Public CDN URL would be:
   https://cdn.yourdomain.com/test-site/public/r2_test_ping.txt
5. Deleting test object … OK

✅  All checks passed – R2 is reachable and writable.
```

### 6b. R2 health check via Frappe API

```bash
bench --site your.site.com execute \
  frappe_r2_storage.api.r2_storage_status
```

Or from the browser console (logged in as Administrator):
```js
frappe.call("frappe_r2_storage.api.r2_storage_status")
  .then(r => console.log(r.message))
```

Expected: `{ enabled: true, status: "ok", bucket: "my-erpnext-files" }`

### 6c. End-to-end file upload test

```bash
bench --site your.site.com execute --args \
  '["frappe_r2_storage"]' \
  frappe.tests.utils.make_test_records

# Or simply upload a file via the ERPNext UI:
# Settings → File Manager → Upload
# Then confirm the object appears in your R2 bucket dashboard.
```

### 6d. Check ERPNext file URL

After uploading a file through the UI:

1. Open **File Manager** → click the uploaded file.
2. `file_url` field should show `/files/yourfile.jpg` (unchanged).
3. Clicking the file should redirect you to the CDN URL (public) or a
   pre-signed URL (private).

---

## 7. Fallback behaviour

If R2 is unreachable during an upload (network blip, wrong credentials, etc.),
the app **automatically falls back to local disk storage** and logs an error:

```
ERROR  R2 upload failed for logo.png – falling back to local storage.
       Error: An error occurred (InvalidAccessKeyId) …
```

Set `"use_r2": 0` in `site_config.json` at any time to disable R2 entirely
and revert to stock Frappe local storage without restarting.

---

## 8. Migrating existing files (optional)

Existing files already on local disk are **not** automatically migrated.
Run this one-time bench script to push them to R2:

```bash
bench --site your.site.com execute \
  frappe_r2_storage.migrate.migrate_existing_files
```

*(See `frappe_r2_storage/migrate.py` – implement as needed for your volume.)*

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `NoCredentialsError` | Check `r2_access_key` / `r2_secret_key` in site_config |
| `EndpointResolutionError` | Verify `r2_endpoint` includes `https://` and correct account ID |
| Files save locally instead of R2 | Confirm `"use_r2": 1` is set (not `"use_r2": "1"`) |
| Private file shows 403 | Signed URL expired (300 s TTL); refresh the page |
| Public file shows 403 | CDN/bucket not configured for public access |

---

## License

MIT
