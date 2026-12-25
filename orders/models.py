from django.utils import timezone
from django.db import models
from users.models import User
from vendors.models import Vendor, Product
import uuid


# ── Readable order number like UNI-250401-7823 ────────────────────────────────
def generate_order_number(vendor=None):
    from django.db import connection
    from django.utils import timezone

    # India date for both the number and the count, so the daily number restarts at midnight.
    today = timezone.localdate()
    date = today.strftime("%y%m%d")

    if vendor and getattr(vendor, "shop_name", None):
        words = vendor.shop_name.strip().split()
        initials = "".join(w[0].upper() for w in words if w)[:3]
    else:
        initials = "UNI"

    # During a fresh migration, this column may not exist yet.
    # Inspect the database schema before querying Order.
    with connection.cursor() as cursor:
        columns = {
            column.name
            for column in connection.introspection.get_table_description(
                cursor, Order._meta.db_table
            )
        } if Order._meta.db_table in connection.introspection.table_names() else set()

    if "order_number" not in columns:
        return f"UNI-{date}-{initials}{uuid.uuid4().hex[:6].upper()}"

    today_count = Order.objects.filter(
        vendor=vendor,
        created_at__date=today
    ).count() + 1

    seq = str(today_count).zfill(3)
    # Another shop can have the same initials. Add a letter, so the shop still sees
    # its own short daily number (RB001 -> RBA001).
    for letter in ("", *"ABCDEFGHJKLMNPQRSTUVWXYZ"):
        order_number = f"UNI-{date}-{initials}{letter}{seq}"
        if not Order.objects.filter(order_number=order_number).exists():
            return order_number
    return f"UNI-{date}-{initials}{uuid.uuid4().hex[:6].upper()}"


