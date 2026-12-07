"""Settings for automatic tests on GitHub Actions (PostgreSQL service).

Never use with Railway or production.
"""
import os

from .test_settings import *  # noqa: F401,F403

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "univerin_deletion_isolated",
        "USER": os.environ.get("POSTGRES_USER", "postgres"),
        "PASSWORD": os.environ.get("POSTGRES_PASSWORD", "postgres"),
        "HOST": os.environ.get("POSTGRES_HOST", "127.0.0.1"),
        "PORT": os.environ.get("POSTGRES_PORT", "5432"),
        "CONN_MAX_AGE": 0,
        "TEST": {"NAME": "univerin_deletion_test_20261115"},
    }
}

TESTING_ACCOUNT_DELETION_CLEANUP = True
