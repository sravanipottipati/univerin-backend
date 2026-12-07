"""Shared permission helpers."""
from rest_framework.permissions import BasePermission


def is_platform_admin(user):
    """True for Django staff/superusers and app accounts with user_type 'admin'."""
    if not user or not user.is_authenticated:
        return False
    # The custom User model has is_staff / is_admin but no is_superuser,
    # so every attribute is read defensively.
    return bool(
        getattr(user, "is_staff", False)
        or getattr(user, "is_superuser", False)
        or getattr(user, "is_admin", False)
        or getattr(user, "user_type", None) == "admin"
    )


class IsPlatformAdmin(BasePermission):
    message = "Admin access required"

    def has_permission(self, request, view):
        return is_platform_admin(request.user)