class Order(models.Model):
    STATUS_CHOICES = (
        ('placed',     'Placed'),
        ('accepted',   'Accepted'),
        ('rejected',   'Rejected'),
        ('preparing',  'Preparing'),
        ('dispatched', 'Dispatched'),
        ('delivered',  'Delivered'),
        ('cancelled',  'Cancelled'),
    )
    PAYMENT_CHOICES = (
        ('cod',    'Cash on Delivery'),
        ('online', 'Online Payment'),
    )

    id               = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order_number     = models.CharField(max_length=20, unique=True, default=generate_order_number, editable=False)
    buyer            = models.ForeignKey(User, on_delete=models.CASCADE, related_name='orders')
    vendor           = models.ForeignKey(Vendor, on_delete=models.CASCADE, related_name='orders')
    status           = models.CharField(max_length=20, choices=STATUS_CHOICES, default='placed')
    total_amount     = models.DecimalField(max_digits=10, decimal_places=2)
    platform_fee     = models.DecimalField(max_digits=6, decimal_places=2, default=10)
    delivery_fee     = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    gst_on_delivery  = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    commission_rate  = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    commission_amount= models.DecimalField(max_digits=8, decimal_places=2, default=0)
    gst_on_platform  = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    tcs_amount       = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    subtotal         = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    delivery_address = models.TextField()
    delivery_latitude = models.FloatField(null=True, blank=True)
    delivery_longitude = models.FloatField(null=True, blank=True)
    # Optional number of the person receiving the order (blank = the buyer).
    receiver_phone   = models.CharField(max_length=10, blank=True, default='')
    receiver_name    = models.CharField(max_length=60, blank=True, default='')   # ordering for family (25 Dec 2026)
    instructions     = models.TextField(blank=True, null=True)
    payment_mode          = models.CharField(max_length=10, choices=PAYMENT_CHOICES, default='cod')
    # Where the buyer ordered from (25 Dec 2026): the app or the website.
    channel               = models.CharField(max_length=10, choices=[('app', 'App'), ('web', 'Website')], default='app', db_index=True)
    # Scheduled orders (25 Dec 2026): delivered at this time; null = as soon as possible.
    scheduled_for         = models.DateTimeField(null=True, blank=True, db_index=True)
    scheduled_reminded_at = models.DateTimeField(null=True, blank=True)
    client_request_id     = models.UUIDField(null=True, blank=True, db_index=True)
    client_request_hash   = models.CharField(max_length=64, null=True, blank=True)
    payment_status        = models.CharField(max_length=20, default='pending')
    razorpay_order_id     = models.CharField(max_length=100, blank=True, null=True)
    razorpay_payment_id   = models.CharField(max_length=100, blank=True, null=True)
    # Set only when this order came from a multi-shop payment. Empty = a normal order.
    multi_checkout        = models.ForeignKey('orders.MultiShopCheckout', on_delete=models.PROTECT,
                                              null=True, blank=True, related_name='orders')
    created_at       = models.DateTimeField(auto_now_add=True)
    updated_at       = models.DateTimeField(auto_now=True)
    # When each stage happened (Dec 2026), for real preparation and delivery times.
    accepted_at          = models.DateTimeField(null=True, blank=True)
    partner_assigned_at  = models.DateTimeField(null=True, blank=True)
    picked_up_at         = models.DateTimeField(null=True, blank=True)
    delivered_at         = models.DateTimeField(null=True, blank=True)
    closed_at            = models.DateTimeField(null=True, blank=True)  # cancelled or rejected
    # Seller's preparation time (founder, 13 Dec 2026): chosen on accept (default 10 min), +5 min any time.
    prep_minutes         = models.PositiveSmallIntegerField(null=True, blank=True)
    ready_at             = models.DateTimeField(null=True, blank=True)
    food_ready_at        = models.DateTimeField(null=True, blank=True)  # the seller said the food is ready
    # How the partner confirmed the packet at pickup (orders/pickup.py). Empty = older app, no check.
    PICKUP_CHECKS = (('scan', 'QR scanned'), ('code', 'Code typed'), ('none', 'No code at the shop'))
    pickup_check         = models.CharField(max_length=5, blank=True, default='', choices=PICKUP_CHECKS)

    # ── Delivery Partner fields ──────────────────────────────────
    DP_STATUS_CHOICES = (
        ('unassigned',       'Unassigned'),
        ('offered',          'Offered'),
        ('accepted',         'Accepted'),
        ('arrived_at_shop',  'Arrived at Shop'),
        ('picked_up',        'Picked Up'),
        ('arrived_at_buyer', 'Arrived at Buyer'),
        ('delivered',        'Delivered'),
    )
    delivery_partner  = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='deliveries')
    dp_status         = models.CharField(max_length=20, choices=DP_STATUS_CHOICES, default='unassigned')
    delivery_otp      = models.CharField(max_length=6, blank=True, null=True)
    delivery_otp_attempts = models.PositiveSmallIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['razorpay_payment_id'],
                condition=(
                    models.Q(razorpay_payment_id__isnull=False)
                    & ~models.Q(razorpay_payment_id='')
                    # Orders of one multi-shop payment share its payment ID.
                    & models.Q(multi_checkout__isnull=True)
                ),
                name='unique_nonempty_razorpay_payment_id',
            ),
            models.UniqueConstraint(
                fields=['buyer', 'client_request_id'],
                condition=models.Q(
                    payment_mode='cod',
                    client_request_id__isnull=False,
                ),
                name='unique_buyer_cod_request_id',
            ),
            # A multi-shop payment can never create two orders for the same shop.
            models.UniqueConstraint(
                fields=['multi_checkout', 'vendor'],
                condition=models.Q(multi_checkout__isnull=False),
                name='unique_order_per_shop_in_multi_checkout',
            ),
        ]

    def save(self, *args, **kwargs):
        # Stamp each stage's time once, in the same write (see orders/stage_times.py).
        from .stage_times import stamps_due
        due = stamps_due(self)
        if due:
            update_fields = kwargs.get('update_fields')
            if update_fields is not None:
                kwargs['update_fields'] = list(set(update_fields) | set(due))
        super().save(*args, **kwargs)
        if 'closed_at' in due:
            # Cancelled or rejected: a coupon used on it no longer counts.
            from offers.online import release_for_order
            release_for_order(self, f'Order {self.status}')
        if 'delivered_at' in due:
            # Buyer rewards (off unless BUYER_REWARDS_ENABLED); errors never stop a delivery.
            from django.db import transaction
            from offers.rewards import delivered_soon
            transaction.on_commit(lambda: delivered_soon(self.pk))

    def __str__(self):
        return f"{self.order_number} — {self.buyer.full_name} from {self.vendor.shop_name}"


