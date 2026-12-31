from django.db import models
from cloudinary.models import CloudinaryField
from django.contrib.auth.models import AbstractBaseUser, BaseUserManager
import uuid
import random
from django.utils import timezone
from datetime import timedelta

class UserManager(BaseUserManager):
    def create_user(self, phone_number, password=None, **extra_fields):
        if not phone_number:
            raise ValueError('Phone number is required')
        user = self.model(phone_number=phone_number, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, phone_number, password=None, **extra_fields):
        extra_fields.setdefault('is_admin', True)
        extra_fields.setdefault('is_staff', True)
        return self.create_user(phone_number, password, **extra_fields)

class User(AbstractBaseUser):
    USER_TYPES = (
        ('buyer',  'Buyer'),
        ('vendor', 'Vendor'),
        ('admin',  'Admin'),
        ('delivery_partner', 'Delivery Partner'),
    )
    id            = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    full_name     = models.CharField(max_length=100)
    phone_number  = models.CharField(max_length=10, unique=True, null=True, blank=True)
    email         = models.EmailField(blank=True, null=True)
    user_type     = models.CharField(max_length=20, choices=USER_TYPES, default='buyer')
    is_active     = models.BooleanField(default=True)
    is_deleted    = models.BooleanField(default=False, db_index=True)
    deleted_at    = models.DateTimeField(null=True, blank=True)
    is_admin      = models.BooleanField(default=False)
    is_staff      = models.BooleanField(default=False)
    fcm_token     = models.TextField(blank=True, null=True)
    # This phone's app has the UNIVERIN order sound (1.0.5 and newer).
    has_order_sound = models.BooleanField(default=False)
    town          = models.CharField(max_length=100, blank=True, null=True)
    profile_photo = models.ImageField(upload_to='profile_photos/', blank=True, null=True)
    created_at    = models.DateTimeField(auto_now_add=True)
    updated_at    = models.DateTimeField(auto_now=True)

    objects = UserManager()

    USERNAME_FIELD  = 'phone_number'
    REQUIRED_FIELDS = ['full_name']

    def __str__(self):
        return f"{self.full_name} ({self.phone_number})"

    def has_perm(self, perm, obj=None):
        return self.is_active and self.is_staff and self.is_admin

    def has_module_perms(self, app_label):
        return self.is_active and self.is_staff and self.is_admin


class Address(models.Model):
    LABEL_CHOICES = (
        ('Home',  'Home'),
        ('Work',  'Work'),
        ('Other', 'Other'),
    )
    id           = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user         = models.ForeignKey(User, on_delete=models.CASCADE, related_name='addresses')
    label        = models.CharField(max_length=50, choices=LABEL_CHOICES, default='Home')
    full_address = models.TextField()
    town         = models.CharField(max_length=100)
    state        = models.CharField(max_length=100, default='Andhra Pradesh')
    pincode      = models.CharField(max_length=10, blank=True, null=True)
    is_default   = models.BooleanField(default=False)
    created_at   = models.DateTimeField(auto_now_add=True)
    # The exact point (founder, 31 Dec 2026): picking a saved address must not look the text up again, because
    # in small towns that gives the middle of the town. 'rider' = a delivery partner saved it at the door.
    latitude        = models.FloatField(null=True, blank=True)
    longitude       = models.FloatField(null=True, blank=True)
    location_source = models.CharField(max_length=10, blank=True, default='')   # '', 'map', 'rider'
    location_saved_at = models.DateTimeField(null=True, blank=True)

    def save(self, *args, **kwargs):
        if self.is_default:
            Address.objects.filter(
                user=self.user, is_default=True
            ).exclude(id=self.id).update(is_default=False)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.user.full_name} - {self.label} - {self.town}"


# ─── PASSWORD RESET OTP ───────────────────────────────────────────────────────
class PasswordResetOTP(models.Model):
    id           = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user         = models.ForeignKey(User, on_delete=models.CASCADE, related_name='reset_otps')
    otp          = models.CharField(max_length=6)
    is_used      = models.BooleanField(default=False)
    created_at   = models.DateTimeField(auto_now_add=True)
    expires_at   = models.DateTimeField()

    def save(self, *args, **kwargs):
        if not self.expires_at:
            self.expires_at = timezone.now() + timedelta(minutes=10)
        super().save(*args, **kwargs)

    def is_valid(self):
        return not self.is_used and timezone.now() < self.expires_at

    @staticmethod
    def generate_otp():
        import secrets
        return str(100000 + secrets.randbelow(900000))

    def __str__(self):
        return f"{self.user.phone_number} - OTP: {self.otp}"

# ─── LOGIN NUMBER CHANGE (users/phone_change.py) ──────────────────────────────

