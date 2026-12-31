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

# Ready-made menus and searches (vendors/menu_cache.py) would leak from one test to the next:
# off in tests; the tests that check them turn them on with override_settings.
CACHES = {**CACHES, 'menus': {'BACKEND': 'django.core.cache.backends.dummy.DummyCache'}}