class OrderItem(models.Model):
    id       = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order    = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='items')
    product  = models.ForeignKey(Product, on_delete=models.CASCADE)
    variant  = models.ForeignKey('vendors.ProductVariant', on_delete=models.SET_NULL, null=True, blank=True)
    quantity = models.IntegerField(default=1)
    price    = models.DecimalField(max_digits=8, decimal_places=2)
    gst_rate_at_purchase = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True
    )
    gst_pricing_mode_at_purchase = models.CharField(
        max_length=10,
        choices=[("exclusive", "GST Exclusive"), ("inclusive", "GST Inclusive")],
        null=True,
        blank=True,
    )
    # Buyer's choices as ordered; `price` already includes their extra cost.
    customisation = models.JSONField(default=list, blank=True)

    def __str__(self):
        return f"{self.product.name} x{self.quantity}"


class Notification(models.Model):
    TYPE_CHOICES = (
        ('order_placed',     'Order Placed'),
        ('order_accepted',   'Order Accepted'),
        ('order_rejected',   'Order Rejected'),
        ('order_preparing',  'Order Preparing'),
        ('order_dispatched', 'Order Dispatched'),
        ('order_delivered',  'Order Delivered'),
        ('order_cancelled',  'Order Cancelled'),
        ('new_order',        'New Order'),
        ('delivery_offer',   'New Delivery Offer'),
        ('settlement',       'Settlement'),
        ('refund',           'Refund'),
        ('welcome',          'Welcome'),
        ('coupon',           'Coupon reminder'),
        ('demand',           'High demand nearby'),
        ('agreement',        'Agreement update'),
        ('food_ready',       'Food Ready'),
        ('order_update',     'Delivery update'),
        ('feedback',         'Reply to feedback'),
        ('reward',           'Buyer reward'),
    )

    id         = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user       = models.ForeignKey(User, on_delete=models.CASCADE, related_name='notifications')
    type       = models.CharField(max_length=30, choices=TYPE_CHOICES)
    title      = models.CharField(max_length=200)
    message    = models.TextField()
    order      = models.ForeignKey(Order, on_delete=models.CASCADE, null=True, blank=True)
    is_read    = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.user.full_name} - {self.title}"


class Review(models.Model):
    id         = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order      = models.OneToOneField(Order, on_delete=models.CASCADE, related_name='review')
    buyer      = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='reviews')
    vendor     = models.ForeignKey('vendors.Vendor', on_delete=models.CASCADE, related_name='reviews')
    rating     = models.IntegerField(default=5)
    comment    = models.TextField(blank=True, null=True)
    tags       = models.JSONField(default=list, blank=True)
    # Delivery partner rating (12 Dec 2026): stars + quick tags, given with the order review.
    delivery_partner = models.ForeignKey('users.User', null=True, blank=True, on_delete=models.SET_NULL, related_name='partner_reviews')
    dp_rating  = models.PositiveSmallIntegerField(null=True, blank=True)
    dp_tags    = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        from django.db.models import Avg
        avg   = Review.objects.filter(vendor=self.vendor).aggregate(Avg('rating'))['rating__avg']
        count = Review.objects.filter(vendor=self.vendor).count()
        self.vendor.rating        = round(avg, 1)
        self.vendor.total_reviews = count
        self.vendor.save()

    def __str__(self):
        return f"{self.buyer.full_name} → {self.vendor.shop_name} ({self.rating}★)"