class LoginNumberChange(models.Model):
    """A restaurant changing its login number; kept as history."""
    STATUSES = (('otp', 'Waiting for OTP'), ('pending', 'Waiting for approval'), ('done', 'Changed'),
                ('rejected', 'Rejected'), ('withdrawn', 'Withdrawn'))
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='login_number_changes')
    old_phone = models.CharField(max_length=10, blank=True)
    new_phone = models.CharField(max_length=10)
    old_lost = models.BooleanField(default=False)
    status = models.CharField(max_length=10, choices=STATUSES, default='otp')
    old_code = models.CharField(max_length=6, blank=True)
    new_code = models.CharField(max_length=6, blank=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    expires_at = models.DateTimeField()
    started_by = models.CharField(max_length=120, blank=True, default='')   # admin, when the seller cannot log in
    decided_by = models.CharField(max_length=120, blank=True, default='')
    decided_at = models.DateTimeField(null=True, blank=True)
    reason = models.CharField(max_length=300, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)


# ─── ACCOUNT DELETION REQUEST TRACKING ────────────────────────────────────────

class AccountDeletionRequest(models.Model):
    STATUS_CHOICES = (
        ('pending', 'Pending'),
        ('processing', 'Processing'),
        ('completed', 'Completed'),
        ('rejected', 'Rejected'),
        ('failed', 'Failed'),
        ('cancelled', 'Cancelled'),
    )

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    # Preserve the audit record if the original user is eventually deleted.
    user = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='deletion_requests',
    )

    account_type = models.CharField(max_length=20)

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='pending',
        db_index=True,
    )

    retention_summary = models.TextField(blank=True, default='')
    failure_reason = models.TextField(blank=True, default='')

    requested_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-requested_at']

    def __str__(self):
        return f"Deletion Request {self.id} - {self.status}"

from users.deletion.cleanup_models import AccountDeletionAsset

from users.deletion.reconciliation_models import (
    AccountDeletionReconciliationAccess,
)

from users.deletion.reconciliation_models import (
    AccountDeletionReconciliationAudit,
    AutomaticDeletionVerificationAudit,
)


class Feedback(models.Model):
    """What a buyer, restaurant or delivery partner told UNIVERIN from the app (users/feedback.py)."""
    KINDS = (('idea', 'Idea'), ('problem', 'Problem'), ('praise', 'I like it'), ('other', 'Other'))
    STATUSES = (('new', 'New'), ('done', 'Done'))
    user        = models.ForeignKey(User, on_delete=models.CASCADE, related_name='feedback')
    role        = models.CharField(max_length=20)                      # user_type when it was sent
    town        = models.CharField(max_length=100, blank=True, default='', db_index=True)
    kind        = models.CharField(max_length=10, choices=KINDS)
    rating      = models.PositiveSmallIntegerField(null=True, blank=True)
    message     = models.CharField(max_length=1000)
    app_version = models.CharField(max_length=20, blank=True, default='')
    error_code  = models.CharField(max_length=12, blank=True, default='')   # E-1234 from the app's error screen
    status      = models.CharField(max_length=10, choices=STATUSES, default='new', db_index=True)
    reply       = models.CharField(max_length=1000, blank=True, default='')
    replied_by  = models.CharField(max_length=120, blank=True, default='')
    replied_at  = models.DateTimeField(null=True, blank=True)
    created_at  = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']


class OfferMessageChoice(models.Model):
    """The buyer's yes or no to offer messages (founder's rewards specification, 2.4). Every change is a new row,
    so we can show what was chosen and when. Order messages never depend on it."""
    PLACES = (('ask', 'Asked on Home'), ('profile', 'Profile'))
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='offer_message_choices')
    yes = models.BooleanField()
    place = models.CharField(max_length=10, choices=PLACES)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']


class FeedbackPhoto(models.Model):
    """A screenshot sent with feedback (up to 3), founder 22 Dec 2026."""
    feedback = models.ForeignKey(Feedback, on_delete=models.CASCADE, related_name='photos')
    image = CloudinaryField('image', folder='univerin/feedback')
    created_at = models.DateTimeField(auto_now_add=True)


class AppErrorGroup(models.Model):
    """One kind of app error (same message and place), counted every time it happens (founder 22 Dec 2026)."""
    fingerprint = models.CharField(max_length=64, unique=True)
    message = models.CharField(max_length=500)
    stack = models.TextField(blank=True, default='')
    screen = models.CharField(max_length=80, blank=True, default='')
    count = models.PositiveIntegerField(default=0)
    first_seen = models.DateTimeField()
    last_seen = models.DateTimeField(db_index=True)
    last_version = models.CharField(max_length=20, blank=True, default='')
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.CharField(max_length=120, blank=True, default='')

    class Meta:
        ordering = ['-last_seen']


class AppErrorEvent(models.Model):
    """One time an error happened on one phone. The code (E-1234) is what the user sees and can tell support."""
    group = models.ForeignKey(AppErrorGroup, on_delete=models.CASCADE, related_name='events')
    user = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    code = models.CharField(max_length=12, db_index=True)
    fatal = models.BooleanField(default=False)
    screen = models.CharField(max_length=80, blank=True, default='')
    app_version = models.CharField(max_length=20, blank=True, default='')
    platform = models.CharField(max_length=20, blank=True, default='')
    device = models.CharField(max_length=80, blank=True, default='')
    role = models.CharField(max_length=20, blank=True, default='')
    town = models.CharField(max_length=100, blank=True, default='')
    happened_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-happened_at']
