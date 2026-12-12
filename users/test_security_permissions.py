"""Phase 0 security checks: secure-by-default API and admin-only exports."""
from types import SimpleNamespace

from django.conf import settings
from django.test import SimpleTestCase
from django.urls import Resolver404, resolve
from rest_framework.permissions import AllowAny
from rest_framework.test import APIRequestFactory, force_authenticate

from invoices import excel_views
from users.permissions import is_platform_admin
from users import views as user_views


def make_user(**kw):
    base = dict(id=1, is_authenticated=True, is_active=True, is_staff=False,
                is_superuser=False, user_type="buyer")
    base.update(kw)
    return SimpleNamespace(**base)


class DefaultPermissionTests(SimpleTestCase):
    def test_default_requires_login(self):
        self.assertEqual(
            settings.REST_FRAMEWORK["DEFAULT_PERMISSION_CLASSES"],
            ("rest_framework.permissions.IsAuthenticated",),
        )

    def test_public_auth_views_stay_public(self):
        for cls in (user_views.RegisterView, user_views.LoginView,
                    user_views.ForgotPasswordView, user_views.ResetPasswordView,
                    user_views.VerifyOTPView):
            self.assertIn(AllowAny, cls.permission_classes, cls.__name__)


class PlatformAdminHelperTests(SimpleTestCase):
    def test_roles(self):
        self.assertFalse(is_platform_admin(make_user()))
        self.assertFalse(is_platform_admin(make_user(user_type="vendor")))
        self.assertTrue(is_platform_admin(make_user(is_staff=True)))
        self.assertTrue(is_platform_admin(make_user(is_superuser=True)))
        # Phase 9: user_type "admin" alone is NOT admin (anyone could choose it at sign-up).
        self.assertFalse(is_platform_admin(make_user(user_type="admin")))
        self.assertTrue(is_platform_admin(make_user(user_type="admin", is_admin=True)))
        self.assertFalse(is_platform_admin(SimpleNamespace(is_authenticated=False)))
        self.assertFalse(is_platform_admin(None))


class RealUserModelTests(SimpleTestCase):
    """Use the real User model (unsaved) so missing fields are caught."""

    def test_real_buyer_is_not_admin(self):
        from users.models import User
        self.assertFalse(is_platform_admin(User(phone_number="9000000001", user_type="buyer")))

    def test_real_admin_type_without_staff_is_not_admin(self):
        from users.models import User
        self.assertFalse(is_platform_admin(User(phone_number="9000000004", user_type="admin")))
        self.assertTrue(is_platform_admin(User(phone_number="9000000004", user_type="admin", is_admin=True)))

    def test_real_buyer_gets_403_not_500_on_admin_export(self):
        from users.models import User
        request = APIRequestFactory().get("/x/?month=1&year=2026")
        force_authenticate(request, user=User(phone_number="9000000001", user_type="buyer"))
        self.assertEqual(excel_views.admin_billing_excel(request).status_code, 403)


class AdminExportTests(SimpleTestCase):
    EXPORTS = ("admin_billing_excel", "platform_invoices_zip",
               "commission_invoices_zip", "tcs_excel", "tds_excel")

    def setUp(self):
        self.factory = APIRequestFactory()

    def test_buyer_and_vendor_are_blocked(self):
        for user in (make_user(), make_user(user_type="vendor")):
            for name in self.EXPORTS:
                request = self.factory.get("/x/?month=1&year=2026")
                force_authenticate(request, user=user)
                response = getattr(excel_views, name)(request)
                self.assertEqual(response.status_code, 403, (name, user.user_type))

    def test_anonymous_is_blocked(self):
        for name in self.EXPORTS:
            response = getattr(excel_views, name)(self.factory.get("/x/"))
            self.assertIn(response.status_code, (401, 403), name)


class RemovedEndpointTests(SimpleTestCase):
    def test_public_fix_gps_endpoint_removed(self):
        with self.assertRaises(Resolver404):
            resolve("/api/vendors/fix-gps/")
