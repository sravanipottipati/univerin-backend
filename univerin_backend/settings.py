from pathlib import Path
import os
from dotenv import load_dotenv
load_dotenv()
from datetime import timedelta
import os

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ['SECRET_KEY']
DEBUG = os.environ.get('DEBUG', 'False') == 'True'

CSRF_TRUSTED_ORIGINS = [
    'https://api.univerin.in',
    'https://univerin.in',
    'https://*.up.railway.app',
]

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
        },
    },
    'root': {
        'handlers': ['console'],
        'level': 'WARNING',
    },
    'loggers': {
        'django.request': {
            'handlers': ['console'],
            'level': 'ERROR',
            'propagate': False,
        },
    },
}
ALLOWED_HOSTS = [
    'api.univerin.in',
    'web-production-a8b49.up.railway.app',
    'localhost',
    '127.0.0.1',
]
# Extra hosts per environment (e.g. staging), comma-separated in Railway.
ALLOWED_HOSTS += [
    h.strip() for h in os.environ.get('EXTRA_ALLOWED_HOSTS', '').split(',') if h.strip()
]

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'cloudinary_storage',        # ← ADDED (must be before staticfiles)
    'django.contrib.staticfiles',
    'cloudinary',                # ← ADDED
    # Third party
    'rest_framework',
    'rest_framework_simplejwt',
    'corsheaders',
    # Shop2me apps
    'users',
    'vendors',
    'invoices',
    'orders',
    'wallet',
    'delivery_partner',
    'billing',
    'adminpanel',
    'offers',
    'deposits',
    'ledger',
]

MIDDLEWARE = [
    'corsheaders.middleware.CorsMiddleware',
    'django.middleware.security.SecurityMiddleware',
    # Launch speed (30 Dec 2026): compress answers; the home shop list goes from 784 KB to about 76 KB.
    'django.middleware.gzip.GZipMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'univerin_backend.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]

WSGI_APPLICATION = 'univerin_backend.wsgi.application'

import dj_database_url
DATABASES = {
    # Launch (28 Dec 2026): keep database connections for 60 s instead of one per request, and check them first.
    'default': dj_database_url.config(
        default=os.environ["DATABASE_URL"],
        conn_max_age=int(os.environ.get("DB_CONN_MAX_AGE", "60")),
        conn_health_checks=True,
    )
}

# Dedicated local test database
if os.environ.get("UNIVERIN_TEST_DB") == "1":
    DATABASES["default"]["TEST"] = {
        "NAME": "univerin_deletion_test_20261115",
    }

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator'},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

LANGUAGE_CODE = 'en-us'
TIME_ZONE = 'Asia/Kolkata'
USE_I18N = True
USE_TZ = True

STATIC_URL = 'static/'
STATIC_ROOT = os.path.join(BASE_DIR, 'staticfiles')
STATICFILES_STORAGE = 'django.contrib.staticfiles.storage.StaticFilesStorage'
DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# CORS Settings
CORS_ALLOW_ALL_ORIGINS = DEBUG
CORS_ALLOW_CREDENTIALS = True
CORS_ALLOWED_ORIGINS = [
    "https://univerin.in",
    "https://www.univerin.in",
    "http://localhost:3000",
    "http://localhost:8081",
    "http://127.0.0.1:8081",
    "http://localhost:19006",
    "http://127.0.0.1:19006",
]
CORS_ALLOW_HEADERS = [
    'accept',
    'accept-encoding',
    'authorization',
    'content-type',
    'origin',
    'user-agent',
    'x-csrftoken',
    'x-requested-with',
    'x-admin-csrf',  # admin website, see adminpanel/auth.py
]

# REST Framework
REST_FRAMEWORK = {
    'DEFAULT_AUTHENTICATION_CLASSES': (
        'users.authentication.ActiveAccountJWTAuthentication',
    ),
    # Secure by default: every endpoint requires login unless the view
    # explicitly declares AllowAny (OTP login, shop browsing, search).
    'DEFAULT_PERMISSION_CLASSES': (
        'rest_framework.permissions.IsAuthenticated',
    ),
    'UNAUTHENTICATED_USER': None,
}

