"""Celery application.

Run a worker locally (needs Redis; see README):
    celery -A config worker --loglevel info --pool solo      # Windows: --pool solo
On Render the worker service runs (with beat, for scheduled jobs):
    celery -A config worker --beat --loglevel info --concurrency 2
"""

import os

from celery import Celery

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.development")

app = Celery("config")
# All settings starting with CELERY_ in Django settings configure Celery.
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
