from django.db import models
from cloudinary.models import CloudinaryField
from users.models import User
import uuid


class DeliveryPartner(models.Model):
    """
    DP-specific profile data — vehicle details and KYC documents.
    Linked one-to-one to the existing User model (user_type='delivery_partner').
    Authentication itself is handled entirely by the users app (see Section 1).
    """

    VEHICLE_CHOICES = (
        ('bike',    'Bike'),
        ('scooter', 'Scooter'),
        ('bicycle', 'Bicycle'),
    )

    STATUS_CHOICES = (
        ('pending_kyc',          'Pending KYC'),
        ('pending_verification', 'Pending Verification'),
        ('approved',             'Approved'),
        ('rejected',             'Rejected'),
        ('on_hold',              'On hold'),       # founder, 31 Dec 2026: an approved partner stopped for a while
    )

    id   = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='delivery_partner')

    vehicle_type    = models.CharField(max_length=10, choices=VEHICLE_CHOICES, blank=True, null=True)
    vehicle_number  = models.CharField(max_length=20, blank=True, null=True)

    aadhaar_number           = models.CharField(max_length=12, blank=True, null=True)
    aadhaar_document          = CloudinaryField('image', folder='univerin/dp_documents/aadhaar', blank=True, null=True)
    pan_number                = models.CharField(max_length=10, blank=True, null=True)
    pan_document               = CloudinaryField('image', folder='univerin/dp_documents/pan', blank=True, null=True)
    driving_licence_number    = models.CharField(max_length=20, blank=True, null=True)
    driving_licence_document  = CloudinaryField('image', folder='univerin/dp_documents/dl', blank=True, null=True)
    selfie_photo               = CloudinaryField('image', folder='univerin/dp_documents/selfie', blank=True, null=True)

    status           = models.CharField(max_length=25, choices=STATUS_CHOICES, default='pending_kyc')
    rejection_reason = models.TextField(blank=True, null=True)

    # Where the partner's earnings are paid (Phase 7 settlements, 12 Dec 2026).
    payout_method = models.CharField(max_length=4, choices=(('upi', 'UPI'), ('bank', 'Bank account')), blank=True, default='')
    upi_id = models.CharField(max_length=100, blank=True, default='')
    bank_account_name = models.CharField(max_length=120, blank=True, default='')
    bank_account_number = models.CharField(max_length=20, blank=True, default='')
    bank_ifsc = models.CharField(max_length=11, blank=True, default='')
    payout_updated_at = models.DateTimeField(null=True, blank=True)

    is_online = models.BooleanField(default=False)
    current_latitude = models.FloatField(null=True, blank=True)
    current_longitude = models.FloatField(null=True, blank=True)
    location_updated_at = models.DateTimeField(null=True, blank=True)
    # The partner's app can show more than one order (sent with the location, from 1.0.5 on).
    carries_many = models.BooleanField(default=False)
    # Going home mode (delivery_partner/assistant.py): only orders towards this place.
    home_latitude = models.FloatField(null=True, blank=True)
    home_longitude = models.FloatField(null=True, blank=True)
    going_home_until = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "delivery_partner_profiles"
        verbose_name = "Delivery Partner Profile"
        verbose_name_plural = "Delivery Partner Profiles"

    def __str__(self):
        return f"{self.user.full_name} ({self.user.phone_number}) — {self.status}"

    # ── Online sessions (founder's addendum B, 12 Dec 2026) ──────────────
    # Every change of is_online, from any code path, opens or closes an
    # OnlineSession, so the history is complete without touching each view.
    @classmethod
    def from_db(cls, db, field_names, values):
        obj = super().from_db(db, field_names, values)
        obj._loaded_is_online = obj.__dict__.get('is_online')
        return obj

    def save(self, *args, **kwargs):
        before = getattr(self, '_loaded_is_online', None if self._state.adding else self.is_online)
        ended_by = getattr(self, '_offline_reason', 'partner')
        super().save(*args, **kwargs)
        if before is not None and bool(before) == bool(self.is_online):
            self._loaded_is_online = self.is_online
            return
        if before is None and not self.is_online:
            self._loaded_is_online = self.is_online
            return
        from django.utils import timezone
        now = timezone.now()
        if self.is_online:
            OnlineSession.objects.filter(partner=self, ended_at__isnull=True).update(ended_at=now, ended_by='system')
            OnlineSession.objects.create(partner=self, started_at=now, town=(self.user.town or '') if self.user_id else '')
        else:
            OnlineSession.objects.filter(partner=self, ended_at__isnull=True).update(ended_at=now, ended_by=ended_by)
        self._loaded_is_online = self.is_online

    def has_all_documents(self):
        return bool(
            self.aadhaar_document and self.driving_licence_document and
            self.selfie_photo and self.vehicle_type and self.vehicle_number
        )

    def missing_for_approval(self):
        """What an admin still needs before approving (founder, 31 Dec 2026: documents and selfie are mandatory)."""
        need = [('Aadhaar card photo', self.aadhaar_document), ('Driving licence photo', self.driving_licence_document),
                ('Selfie', self.selfie_photo), ('Vehicle type', self.vehicle_type), ('Vehicle number', self.vehicle_number),
                ('Payout details (bank account or UPI)', (self.payout_method == 'upi' and self.upi_id)
                 or (self.payout_method == 'bank' and self.bank_account_number and self.bank_ifsc))]
        return [name for name, have in need if not have]

    def submit_for_verification(self):
        if self.status == 'pending_kyc' and self.has_all_documents():
            self.status = 'pending_verification'
            self.save(update_fields=['status', 'updated_at'])

