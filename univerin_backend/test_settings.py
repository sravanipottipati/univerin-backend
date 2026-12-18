"""
Isolated settings for local deletion-service tests.
"""

from .settings import *

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.MD5PasswordHasher",
]

EMAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"

TESTING_ACCOUNT_DELETION_CLEANUP = True

# Many older tests place orders with Cash on Delivery. It is off in production (settings.py).
COD_ENABLED = True