# JWT Settings
SIMPLE_JWT = {
    "TOKEN_REFRESH_SERIALIZER": "users.token_refresh.ActiveAccountTokenRefreshSerializer",
    'ACCESS_TOKEN_LIFETIME': timedelta(days=30),
    'REFRESH_TOKEN_LIFETIME': timedelta(days=60),
    'ROTATE_REFRESH_TOKENS': True,
    'BLACKLIST_AFTER_ROTATION': False,
    'AUTH_HEADER_TYPES': ('Bearer',),
}

# Custom User Model
AUTH_USER_MODEL = 'users.User'

# Media Files (local fallback)
MEDIA_URL = '/media/'
MEDIA_ROOT = os.path.join(BASE_DIR, 'media')

# ─── Cloudinary Settings ──────────────────────────────────────────────────────
import cloudinary
import cloudinary.uploader
import cloudinary.api

# Cloudinary supports CLOUDINARY_URL (Railway) or separate environment variables.
from urllib.parse import urlparse, unquote

cloudinary_url = os.environ.get("CLOUDINARY_URL")

if cloudinary_url:
    parsed = urlparse(cloudinary_url)
    if parsed.scheme != "cloudinary" or not all(
        [parsed.username, parsed.password, parsed.hostname]
    ):
        raise ValueError("Invalid CLOUDINARY_URL configuration")

    cloudinary_credentials = {
        "CLOUD_NAME": parsed.hostname,
        "API_KEY": unquote(parsed.username),
        "API_SECRET": unquote(parsed.password),
    }
else:
    cloudinary_credentials = {
        "CLOUD_NAME": os.environ["CLOUDINARY_CLOUD_NAME"],
        "API_KEY": os.environ["CLOUDINARY_API_KEY"],
        "API_SECRET": os.environ["CLOUDINARY_API_SECRET"],
    }

CLOUDINARY_STORAGE = cloudinary_credentials

cloudinary.config(
    cloud_name=CLOUDINARY_STORAGE["CLOUD_NAME"],
    api_key=CLOUDINARY_STORAGE["API_KEY"],
    api_secret=CLOUDINARY_STORAGE["API_SECRET"],
    secure=True,
)

DEFAULT_FILE_STORAGE = 'cloudinary_storage.storage.MediaCloudinaryStorage'
STORAGES = {
    "default": {
        "BACKEND": "cloudinary_storage.storage.MediaCloudinaryStorage",
    },
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
    },
}


# UNIVERIN HTTPS cookie security
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG


# UNIVERIN HSTS security
SECURE_HSTS_SECONDS = 0  # Enable after verifying Railway HTTPS proxy configuration
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
SECURE_HSTS_PRELOAD = False


# Shared database-backed cache for authentication throttling.
CACHES = {
    'default': {
        'BACKEND': 'django.core.cache.backends.db.DatabaseCache',
        'LOCATION': 'univerin_login_cache',
        'TIMEOUT': 900,
    },
    # Ready-made shop menus for the home list, in each worker's memory (vendors/menu_cache.py).
    'menus': {
        'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
        'LOCATION': 'univerin-menus',
        'TIMEOUT': 60,
        'OPTIONS': {'MAX_ENTRIES': 2000},
    },
}

# Account deletion: Cloudinary read-only verification.
# Disabled by default. No storage deletion is enabled by this flag.
ACCOUNT_DELETION_CLOUDINARY_VERIFICATION_ENABLED = (
    os.environ.get(
        "ACCOUNT_DELETION_CLOUDINARY_VERIFICATION_ENABLED",
        "false",
    ).lower() in ("1", "true", "yes")
)

# Automatic account deletion worker.
# Disabled by default. Enabling this flag alone does not execute deletions.
# The worker must independently enforce authorization and safety checks.
ACCOUNT_DELETION_AUTOMATIC_ENABLED = (
    os.environ.get("ACCOUNT_DELETION_AUTOMATIC_ENABLED", "False") == "True"
)