# ─── CART MODEL ───────────────────────────────────────────────────────────────
class Cart(models.Model):
    id         = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    buyer      = models.ForeignKey(User, on_delete=models.CASCADE, related_name='cart_items')
    product    = models.ForeignKey(Product, on_delete=models.CASCADE)
    vendor     = models.ForeignKey(Vendor, on_delete=models.CASCADE, related_name='cart_items')
    variant    = models.ForeignKey('vendors.ProductVariant', on_delete=models.SET_NULL, null=True, blank=True)
    price      = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    quantity   = models.PositiveIntegerField(default=1)
    # Buyer's choices (readable copy) and a key that keeps differently
    # customised lines of the same item apart. Empty for plain items.
    customisation = models.JSONField(default=list, blank=True)
    custom_key    = models.CharField(max_length=32, blank=True, default='')
    added_at   = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('buyer', 'product', 'variant', 'custom_key')
        ordering        = ['-added_at']

    def __str__(self):
        return f"{self.buyer.full_name} - {self.product.name} x{self.quantity}"

    @property
    def subtotal(self):
        p = self.price if self.price else self.product.price
        return p * self.quantity


# ─── COUPON MODEL ─────────────────────────────────────────────────────────────
class Coupon(models.Model):
    DISCOUNT_TYPES = (
        ('percent', 'Percentage'),
        ('flat',    'Flat Amount'),
    )

    code           = models.CharField(max_length=20, unique=True)
    discount_type  = models.CharField(max_length=10, choices=DISCOUNT_TYPES, default='percent')
    discount_value = models.DecimalField(max_digits=6, decimal_places=2)
    min_order      = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    max_uses       = models.PositiveIntegerField(default=100)
    used_count     = models.PositiveIntegerField(default=0)
    valid_from     = models.DateTimeField()
    valid_until    = models.DateTimeField()
    is_active      = models.BooleanField(default=True)
    created_at     = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.code} ({self.discount_type} - {self.discount_value})"
# ─── RETURN REQUEST MODEL ─────────────────────────────────────────────────────
class ReturnRequest(models.Model):
    id         = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order      = models.OneToOneField(Order, on_delete=models.CASCADE, related_name='return_request')
    buyer      = models.ForeignKey('users.User', on_delete=models.CASCADE)
    reason     = models.CharField(max_length=255)
    comment    = models.TextField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"Return for {self.order.order_number}"


class Refund(models.Model):
    STATUS_CHOICES = (
        ('requested', 'Requested'),
        ('approved',  'Approved'),
        ('rejected',  'Rejected'),
        ('processed', 'Processed'),
    )
    id           = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order        = models.OneToOneField(Order, on_delete=models.CASCADE, related_name='refund')
    requested_by = models.ForeignKey('users.User', on_delete=models.CASCADE, related_name='refunds')
    reason       = models.TextField()
    photo        = models.ImageField(upload_to='refund_photos/', blank=True, null=True)
    comment      = models.TextField(blank=True, null=True)
    status       = models.CharField(max_length=20, choices=STATUS_CHOICES, default='requested')
    admin_note   = models.TextField(blank=True, null=True)
    approved_by  = models.ForeignKey('users.User', on_delete=models.SET_NULL, null=True, blank=True, related_name='approved_refunds')
    requested_at = models.DateTimeField(auto_now_add=True)
    updated_at   = models.DateTimeField(auto_now=True)

    # Razorpay refund tracking.
    razorpay_payment_id = models.CharField(
        max_length=100, blank=True, null=True
    )
    razorpay_refund_id = models.CharField(
        max_length=100, blank=True, null=True, unique=True
    )
    amount_paise = models.PositiveBigIntegerField(null=True, blank=True)
    processing_state = models.CharField(
        max_length=20,
        choices=[
            ('not_started', 'Not Started'),
            ('reserved', 'Reserved'),
            ('initiated', 'Initiated'),
            ('completed', 'Completed'),
            ('failed', 'Failed'),
            ('requires_review', 'Requires Review'),
        ],
        default='not_started',
    )
    initiated_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    failure_reason = models.TextField(blank=True, default='')

    def __str__(self):
        return f"Refund for {self.order.order_number} - {self.status}"


