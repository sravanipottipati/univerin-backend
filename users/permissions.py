"""Shared permission helpers."""
from rest_framework.permissions import BasePermission


def is_platform_admin(user):
    """True for Django staff/superusers and app accounts with user_type 'admin'."""
    if not user or not user.is_authenticated:
        return False
    return bool(
        user.is_staff
        or user.is_superuser
        or getattr(user, "user_type", None) == "admin"
    )


class IsPlatformAdmin(BasePermission):
    message = "Admin access required"

    def has_permission(self, request, view):
        return is_platform_admin(request.user)
