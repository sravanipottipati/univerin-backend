"""Small security helpers for the admin system: tokens, TOTP and secret storage.

TOTP follows RFC 6238 (30-second steps, 6 digits, SHA-1), the method used by
Google Authenticator and Microsoft Authenticator.
"""
import base64
import hashlib
import hmac
import os
import secrets
import struct
import time
from urllib.parse import quote

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings

TOTP_STEP = 30
TOTP_DIGITS = 6
ISSUER = 'UNIVERIN Admin'


def new_token(nbytes=32):
    """A random URL-safe token (for invitation links, sessions, CSRF)."""
    return secrets.token_urlsafe(nbytes)


def hash_token(token):
    return hashlib.sha256(token.encode('utf-8')).hexdigest()


def tokens_match(token, stored_hash):
    return bool(token) and hmac.compare_digest(hash_token(token), stored_hash or '')


# ── Secret storage ──────────────────────────────────────────────────────────

def _fernet():
    # ADMIN_TOTP_KEY (any long random string, set in Railway) keeps these secrets
    # independent of SECRET_KEY. Without it the key comes from SECRET_KEY.
    # Changing either later means every admin must set up the authenticator again.
    source = os.environ.get('ADMIN_TOTP_KEY') or settings.SECRET_KEY
    digest = hashlib.sha256(('univerin-admin-totp:' + source).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(value):
    return _fernet().encrypt(value.encode()).decode()


def decrypt_secret(value):
    try:
        return _fernet().decrypt(value.encode()).decode()
    except (InvalidToken, ValueError):
        return ''


# ── TOTP ────────────────────────────────────────────────────────────────────

def new_totp_secret():
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip('=')


def _code_at(secret, step):
    padded = secret + '=' * (-len(secret) % 8)
    key = base64.b32decode(padded.upper())
    digest = hmac.new(key, struct.pack('>Q', step), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack('>I', digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10 ** TOTP_DIGITS)).zfill(TOTP_DIGITS)


def totp_code(secret, at=None):
    return _code_at(secret, int((at if at is not None else time.time()) // TOTP_STEP))


def verify_totp(secret, code, last_step=0, at=None, window=1):
    """Return the matched time step, or None.

    Accepts one step before or after now (clock drift). A step at or before
    `last_step` is refused, so a code cannot be used twice.
    """
    code = (code or '').strip().replace(' ', '')
    if not secret or len(code) != TOTP_DIGITS or not code.isdigit():
        return None
    now_step = int((at if at is not None else time.time()) // TOTP_STEP)
    for step in range(now_step - window, now_step + window + 1):
        if step > last_step and hmac.compare_digest(_code_at(secret, step), code):
            return step
    return None


def otpauth_uri(secret, email):
    label = quote(f'{ISSUER}:{email}')
    return f'otpauth://totp/{label}?secret={secret}&issuer={quote(ISSUER)}&digits={TOTP_DIGITS}&period={TOTP_STEP}'