class DeliveryOffer(models.Model):
    STATUS_CHOICES = (
        ('pending', 'Pending'),
        ('accepted', 'Accepted'),
        ('rejected', 'Rejected'),
        ('expired', 'Expired'),
        ('cancelled', 'Cancelled'),
    )

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )

    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name='delivery_offers',
    )

    delivery_partner = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='delivery_offers',
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='pending',
    )

    # Why a partner who is already on a delivery was asked (orders/batching.py).
    kind = models.CharField(max_length=10, default='normal', choices=(
        ('normal', 'Free partner'), ('same_route', 'On the same route'), ('any_route', 'Nobody else took it')))
    extra_km = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    extra_minutes = models.PositiveSmallIntegerField(null=True, blank=True)

    offered_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    responded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['offered_at']
        constraints = [
            models.UniqueConstraint(
                fields=['order'],
                condition=models.Q(status='pending'),
                name='unique_pending_offer_per_order',
            ),
        ]

    def __str__(self):
        return (
            f"Offer {self.id} - Order {self.order.order_number} "
            f"- DP {self.delivery_partner_id} - {self.status}"
        )


class OrderCancelOtp(models.Model):
    """OTP a buyer enters to cancel an order the restaurant already accepted (orders/buyer_cancel.py)."""
    order = models.OneToOneField(Order, on_delete=models.CASCADE, related_name='cancel_otp')
    code = models.CharField(max_length=6, blank=True)
    expires_at = models.DateTimeField()
    attempts = models.PositiveSmallIntegerField(default=0)
    sends = models.PositiveSmallIntegerField(default=0)
    sent_at = models.DateTimeField(null=True, blank=True)


class PushNotificationJob(models.Model):
    """Persistent queue for asynchronous Expo push notifications."""

    STATUS_CHOICES = (
        ('pending', 'Pending'),
        ('processing', 'Processing'),
        ('sent', 'Sent to Expo'),
        ('delivered', 'Delivered'),
        ('failed', 'Failed'),
    )

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name='push_notification_jobs',
    )
    notification = models.ForeignKey(
        'Notification',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='push_jobs',
    )
    delivery_offer = models.ForeignKey(
        'DeliveryOffer',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='push_jobs',
    )
    push_token = models.TextField()
    title = models.CharField(max_length=200)
    message = models.TextField()
    payload = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default='pending',
        db_index=True,
    )
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(
        default=timezone.now,
        db_index=True,
    )
    expo_ticket_id = models.CharField(
        max_length=200,
        blank=True,
        default='',
    )
    last_error = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['delivery_offer'],
                condition=models.Q(delivery_offer__isnull=False),
                name='unique_push_job_per_delivery_offer',
            ),
            models.UniqueConstraint(
                fields=['notification'],
                condition=models.Q(
                    notification__isnull=False,
                    payload__type='welcome',
                ),
                name='unique_welcome_push_per_notification',
            ),
        ]

    def __str__(self):
        return f"Push {self.id} - {self.status}"


