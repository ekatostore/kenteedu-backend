"""Local development on your own computer (python manage.py runserver)."""

import os
from pathlib import Path

from dotenv import load_dotenv

# Your .env first, so what it sets wins over the defaults below.
load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

# Safe defaults so a fresh checkout runs without a .env file. Never use these in production.
os.environ.setdefault("SECRET_KEY", "dev-only-insecure-key-change-me")
os.environ.setdefault("CELERY_TASK_ALWAYS_EAGER", "true")
os.environ.setdefault("API_DOCS_ENABLED", "true")
os.environ.setdefault("DJANGO_ADMIN_ENABLED", "true")
os.environ.setdefault("FIELD_ENCRYPTION_KEY", "dev-only-field-encryption-key-change-me")
# Backups go to the backups/ folder next to manage.py (not committed).
os.environ.setdefault("BACKUP_STORAGE", "file")
# Uploaded documents go to media/documents/ next to manage.py (not committed).
os.environ.setdefault("DOCUMENTS_STORAGE", "file")
# Online payments are pretended locally: every Paystack checkout "succeeds" when checked.
os.environ.setdefault("PAYMENTS_GATEWAY", "fake")
os.environ.setdefault("PAYMENTS_FAKE_AUTOPAY", "true")
os.environ.setdefault("BACKUP_ENCRYPTION_KEY", "dev-only-backup-encryption-key-change-me-0000")
# Links in emails and texts open the school app running locally (apps/school, port 3002).
os.environ.setdefault("SCHOOL_URL_TEMPLATE", "http://{slug}.localhost:3002")
# Newsletters print in the terminal locally, from this address.
os.environ.setdefault("NEWSLETTER_FROM_EMAIL", "news@news.localhost")

from .base import *

DEBUG = True
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]", ".localhost", *ALLOWED_HOSTS]

# The school app (http://<school>.localhost:3002) forwards /api here and says which address
# the person used in X-Forwarded-Host. Trust it, as production does, so the school is found.
USE_X_FORWARDED_HOST = True

# The browsable API is handy when trying endpoints in a browser.
REST_FRAMEWORK["DEFAULT_RENDERER_CLASSES"] = [
    "rest_framework.renderers.JSONRenderer",
    "rest_framework.renderers.BrowsableAPIRenderer",
]

# Live updates: the school app on http://<school>.localhost:3002 connects to runserver.
LIVE_ALLOWED_ORIGINS = [".localhost", "localhost", "127.0.0.1"]