# Explicit production authorization for the automatic deletion worker.
# Keep False until production rollout is approved.
ACCOUNT_DELETION_PRODUCTION_EXECUTION_ALLOWED = (
    os.environ.get(
        "ACCOUNT_DELETION_PRODUCTION_EXECUTION_ALLOWED",
        "False",
    ) == "True"
)


# Railway environment verification for automatic account deletion.
ACCOUNT_DELETION_RAILWAY_ENVIRONMENT = os.environ.get(
    "RAILWAY_ENVIRONMENT_NAME", ""
)

# Google Geocoding key (set GOOGLE_MAPS_API_KEY in Railway; never commit keys).
GOOGLE_MAPS_API_KEY = os.environ.get('GOOGLE_MAPS_API_KEY', '')

# Razorpay automatic refunds — disabled by default.
# Enable only after production safety validation.
RAZORPAY_AUTO_REFUNDS_ENABLED = (
    os.environ.get("RAZORPAY_AUTO_REFUNDS_ENABLED", "False") == "True"
)

# Automatic daily (T+1) settlement drafts, founder's brief 13 Dec 2026 — off until approved.
AUTO_SETTLEMENTS_ENABLED = os.environ.get("AUTO_SETTLEMENTS_ENABLED", "False") == "True"
# Daily reminder to delivery partners holding cash-on-delivery money (adminpanel/partner_cash.py).
PARTNER_CASH_REMINDERS_ENABLED = os.environ.get("PARTNER_CASH_REMINDERS_ENABLED", "False") == "True"
# Delivery offers (founder, 24 Dec 2026): 20 seconds to accept, and riders cannot decline; an offer
# they do not want simply passes to the next rider. Both can be changed in Railway without a new app.
DP_OFFER_SECONDS = int(os.environ.get("DP_OFFER_SECONDS", "20"))
DP_OFFER_REJECT_ENABLED = os.environ.get("DP_OFFER_REJECT_ENABLED", "False") == "True"
# Delivery partner security deposit (founder's document v2.0): off until legal and CA review.
# DEPOSIT_TEST_PHONES = riders who see it first; DEPOSIT_ENABLED = every rider.
DEPOSIT_ENABLED = os.environ.get("DEPOSIT_ENABLED", "False") == "True"
DEPOSIT_TEST_PHONES = tuple(p.strip() for p in os.environ.get("DEPOSIT_TEST_PHONES", "").split(",") if p.strip())
# Razorpay webhook secret (set only in Railway). Without it the webhook answers 503 and the app's own check still works.
RAZORPAY_WEBHOOK_SECRET = os.environ.get("RAZORPAY_WEBHOOK_SECRET", "")
# Automatic runs are approved for lines up to this amount (₹); bigger lines wait. 0 = approve by hand.
SETTLEMENT_AUTO_APPROVE_LIMIT = int(os.environ.get("SETTLEMENT_AUTO_APPROVE_LIMIT", "5000"))


# Crash reporting: active only when SENTRY_DSN is set in Railway.
# A Sentry problem must never stop the server from starting.
SENTRY_DSN = os.environ.get('SENTRY_DSN', '')
if SENTRY_DSN:
    try:
        import sentry_sdk

        sentry_sdk.init(
            dsn=SENTRY_DSN,
            environment=os.environ.get('RAILWAY_ENVIRONMENT_NAME', 'local'),
        )
    except Exception as exc:  # pragma: no cover
        print(f"Sentry init skipped: {exc}")