class RazorpayCheckout(models.Model):
    """Server-controlled checkout snapshot for Razorpay payments."""

    STATUS_CHOICES = (
        ("created", "Created"),
        ("confirmed", "Confirmed"),
    )

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    buyer = models.ForeignKey(
        User,
        on_delete=models.PROTECT,
        related_name="razorpay_checkouts",
    )
    vendor = models.ForeignKey(
        Vendor,
        on_delete=models.PROTECT,
        related_name="razorpay_checkouts",
    )
    razorpay_order_id = models.CharField(
        max_length=100,
        unique=True,
        null=True,
        blank=True,
    )
    amount_paise = models.PositiveBigIntegerField()
    snapshot = models.JSONField()
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="created",
    )
    order = models.OneToOneField(
        "orders.Order",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="razorpay_checkout",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Razorpay checkout {self.razorpay_order_id or self.id}"


class MultiShopCheckout(models.Model):
    """The parent of a multi-shop payment: one buyer, one address, one online payment,
    and one separate order per shop (Order.multi_checkout).

    The platform fee is charged once, so it is kept here and not on the shops' orders.
    """

    STATUS_CHOICES = (
        ("created", "Created"),
        ("confirmed", "Confirmed"),
    )

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    buyer = models.ForeignKey(User, on_delete=models.PROTECT, related_name="multi_shop_checkouts")
    # Sent by the app, so a repeated tap finds the same checkout.
    client_request_id = models.UUIDField()
    delivery_address = models.TextField()
    delivery_latitude = models.FloatField()
    delivery_longitude = models.FloatField()
    receiver_phone = models.CharField(max_length=10, blank=True, default="")
    amount_paise = models.PositiveBigIntegerField()      # everything the buyer pays
    platform_fee = models.DecimalField(max_digits=6, decimal_places=2)
    platform_gst = models.DecimalField(max_digits=6, decimal_places=2)
    snapshot = models.JSONField()                        # each shop's items and full price breakdown
    razorpay_order_id = models.CharField(max_length=100, unique=True, null=True, blank=True)
    razorpay_payment_id = models.CharField(max_length=100, unique=True, null=True, blank=True)
    # Set once, with the refund of the last shop, when every shop was cancelled.
    platform_fee_returned = models.BooleanField(default=False)
    # The payment only. How each order is going is read from the orders themselves.
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="created")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["buyer", "client_request_id"],
                                    name="unique_buyer_multi_shop_request"),
        ]

    def __str__(self):
        return f"Multi-shop checkout {self.razorpay_order_id or self.id}"


class DeliveryProblem(models.Model):
    """A problem a delivery partner reported during a delivery (orders/partner_help.py)."""
    KINDS = (('shop_late', 'Food is not ready'), ('customer_no_answer', 'Customer does not answer'),
             ('breakdown', 'Vehicle broke down'), ('other', 'Other problem'))
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='delivery_problems')
    partner = models.ForeignKey(User, on_delete=models.CASCADE, related_name='delivery_problems')
    kind = models.CharField(max_length=20, choices=KINDS)
    stage = models.CharField(max_length=20, blank=True, default='')   # dp_status at that moment
    note = models.CharField(max_length=200, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']
        indexes = [models.Index(fields=['order', 'kind'])]


class OrderTransfer(models.Model):
    """A rider who cannot finish (vehicle problem, accident…) hands the order to another rider (founder, 24 Dec 2026).

    The first rider gets a 6-digit code; the rider who takes over types it in their app, standing next to them,
    so the food goes hand to hand. Kept forever: who handed what to whom and why."""
    REASONS = (('vehicle', 'Vehicle problem'), ('accident', 'Accident'), ('health', 'Not well'), ('other', 'Other'))
    STATUSES = (('open', 'Waiting for the other rider'), ('done', 'Handed over'), ('cancelled', 'Cancelled'))
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name='transfers')
    from_partner = models.ForeignKey(User, on_delete=models.PROTECT, related_name='transfers_out')
    to_partner = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT, related_name='transfers_in')
    reason = models.CharField(max_length=10, choices=REASONS)
    note = models.CharField(max_length=200, blank=True, default='')
    stage = models.CharField(max_length=20, blank=True, default='')   # dp_status when it was asked
    code = models.CharField(max_length=6)
    status = models.CharField(max_length=10, choices=STATUSES, default='open', db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    done_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']


class OrderShare(models.Model):
    """A tracking link the buyer sends to family on WhatsApp (25 Dec 2026). Anyone with the link sees the
    order's progress, the rider and the delivery code, but never prices, phone numbers or the payment."""
    order      = models.OneToOneField(Order, on_delete=models.CASCADE, related_name='share')
    token      = models.CharField(max_length=32, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
