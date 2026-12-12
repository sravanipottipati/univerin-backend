"""Shared permission helpers."""
from rest_framework.permissions import BasePermission


def is_platform_admin(user):
    """True only for accounts flagged staff/admin on the server.

    Phase 9 (12 Dec 2026): user_type 'admin' is NOT enough: sign-up used to let
    anyone choose user_type, so it must never grant admin rights."""
    if not user or not user.is_authenticated:
        return False
    # The custom User model has is_staff / is_admin but no is_superuser,
    # so every attribute is read defensively.
    return bool(
        getattr(user, "is_staff", False)
        or getattr(user, "is_superuser", False)
        or getattr(user, "is_admin", False)
    )


class IsPlatformAdmin(BasePermission):
    message = "Admin access required"

    def has_permission(self, request, view):
        return is_platform_admin(request.user)


SIGNUP_TYPES = ('buyer', 'vendor', 'delivery_partner')


def signup_type(value):
    """The account type a person may choose at sign-up; never 'admin'."""
    return value if value in SIGNUP_TYPES else 'buyer'
