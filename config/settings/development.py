import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent.parent / ".env")

os.environ.setdefault("SECRET_KEY", "dev-only-insecure-key-change-me")
os.environ.setdefault("CELERY_TASK_ALWAYS_EAGER", "true")
os.environ.setdefault("API_DOCS_ENABLED", "true")
os.environ.setdefault("DJANGO_ADMIN_ENABLED", "true")
os.environ.setdefault("FIELD_ENCRYPTION_KEY", "dev-only-field-encryption-key-change-me")
os.environ.setdefault("BACKUP_STORAGE", "file")
os.environ.setdefault("DOCUMENTS_STORAGE", "file")
os.environ.setdefault("PAYMENTS_GATEWAY", "fake")
os.environ.setdefault("PAYMENTS_FAKE_AUTOPAY", "true")
os.environ.setdefault("BACKUP_ENCRYPTION_KEY", "dev-only-backup-encryption-key-change-me-0000")
os.environ.setdefault("SCHOOL_URL_TEMPLATE", "http://{slug}.localhost:3002")
os.environ.setdefault("NEWSLETTER_FROM_EMAIL", "news@news.localhost")

from .base import *

DEBUG = True
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]", ".localhost", *ALLOWED_HOSTS]

USE_X_FORWARDED_HOST = True

REST_FRAMEWORK["DEFAULT_RENDERER_CLASSES"] = [
    "rest_framework.renderers.JSONRenderer",
    "rest_framework.renderers.BrowsableAPIRenderer",
]

LIVE_ALLOWED_ORIGINS = [".localhost", "localhost", "127.0.0.1"]