# Billing phase 1 (Dec 2026): new pricing engine. Off until the founder and the
# CA approve the rules; turn on with BILLING_V2_ENABLED=True in Railway.
BILLING_V2_ENABLED = os.environ.get('BILLING_V2_ENABLED', 'False') == 'True'
# Launch offer: on free-delivery orders UNIVERIN pays the rider the normal delivery fee.
FREE_DELIVERY_RIDER_PAY_ENABLED = os.environ.get('FREE_DELIVERY_RIDER_PAY_ENABLED', 'False') == 'True'
# Founder, 30 Dec 2026: a rider is paid ONLY the 10% food share (and the rider referral). No delivery fee share,
# no free-delivery top-up, no daily bonus, no peak/rain/festival bonus, no monthly status or champion.
RIDER_PAY_FOOD_SHARE_ONLY = os.environ.get('RIDER_PAY_FOOD_SHARE_ONLY', 'False') == 'True'
# Founder, 31 Dec 2026: a partner can mark "picked up" only with the restaurant's right pickup code or QR.
# No "no code" skip and no pickup without a code (old app versions must update).
PICKUP_CODE_REQUIRED = os.environ.get('PICKUP_CODE_REQUIRED', 'False') == 'True'
# Founder, 31 Dec 2026: an order whose delivery pin is the middle of a town is refused (orders/rough_location.py).
ROUGH_LOCATION_BLOCK = os.environ.get('ROUGH_LOCATION_BLOCK', 'False') == 'True'
# Try the new billing on a few accounts first (e.g. the founder's phone),
# comma-separated: BILLING_V2_TEST_PHONES=9876543210,9123456780
BILLING_V2_TEST_PHONES = tuple(p.strip() for p in os.environ.get('BILLING_V2_TEST_PHONES', '').split(',') if p.strip())


# Admin & operations website (Dec 2026): where invitation links point.
ADMIN_PORTAL_URL = os.environ.get('ADMIN_PORTAL_URL', 'https://univerin.in/admin')

# Orders a restaurant has not accepted in this many minutes are cancelled and
# refunded automatically (founder, 11 Dec 2026).
AUTO_CANCEL_UNACCEPTED_MINUTES = int(os.environ.get('AUTO_CANCEL_UNACCEPTED_MINUTES', '10'))

# Cash on Delivery is off: online payment only (founder, 17 Dec 2026).
COD_ENABLED = os.environ.get('COD_ENABLED', 'False') == 'True'

# Multi-shop cart (founder, 17 Dec 2026): food from many shops, one payment. Off until
# every step is ready. It also needs the new billing to be on for the buyer.
MULTI_SHOP_CART_ENABLED = os.environ.get('MULTI_SHOP_CART_ENABLED', 'False') == 'True'
# Try it on a few buyers first, comma-separated like BILLING_V2_TEST_PHONES.
MULTI_SHOP_TEST_PHONES = tuple(p.strip() for p in os.environ.get('MULTI_SHOP_TEST_PHONES', '').split(',') if p.strip())
# The most shops in one payment.
MULTI_SHOP_MAX_SHOPS = int(os.environ.get('MULTI_SHOP_MAX_SHOPS', '3'))

# Monthly Silver / Gold status and Gold Champion of the Month (Rewards Guide, 28 Dec 2026).
MONTHLY_REWARDS_ENABLED = os.environ.get('MONTHLY_REWARDS_ENABLED', 'False') == 'True'

# Rider referral (28 Dec 2026): a rider who brings a new rider earns a reward after the new rider's deliveries.
RIDER_REFERRAL_ENABLED = os.environ.get('RIDER_REFERRAL_ENABLED', 'False') == 'True'
RIDER_REFERRAL_TEST_PHONES = tuple(p.strip() for p in os.environ.get('RIDER_REFERRAL_TEST_PHONES', '').split(',') if p.strip())

# Share live tracking with family (25 Dec 2026): a WhatsApp link to univerin.in/t/<token>.
SHARE_TRACKING_ENABLED = os.environ.get('SHARE_TRACKING_ENABLED', 'False') == 'True'
SHARE_TRACKING_TEST_PHONES = tuple(p.strip() for p in os.environ.get('SHARE_TRACKING_TEST_PHONES', '').split(',') if p.strip())

# "Why is my order late?" (25 Dec 2026): plain words about what is holding an order.
DELAY_INFO_ENABLED = os.environ.get('DELAY_INFO_ENABLED', 'False') == 'True'
DELAY_INFO_TEST_PHONES = tuple(p.strip() for p in os.environ.get('DELAY_INFO_TEST_PHONES', '').split(',') if p.strip())

# Scheduled orders (25 Dec 2026): pay now, delivered at a chosen time.
SCHEDULED_ORDERS_ENABLED = os.environ.get('SCHEDULED_ORDERS_ENABLED', 'False') == 'True'
SCHEDULED_ORDERS_TEST_PHONES = tuple(p.strip() for p in os.environ.get('SCHEDULED_ORDERS_TEST_PHONES', '').split(',') if p.strip())

