"""Create test accounts and a test shop on the STAGING server only.

Usage (on the staging service):  python manage.py seed_staging
Safe to run more than once: existing records are reused, not duplicated.
"""
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from delivery_partner.models import DeliveryPartner
from users.models import User
from vendors.models import Product, Vendor

TOWN = "Railway Kodur"

ACCOUNTS = [
    # phone, name, user_type   (fixed OTPs come from PLAY_REVIEW_OTP_ACCOUNTS)
    ("9000000001", "Test Buyer", "buyer"),
    ("9000000002", "Test Seller", "vendor"),
    ("9000000003", "Test Delivery Partner", "delivery_partner"),
    ("9000000004", "Test Admin", "admin"),
]

PRODUCTS = [
    ("Sona Masoori Rice 5 kg", "grocery_staples", "320.00", "350.00"),
    ("Toor Dal 1 kg", "grocery_staples", "145.00", "160.00"),
    ("Sunflower Oil 1 L", "grocery_staples", "155.00", "170.00"),
    ("Tomatoes 1 kg", "vegetables", "30.00", "40.00"),
    ("Bananas 1 dozen", "fruits", "60.00", "70.00"),
]


class Command(BaseCommand):
    help = "Seed staging with test buyer, seller, delivery partner, admin and a test shop."

    def handle(self, *args, **options):
        env = getattr(settings, "ACCOUNT_DELETION_RAILWAY_ENVIRONMENT", "")
        if env != "staging":
            raise CommandError(
                f"Refusing to run: RAILWAY_ENVIRONMENT_NAME is {env!r}, not 'staging'."
            )

        users = {}
        for phone, name, user_type in ACCOUNTS:
            user, created = User.objects.get_or_create(
                phone_number=phone,
                defaults={"full_name": name, "user_type": user_type, "town": TOWN},
            )
            # Staff/admin-flagged accounts may not use fixed test OTPs
            # (see verify_login_otp), so the test admin is an app-level
            # admin via user_type only.
            if user_type == "admin" and (user.is_staff or user.is_admin):
                user.is_staff = False
                user.is_admin = False
                user.save(update_fields=["is_staff", "is_admin"])
            users[user_type] = user
            self.stdout.write(f"{'created' if created else 'exists '}  {user_type:16} {phone}")

        vendor, created = Vendor.objects.get_or_create(
            user=users["vendor"],
            defaults=dict(
                shop_name="Test Kirana (Staging)",
                category="supermarket",
                description="Test shop for staging only",
                phone_number="9000000002",
                address="Main Road",
                town=TOWN,
                latitude=14.2,
                longitude=79.2,
                delivery_radius=50.0,
                min_order=Decimal("0"),
                status="approved",
                is_open=True,
                is_visible=True,
            ),
        )
        self.stdout.write(f"{'created' if created else 'exists '}  shop             {vendor.shop_name}")

        for name, category, price, mrp in PRODUCTS:
            _, created = Product.objects.get_or_create(
                vendor=vendor,
                name=name,
                defaults=dict(
                    category=category,
                    price=Decimal(price),
                    mrp=Decimal(mrp),
                    is_available=True,
                ),
            )
            self.stdout.write(f"{'created' if created else 'exists '}  product          {name}")

        dp, created = DeliveryPartner.objects.get_or_create(
            user=users["delivery_partner"],
            defaults=dict(vehicle_type="bike", vehicle_number="AP00TEST0001", status="approved"),
        )
        self.stdout.write(f"{'created' if created else 'exists '}  delivery partner approved")
        self.stdout.write(self.style.SUCCESS("Staging test data ready."))
