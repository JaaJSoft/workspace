"""Static files, media files and storage backends."""

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from .base import BASE_DIR, DEBUG
from .env import env_bool, env_non_negative_int

# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/6.0/howto/static-files/

STATIC_URL = "/static/"

# Define STATIC_ROOT to avoid ImproperlyConfigured errors when using the
# staticfiles app or running collectstatic. Allow override via env var
# STATIC_ROOT; if a relative path is provided, resolve it from BASE_DIR.
_STATIC_ROOT_ENV = os.getenv("STATIC_ROOT")
if _STATIC_ROOT_ENV:
    _static_root = Path(_STATIC_ROOT_ENV)
    if not _static_root.is_absolute():
        _static_root = (BASE_DIR / _static_root).resolve()
else:
    _static_root = BASE_DIR / "staticfiles"

STATIC_ROOT = _static_root

# Media files (user uploads)
MEDIA_ROOT = os.getenv("MEDIA_ROOT", BASE_DIR)
MEDIA_URL = "/media/"

# Restrict uploaded-file permissions to the owning process (owner-only).
# Uploads are served back through Django's FileResponse, never read directly
# by another user (no nginx X-Accel-Redirect, no separate webserver UID), so
# world/group access is unnecessary and triggers CodeQL CWE-732.
FILE_UPLOAD_PERMISSIONS = 0o600
FILE_UPLOAD_DIRECTORY_PERMISSIONS = 0o700

# Where an upload over FILE_UPLOAD_MAX_MEMORY_SIZE is spooled while it arrives.
# On the volume MEDIA_ROOT lives on, the local backend stores it with a rename;
# from a container's /tmp it is a second full copy, made in 64 KB writes. With
# STORAGE_BACKEND=s3 it is uploaded to the bucket from here either way.
FILE_UPLOAD_TEMP_DIR = os.getenv("FILE_UPLOAD_TEMP_DIR") or str(
    Path(MEDIA_ROOT) / "tmp" / "uploads"
)
# A fresh deployment mounts the data volume empty, and Django's system checks
# (run by migrate) refuse a temp dir that does not exist.
try:
    os.makedirs(FILE_UPLOAD_TEMP_DIR, mode=0o700, exist_ok=True)
except OSError:
    # Best effort, as for the SQLite directory: check files.E001 names the path.
    pass
FILE_UPLOAD_HANDLERS = [
    "django.core.files.uploadhandler.MemoryFileUploadHandler",
    "workspace.files.upload_handlers.HashingTemporaryFileUploadHandler",
]

# Where blobs live: "local" (MEDIA_ROOT, the default) or "s3" (any
# S3-compatible object storage, configured by the S3_* variables below). A
# blob has the same name on both, but the files module does not name its own
# the same way: a disk mirrors the file tree, a bucket keeps each file under
# an opaque key (workspace/files/storage_layout.py).
STORAGE_BACKEND = os.getenv("STORAGE_BACKEND", "local").strip().lower() or "local"

# Every backend this instance can reach, by name: the one in use, and the
# other one while blobs are copied between them (core's copy_blobs).
BLOB_BACKENDS = {"local": {"backend": "local"}}

# Signature V4 refuses a URL signed for longer than a week, and the SDK signs
# one all the same: every signed download would fail at the store instead.
_MAX_SIGNED_URL_TTL = 7 * 24 * 3600


def _signed_url_ttl():
    ttl = env_non_negative_int("S3_SIGNED_URL_TTL") or 3600
    if ttl > _MAX_SIGNED_URL_TTL:
        raise ImproperlyConfigured(
            f"S3_SIGNED_URL_TTL must be at most {_MAX_SIGNED_URL_TTL} (7 days), "
            f"got {ttl}"
        )
    return ttl


_S3_BUCKET = os.getenv("S3_BUCKET", "").strip()
if _S3_BUCKET:
    BLOB_BACKENDS["s3"] = {
        "backend": "s3",
        "bucket": _S3_BUCKET,
        # Keys go under this prefix, so one bucket can hold several instances.
        "prefix": os.getenv("S3_PREFIX", ""),
        # Unset for AWS; the server's URL for any other S3-compatible store.
        "endpoint_url": os.getenv("S3_ENDPOINT_URL") or None,
        "region": os.getenv("S3_REGION") or None,
        # Unset to use boto3's own chain (AWS_* variables, instance role, ...).
        "access_key_id": os.getenv("S3_ACCESS_KEY_ID") or None,
        "secret_access_key": os.getenv("S3_SECRET_ACCESS_KEY") or None,
        # "path" for most self-hosted servers (Garage, SeaweedFS, ...).
        "addressing_style": os.getenv("S3_ADDRESSING_STYLE") or None,
        # The URL clients reach the store at, when it differs from
        # S3_ENDPOINT_URL (an internal service name behind a public proxy).
        "presign_endpoint_url": os.getenv("S3_PRESIGN_ENDPOINT_URL") or None,
        # If-None-Match on writes that must not overwrite. Turn off only for a
        # server that rejects it; saves then rely on a check before the write.
        "conditional_writes": env_bool("S3_CONDITIONAL_WRITES", True),
        # Redirect downloads to short-lived signed URLs on the store instead of
        # streaming them through the app. Needs CORS on the bucket for the
        # app's origin (the image viewer fetch()es what it edits).
        "signed_urls": env_bool("S3_SIGNED_URLS", False),
        "signed_url_ttl": _signed_url_ttl(),
    }

if STORAGE_BACKEND not in ("local", "s3"):
    raise ImproperlyConfigured(
        f"STORAGE_BACKEND must be 'local' or 's3', got {STORAGE_BACKEND!r}"
    )
if STORAGE_BACKEND not in BLOB_BACKENDS:
    raise ImproperlyConfigured("STORAGE_BACKEND=s3 needs S3_BUCKET")
_BLOB_OPTIONS = BLOB_BACKENDS[STORAGE_BACKEND]

# Blob storage (workspace/common/storage). Two aliases over the same backend.
# "files" holds File.content under the key the files module gives it. On a
# disk that is the node's tree path, name as given: a new version goes over
# the old one, and Django's rewrite of the name would send "a b.txt" and
# "a_b.txt" to the same key. "default" keeps a taken name's
# blob and picks another name: mail attachments are keyed by their file name,
# and two "invoice.pdf" in one account are two blobs.
_BLOBS = {"BACKEND": "workspace.common.storage.facade.BlobStorage"}

STORAGES = {
    "default": {**_BLOBS, "OPTIONS": _BLOB_OPTIONS},
    "files": {
        **_BLOBS,
        "OPTIONS": {**_BLOB_OPTIONS, "allow_overwrite": True, "verbatim_names": True},
    },
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}

# Use WhiteNoise's optimized staticfiles storage in non-debug (e.g., containers)
if not DEBUG:
    STORAGES["staticfiles"] = {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    }