# "Your usual" suggestions (25 Dec 2026): the food a buyer usually orders at this time.
USUAL_ENABLED = os.environ.get('USUAL_ENABLED', 'False') == 'True'
USUAL_TEST_PHONES = tuple(p.strip() for p in os.environ.get('USUAL_TEST_PHONES', '').split(',') if p.strip())

# Smart search (25 Dec 2026): spelling mistakes and Telugu words. Off = search exactly as before.
SMART_SEARCH_ENABLED = os.environ.get('SMART_SEARCH_ENABLED', 'False') == 'True'
SMART_SEARCH_TEST_PHONES = tuple(p.strip() for p in os.environ.get('SMART_SEARCH_TEST_PHONES', '').split(',') if p.strip())

# Ordering on the website, univerin.in/order (founder, 25 Dec 2026). Shops and menus are open to
# everyone; paying needs this switch, or the buyer's number in the test list. Online payment only.
WEB_ORDERING_ENABLED = os.environ.get('WEB_ORDERING_ENABLED', 'False') == 'True'
WEB_ORDERING_TEST_PHONES = tuple(p.strip() for p in os.environ.get('WEB_ORDERING_TEST_PHONES', '').split(',') if p.strip())

# Buyer rewards (founder, 19 Dec 2026). They also need the new billing, and a town switched on in the admin website.
BUYER_REWARDS_ENABLED = os.environ.get('BUYER_REWARDS_ENABLED', 'False') == 'True'
# Part 2: bigger orders, Silver and Gold. Needs the line above, or a test phone.
BUYER_REWARDS_PART2_ENABLED = os.environ.get('BUYER_REWARDS_PART2_ENABLED', 'False') == 'True'
# Part 3: invite a friend. The same.
BUYER_REWARDS_PART3_ENABLED = os.environ.get('BUYER_REWARDS_PART3_ENABLED', 'False') == 'True'
# Try them on a few buyers first, comma-separated like BILLING_V2_TEST_PHONES.
BUYER_REWARDS_TEST_PHONES = tuple(p.strip() for p in os.environ.get('BUYER_REWARDS_TEST_PHONES', '').split(',') if p.strip())

# Phone numbers of the SOS button, first one first, comma-separated (founder, 18 Dec 2026). Change them in Railway.
SOS_NUMBERS = tuple(n.strip() for n in os.environ.get('SOS_NUMBERS', '7095124427,9000869619').split(',') if n.strip())

# Delivery partner target for a day, and levels by deliveries in the calendar month (assistant.py).
DP_DAILY_TARGET = int(os.environ.get('DP_DAILY_TARGET', '8'))
DP_LEVEL_SILVER = int(os.environ.get('DP_LEVEL_SILVER', '40'))
DP_LEVEL_GOLD = int(os.environ.get('DP_LEVEL_GOLD', '100'))

# One partner carrying many orders (sir, 18 Dec 2026), see orders/batching.py. Off until tested.
MULTI_DELIVERY_ENABLED = os.environ.get('MULTI_DELIVERY_ENABLED', 'False') == 'True'
# Delivery partners' phone numbers to try it with first, comma-separated.
MULTI_DELIVERY_TEST_PHONES = tuple(p.strip() for p in os.environ.get('MULTI_DELIVERY_TEST_PHONES', '').split(',') if p.strip())
MULTI_DELIVERY_MAX = int(os.environ.get('MULTI_DELIVERY_MAX', '3'))                          # orders at once (at most 3)
MULTI_DELIVERY_MAX_DELAY_MIN = int(os.environ.get('MULTI_DELIVERY_MAX_DELAY_MIN', '10'))     # extra wait for a customer
MULTI_DELIVERY_MAX_EXTRA_KM = float(os.environ.get('MULTI_DELIVERY_MAX_EXTRA_KM', '2'))      # "same route" means this much more
MULTI_DELIVERY_ANY_ROUTE_AFTER_MIN = int(os.environ.get('MULTI_DELIVERY_ANY_ROUTE_AFTER_MIN', '3'))  # nobody took it
# False: free partners are asked first, then the partner already going that way (sir, 18 Dec 2026).
MULTI_DELIVERY_SAME_ROUTE_FIRST = os.environ.get('MULTI_DELIVERY_SAME_ROUTE_FIRST', 'False') == 'True'
# Founder, 28 Dec 2026: orders with food below this go to a partner on the same route first (batch orders). 0 = never.
from decimal import Decimal as _D
MULTI_DELIVERY_SMALL_ORDER_BELOW = _D(os.environ.get('MULTI_DELIVERY_SMALL_ORDER_BELOW', '350'))