class OnlineSession(models.Model):
    """One stretch of time a partner was online (addendum B). Kept apart from earnings."""
    ENDED_BY = (('partner', 'Partner went offline'), ('admin', 'Set offline by admin'),
                ('no_signal', 'No location for 30 minutes'), ('system', 'Closed by system'))
    partner = models.ForeignKey(DeliveryPartner, on_delete=models.CASCADE, related_name='online_sessions')
    town = models.CharField(max_length=100, blank=True, default='')
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)
    ended_by = models.CharField(max_length=12, choices=ENDED_BY, blank=True, default='')

    class Meta:
        ordering = ['-started_at']
        indexes = [models.Index(fields=['partner', 'started_at']), models.Index(fields=['town', 'started_at'])]


class AvailabilityPreference(models.Model):
    """When a partner expects to work. Information only, never a compulsory shift."""
    partner = models.OneToOneField(DeliveryPartner, on_delete=models.CASCADE, related_name='availability')
    days = models.JSONField(default=list, blank=True)   # 0=Mon … 6=Sun
    start_time = models.TimeField(null=True, blank=True)
    end_time = models.TimeField(null=True, blank=True)
    preferred_town = models.CharField(max_length=100, blank=True, default='')
    unavailable_until = models.DateField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True, default='')
    updated_at = models.DateTimeField(auto_now=True)


class PartnerSOS(models.Model):
    """A partner asked for urgent help. Open until they say they are safe (or 12 hours)."""
    partner = models.ForeignKey(DeliveryPartner, on_delete=models.CASCADE, related_name='sos_calls')
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']


class RiderReferralCode(models.Model):
    """A rider's own code to bring other riders (founder, 28 Dec 2026)."""
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='rider_referral_code')
    code = models.CharField(max_length=10, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)


class RiderReferral(models.Model):
    """One rider brought by another (founder's Rewards Guide, 28 Dec 2026): Rs 200 when the new rider completes
    20 valid deliveries, another Rs 300 at 50; at most Rs 500 per rider. `plan` is the rule saved at the time the
    code was used, so a later change does not alter it; `paid_steps` says how many steps are already paid."""
    STATUSES = (('waiting', 'Waiting'), ('done', 'All rewards paid'), ('void', 'Not counted'))
    referrer = models.ForeignKey(User, on_delete=models.PROTECT, related_name='riders_referred')
    referred = models.OneToOneField(User, on_delete=models.PROTECT, related_name='rider_referred_by')
    status = models.CharField(max_length=10, choices=STATUSES, default='waiting')
    plan = models.JSONField(default=list)            # [{"at": 20, "amount": "200"}, {"at": 50, "amount": "300"}]
    paid_steps = models.PositiveSmallIntegerField(default=0)
    note = models.CharField(max_length=200, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
