"""UNIVERIN admin & operations system, Phase A (Dec 2026).

Admin accounts are kept apart from buyer, seller and delivery partner accounts:
they have their own email login, password, authenticator (TOTP) secret,
sessions and audit trail. There is no public sign-up: the first Super Admin is
created by a one-time server command, everyone else by invitation.
"""
import uuid

from django.contrib.auth.hashers import check_password, make_password
from django.db import models
from django.utils import timezone


class AdminRole(models.Model):
    """What an admin may do. `permissions` holds permission keys; '*' = all."""
    SUPER_ADMIN = 'super_admin'

    key = models.SlugField(max_length=50, unique=True)
    name = models.CharField(max_length=100)
    description = models.TextField(blank=True, default='')
    # Lower level = more senior. An admin may only invite roles of a higher level.
    level = models.PositiveSmallIntegerField(default=30)
    permissions = models.JSONField(default=list)
    is_system = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['level', 'name']

    def __str__(self):
        return self.name

    def allows(self, permission):
        return '*' in self.permissions or permission in self.permissions


class AdminAccount(models.Model):
    STATUS_ACTIVE = 'active'
    STATUS_SUSPENDED = 'suspended'
    STATUS_CHOICES = ((STATUS_ACTIVE, 'Active'), (STATUS_SUSPENDED, 'Suspended'))

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=120)
    phone_number = models.CharField(max_length=15, blank=True, default='')
    designation = models.CharField(max_length=120, blank=True, default='')
    role = models.ForeignKey(AdminRole, on_delete=models.PROTECT, related_name='accounts')
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_ACTIVE)

    # Which records the admin may see. Phase B replaces town names with
    # region and town records.
    scope_all = models.BooleanField(default=False)
    scope_towns = models.JSONField(default=list, blank=True)
    scope_regions = models.JSONField(default=list, blank=True)  # Region ids; covers every town in them

    password_hash = models.CharField(max_length=256)
    totp_secret_encrypted = models.TextField(blank=True, default='')
    totp_confirmed = models.BooleanField(default=False)
    last_totp_step = models.BigIntegerField(default=0)   # blocks reusing one code

    failed_logins = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    last_login_at = models.DateTimeField(null=True, blank=True)

    invited_by = models.ForeignKey('self', null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='invited_admins')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['full_name']

    def __str__(self):
        return f'{self.full_name} <{self.email}> ({self.role.key})'

    # DRF expects these on request.user
    is_authenticated = True
    is_anonymous = False

    @property
    def is_active(self):
        return self.status == self.STATUS_ACTIVE

    @property
    def is_super_admin(self):
        return self.role.key == AdminRole.SUPER_ADMIN

    def set_password(self, raw):
        self.password_hash = make_password(raw)

    def check_password(self, raw):
        return bool(self.password_hash) and check_password(raw, self.password_hash)

    def is_locked(self):
        return bool(self.locked_until and self.locked_until > timezone.now())

    def can(self, permission):
        return self.is_active and self.role.allows(permission)

    def town_names(self):
        """Every town this admin covers (lower-case), or None for all towns."""
        if self.scope_all:
            return None
        names = {(t or '').strip().lower() for t in self.scope_towns if t}
        if self.scope_regions:
            names |= {n.lower() for n in Town.objects.filter(region_id__in=self.scope_regions)
                      .values_list('name', flat=True)}
        return names

    def sees_town(self, town):
        names = self.town_names()
        return names is None or (town or '').strip().lower() in names


class AdminInvitation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField()
    full_name = models.CharField(max_length=120)
    phone_number = models.CharField(max_length=15, blank=True, default='')
    designation = models.CharField(max_length=120, blank=True, default='')
    role = models.ForeignKey(AdminRole, on_delete=models.PROTECT)
    scope_all = models.BooleanField(default=False)
    scope_towns = models.JSONField(default=list, blank=True)
    scope_regions = models.JSONField(default=list, blank=True)  # Region ids; covers every town in them
    token_hash = models.CharField(max_length=64, unique=True)   # sha256 of the link token
    expires_at = models.DateTimeField()
    invited_by = models.ForeignKey(AdminAccount, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='invitations_sent')
    accepted_at = models.DateTimeField(null=True, blank=True)
    accepted_account = models.ForeignKey(AdminAccount, null=True, blank=True, on_delete=models.SET_NULL,
                                         related_name='+')
    revoked_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def is_usable(self):
        return (self.accepted_at is None and self.revoked_at is None
                and self.expires_at > timezone.now())