# Delivery up to 10 km (founder, 31 Dec 2026): 6-8 km Rs 70, 8-10 km Rs 90, and every shop is seen
# up to 10 km away. Off until DELIVERY_UP_TO_10KM=True in Railway. Rider pay is unchanged.
DELIVERY_UP_TO_10KM = os.environ.get('DELIVERY_UP_TO_10KM', 'False') == 'True'
DELIVERY_FEE_8KM = os.environ.get('DELIVERY_FEE_8KM', '70')
DELIVERY_FEE_10KM = os.environ.get('DELIVERY_FEE_10KM', '90')

# Smart delivery fees (founder, 31 Dec 2026). Needs the new billing. Off until SMART_DELIVERY_FEES=True.
SMART_DELIVERY_FEES = os.environ.get('SMART_DELIVERY_FEES', 'False') == 'True'
SMART_FREE_FROM = os.environ.get('SMART_FREE_FROM', '199')          # up to 6 km: free delivery from this food value
SMART_PER_KM_FEE = os.environ.get('SMART_PER_KM_FEE', '10')         # up to 6 km below that: Rs a km
SMART_FREE_FROM_8KM = os.environ.get('SMART_FREE_FROM_8KM', '499')
SMART_FREE_FROM_10KM = os.environ.get('SMART_FREE_FROM_10KM', '799')
SMART_PARTNER_MINIMUM = os.environ.get('SMART_PARTNER_MINIMUM', '25')

# Founder, 1 Jan 2027: admin sign-in without the authenticator code, for now. Off unless ADMIN_2FA_OFF=True.
ADMIN_2FA_OFF = os.environ.get('ADMIN_2FA_OFF', 'False') == 'True'

# Founder's finance document (1 Jan 2027): rider MAX(10%, Rs 10/km, Rs 25), MOV by distance, Model A 20%,
# whole rupees. The numbers are in Super Admin -> Pricing settings. Off until DOC_PRICING=True in Railway.
DOC_PRICING = os.environ.get('DOC_PRICING', 'False') == 'True'

# Founder, 1 Jan 2027: a partner who lets this many offers in a row run out goes Offline. 0 = never.
DP_AUTO_OFFLINE_AFTER = int(os.environ.get('DP_AUTO_OFFLINE_AFTER', '0'))

# Phase 1 Part B (founder's finance document, 1 Jan 2027): post every delivered order and payout to the
# double-entry ledger. Off until LEDGER_ENABLED=True. (Bills: invoices/v2.py, provisional until GST is checked.)
LEDGER_ENABLED = os.environ.get('LEDGER_ENABLED', 'False') == 'True'

# Phase 3 (1 Jan 2027): when restaurants and riders are paid: T+1, T+2, weekly or manual (shown in Admin -> Ledger).
SETTLEMENT_CYCLE = os.environ.get('SETTLEMENT_CYCLE', 'T+1')

# Phase 5 (1 Jan 2027): how revenue is shown in the P&L until the CA decides: 'agent' (only UNIVERIN's
# markup, commission and fees) or 'principal' (food shown gross, the restaurant's share as a cost).
ACCOUNTING_POLICY = os.environ.get('ACCOUNTING_POLICY', 'agent')

# Founder, 2 Jan 2027: set a partner Offline after this many minutes without location. 0 = never:
# they stay Online until they switch Off (offers still go only to partners with a fresh location).
DP_NO_SIGNAL_MINUTES = int(os.environ.get('DP_NO_SIGNAL_MINUTES', '30'))