class AdminSession(models.Model):
    """A signed-in browser. Only a hash of the cookie and CSRF tokens is stored."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    account = models.ForeignKey(AdminAccount, on_delete=models.CASCADE, related_name='sessions')
    token_hash = models.CharField(max_length=64, unique=True)
    csrf_hash = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(default=timezone.now)
    expires_at = models.DateTimeField()               # absolute limit
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True, default='')
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_reason = models.CharField(max_length=60, blank=True, default='')

    class Meta:
        ordering = ['-last_seen_at']


class AuditLog(models.Model):
    """Append-only record of sensitive actions. Rows are never changed or deleted."""
    id = models.BigAutoField(primary_key=True)
    actor = models.ForeignKey(AdminAccount, null=True, blank=True, on_delete=models.PROTECT,
                              related_name='+')
    actor_email = models.CharField(max_length=254, blank=True, default='')
    actor_role = models.CharField(max_length=50, blank=True, default='')
    action = models.CharField(max_length=60, db_index=True)
    entity = models.CharField(max_length=60, blank=True, default='')
    entity_id = models.CharField(max_length=64, blank=True, default='')
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)
    reason = models.TextField(blank=True, default='')
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=300, blank=True, default='')
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['-id']

    def save(self, *args, **kwargs):
        if self.pk is not None and AuditLog.objects.filter(pk=self.pk).exists():
            raise PermissionError('Audit log entries cannot be changed.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError('Audit log entries cannot be deleted.')


class AdminSetting(models.Model):
    """Settings the Super Admin changes from the admin website (e.g. refund limits)."""
    key = models.SlugField(primary_key=True, max_length=60)
    value = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(AdminAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')

    def __str__(self):
        return self.key


class OrderNote(models.Model):
    """Internal note on an order. Only admins see these."""
    order = models.ForeignKey('orders.Order', on_delete=models.CASCADE, related_name='admin_notes')
    author = models.ForeignKey(AdminAccount, on_delete=models.PROTECT, related_name='+')
    text = models.TextField()
    escalated = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-created_at']


class RefundDecision(models.Model):
    """The admin side of a buyer's refund request: who recommended, who decided, how it was paid."""
    STAGE_RECOMMENDED = 'recommended'
    STAGE_APPROVED = 'approved'
    STAGE_REJECTED = 'rejected'
    STAGE_PAID = 'paid'
    STAGES = ((STAGE_RECOMMENDED, 'Sent for higher approval'), (STAGE_APPROVED, 'Approved'),
              (STAGE_REJECTED, 'Rejected'), (STAGE_PAID, 'Paid'))

    refund = models.OneToOneField('orders.Refund', on_delete=models.CASCADE, related_name='admin_decision')
    stage = models.CharField(max_length=12, choices=STAGES)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    recommended_by = models.ForeignKey(AdminAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    recommended_at = models.DateTimeField(null=True, blank=True)
    recommend_reason = models.TextField(blank=True, default='')
    decided_by = models.ForeignKey(AdminAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_reason = models.TextField(blank=True, default='')
    paid_by = models.ForeignKey(AdminAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    paid_at = models.DateTimeField(null=True, blank=True)
    paid_reference = models.CharField(max_length=100, blank=True, default='')



class Region(models.Model):
    """A group of towns (founder's document, section 6)."""
    name = models.CharField(max_length=80, unique=True)
    state = models.CharField(max_length=80, default='Andhra Pradesh')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Town(models.Model):
    STATUS_PLANNED, STATUS_LAUNCHING, STATUS_LIVE, STATUS_PAUSED = 'planned', 'launching', 'live', 'paused'
    STATUSES = ((STATUS_PLANNED, 'Planned'), (STATUS_LAUNCHING, 'Launching soon'),
                (STATUS_LIVE, 'Live'), (STATUS_PAUSED, 'Paused'))

    # Matches Vendor.town / User.town text (case-insensitive).
    name = models.CharField(max_length=100, unique=True)
    region = models.ForeignKey(Region, null=True, blank=True, on_delete=models.SET_NULL, related_name='towns')
    district = models.CharField(max_length=80, blank=True, default='')
    status = models.CharField(max_length=12, choices=STATUSES, default=STATUS_LIVE)
    launched_on = models.DateField(null=True, blank=True)
    # The town's area (founder, 19 Dec 2026): a village inside it, like Utukuru, belongs to this town.
    latitude = models.FloatField(null=True, blank=True)
    longitude = models.FloatField(null=True, blank=True)
    radius_km = models.DecimalField(max_digits=4, decimal_places=1, null=True, blank=True)     # empty = no area set
    villages = models.JSONField(default=list, blank=True)      # names counted as this town when there is no location
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class BuyerHold(models.Model):
    """A buyer suspended from placing orders. Removing the row lifts the hold;
    the audit log keeps the history."""
    user = models.OneToOneField('users.User', on_delete=models.CASCADE, related_name='admin_hold')
    reason = models.TextField()
    created_by = models.ForeignKey(AdminAccount, on_delete=models.PROTECT, related_name='+')
    created_at = models.DateTimeField(default=timezone.now)


class BuyerNote(models.Model):
    """Support note about a buyer. Only admins see these."""
    user = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='admin_buyer_notes')
    author = models.ForeignKey(AdminAccount, on_delete=models.PROTECT, related_name='+')
    text = models.TextField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-created_at']


class CommercialRule(models.Model):
    """One version of a commercial rate for a scope (founder's document, section 8).

    Precedence: restaurant > town > region > global. Rules are never edited
    after approval; a change is a new version that replaces the old one from
    its start date, so past orders keep the version they were priced with.
    """
    TYPES = (
        ('commission_rate', 'Commission (% of food value before GST)'),
        ('contribution_rate', 'Restaurant delivery contribution (% of food value before GST)'),
        ('platform_fee', 'Platform fee (₹ per order, before GST)'),
        ('mov', 'Free-delivery minimum order value (₹, food before GST)'),
        ('margin_rate', 'Model A: UNIVERIN margin (% added to the seller price)'),
        ('allocation_rate', 'Model A: delivery allocation (% of seller price, from the margin)'),
    )
    LEVELS = (('restaurant', 'Restaurant agreement'), ('town', 'Town'), ('region', 'Region'), ('global', 'Global default'))
    STATUSES = (('draft', 'Draft'), ('pending', 'Pending approval'), ('approved', 'Approved'),
                ('rejected', 'Rejected'), ('cancelled', 'Cancelled'))

    name = models.CharField(max_length=120)
    rule_type = models.CharField(max_length=20, choices=TYPES)
    level = models.CharField(max_length=12, choices=LEVELS)
    region = models.ForeignKey(Region, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    town = models.ForeignKey(Town, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    vendor = models.ForeignKey('vendors.Vendor', null=True, blank=True, on_delete=models.PROTECT, related_name='commercial_rules')
    value = models.DecimalField(max_digits=10, decimal_places=3)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUSES, default='draft')
    version = models.PositiveIntegerField(default=1)
    replaces = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT, related_name='replaced_by')
    change_reason = models.TextField()
    created_by = models.ForeignKey(AdminAccount, on_delete=models.PROTECT, related_name='+')
    created_at = models.DateTimeField(default=timezone.now)
    approved_by = models.ForeignKey(AdminAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)
    decision_reason = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['-created_at']

    def scope_key(self):
        return (self.rule_type, self.level, self.region_id, self.town_id, self.vendor_id)

    def phase(self, at=None):
        """draft / pending / scheduled / active / expired / rejected / cancelled"""
        if self.status != 'approved':
            return self.status
        at = at or timezone.now()
        if self.starts_at > at:
            return 'scheduled'
        if self.ends_at and self.ends_at <= at:
            return 'expired'
        return 'active'


class Alert(models.Model):
    """Something an admin should look at (founder's document, section 17).

    Opened by the alert scan; closed automatically when the problem goes away,
    or by an admin with a note. `key` stops the same problem opening twice.
    """
    SEVERITIES = (('info', 'Info'), ('warning', 'Warning'), ('critical', 'Critical'))
    STATUSES = (('open', 'Open'), ('acknowledged', 'Being handled'), ('resolved', 'Resolved'))

    key = models.CharField(max_length=120, db_index=True)
    kind = models.CharField(max_length=40)
    severity = models.CharField(max_length=10, choices=SEVERITIES)
    title = models.CharField(max_length=200)
    detail = models.TextField(blank=True, default='')
    town = models.CharField(max_length=100, blank=True, default='')
    entity = models.CharField(max_length=30, blank=True, default='')
    entity_id = models.CharField(max_length=64, blank=True, default='')
    status = models.CharField(max_length=14, choices=STATUSES, default='open')
    assigned_to = models.ForeignKey(AdminAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    created_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(AdminAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name='+')
    resolution = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['status', 'key'])]


class ApprovalRequest(models.Model):
    """An action that needs a senior admin's yes (founder's document, section 16).

    Today: a Town Admin's request to suspend a restaurant (founder, 11 Dec 2026).
    """
    KINDS = (('restaurant_suspend', 'Suspend a restaurant'),)
    STATUSES = (('pending', 'Waiting'), ('approved', 'Approved'), ('rejected', 'Rejected'), ('cancelled', 'Cancelled'))

    kind = models.CharField(max_length=30, choices=KINDS)
    entity_id = models.CharField(max_length=64)
    town = models.CharField(max_length=100, blank=True, default='')
    title = models.CharField(max_length=200)
    reason = models.TextField()
    status = models.CharField(max_length=10, choices=STATUSES, default='pending')
    requested_by = models.ForeignKey(AdminAccount, on_delete=models.PROTECT, related_name='+')
    requested_at = models.DateTimeField(default=timezone.now)
    decided_by = models.ForeignKey(AdminAccount, null=True, blank=True, on_delete=models.PROTECT, related_name='+')
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_reason = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['-requested_at']


class SimulatorAssumptions(models.Model):
    """Business Simulator settings (founder's specification, 20 Dec 2026). Never edited: a change is a new row,
    and every simulation keeps the version it used. Nothing here changes real prices or orders."""
    values = models.JSONField()
    confirmed = models.JSONField(default=list, blank=True)     # keys the founder has confirmed; others show "not confirmed"
    reason = models.CharField(max_length=300, blank=True, default='')
    created_by = models.CharField(max_length=120, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']


class SimulatorScenario(models.Model):
    """A saved simulation. It keeps its own copy of the settings and the result, so later setting changes never alter it."""
    KINDS = (('offer', 'Offer'), ('rider', 'Rider incentive'), ('rewards', 'Buyer rewards'), ('combined', 'Combined campaign'))
    name = models.CharField(max_length=80)
    kind = models.CharField(max_length=10, choices=KINDS, default='combined')
    campaign = models.JSONField()
    values = models.JSONField()
    result = models.JSONField()
    settings_version = models.PositiveIntegerField(default=0)
    # Part 3: approval starts nothing; the offer it was sent to waits for its own approval.
    STATUSES = (('draft', 'Saved'), ('submitted', 'Waiting for approval'), ('approved', 'Approved'), ('rejected', 'Rejected'))
    status = models.CharField(max_length=10, choices=STATUSES, default='draft')
    decided_by = models.CharField(max_length=120, blank=True, default='')
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=300, blank=True, default='')
    offer = models.ForeignKey('offers.UniverinOffer', on_delete=models.SET_NULL, null=True, blank=True, related_name='simulations')
    created_by = models.CharField(max_length=120, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-id']
