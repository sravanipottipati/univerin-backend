from django.db import models
from users.models import User
from cloudinary.models import CloudinaryField
import uuid


class Vendor(models.Model):
    CATEGORY_CHOICES = (
        ('restaurant',  'Restaurant'),
        ('bakery',      'Bakery'),
        ('cafe',        'Cafe'),
        ('juice_shop',  'Juice Shop'),
        # Legacy types, kept so older records stay valid; not offered at signup.
        ('supermarket', 'Supermarket'),
        ('veg_fruits',  'Veg & Fruits'),
    )
    WEEKLY_OFF_CHOICES = (
        ('None', 'None'), ('Monday', 'Monday'), ('Tuesday', 'Tuesday'),
        ('Wednesday', 'Wednesday'), ('Thursday', 'Thursday'),
        ('Friday', 'Friday'), ('Saturday', 'Saturday'), ('Sunday', 'Sunday'),
    )
    DELIVERY_CHOICES = (
        ('delivery', 'Delivery'),
        ('pickup',   'Pickup'),
        ('both',     'Both'),
    )
    STATUS_CHOICES = (
        ('pending',  'Pending'),
        ('approved', 'Approved'),
        ('rejected', 'Rejected'),
    )
    id                      = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # ── Bank Details ──────────────────────────────────────────
    bank_account_name   = models.CharField(max_length=200, blank=True, null=True)
    bank_account_number = models.CharField(max_length=20,  blank=True, null=True)
    bank_ifsc_code      = models.CharField(max_length=11,  blank=True, null=True)
    bank_name           = models.CharField(max_length=100, blank=True, null=True)
    bank_changed_at     = models.DateTimeField(null=True, blank=True)   # Phase 9: payout-change warning
    # Billing model (13 Dec 2026): 'A' = UNIVERIN margin on top, 'B' = 10% commission.
    # Changed only through an approved agreement; orders keep the model they were placed with.
    pricing_model       = models.CharField(max_length=1, default='B', choices=(('A', 'Model A: UNIVERIN margin'), ('B', 'Model B: commission')))
    pricing_model_next  = models.CharField(max_length=1, blank=True, default='')   # approved change, waiting for its start
    pricing_model_from  = models.DateTimeField(null=True, blank=True)
    user                    = models.OneToOneField(User, on_delete=models.CASCADE, related_name='vendor')
    shop_name               = models.CharField(max_length=200)
    category                = models.CharField(max_length=20, choices=CATEGORY_CHOICES)
    description             = models.TextField(blank=True, null=True)
    phone_number            = models.CharField(max_length=10)
    address                 = models.TextField()
    town                    = models.CharField(max_length=100)
    state                   = models.CharField(max_length=100, default='Andhra Pradesh')
    gstin                   = models.CharField(max_length=15, blank=True, null=True)
    pan                     = models.CharField(max_length=10, blank=True, null=True)
    fssai_number            = models.CharField(max_length=14, blank=True, null=True)
    opening_time            = models.CharField(max_length=10, blank=True, default='')
    closing_time            = models.CharField(max_length=10, blank=True, default='')
    weekly_off              = models.CharField(max_length=10, choices=WEEKLY_OFF_CHOICES, default='None')
    # Founder, 12 Dec 2026: breaks inside shop hours, e.g. [{"start": "2:00 PM", "end": "4:00 PM"}],
    # and more than one category (e.g. a cafe that is also a bakery).
    breaks                  = models.JSONField(default=list, blank=True)
    extra_categories        = models.JSONField(default=list, blank=True)
    fssai_certificate       = models.ImageField(upload_to="fssai_certificates/", blank=True, null=True)
    banner_image            = CloudinaryField('image', folder='univerin/shop_banners', blank=True, null=True)
    latitude                = models.FloatField(null=True, blank=True)
    longitude               = models.FloatField(null=True, blank=True)
    delivery_type           = models.CharField(max_length=10, choices=DELIVERY_CHOICES, default='both')
    estimated_delivery_time = models.IntegerField(default=30)
    # ── NEW: Vendor delivery radius in km ─────────────────────────────────────
    delivery_radius         = models.FloatField(default=5.0)
    # ─────────────────────────────────────────────────────────────────────────
    platform_fee            = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    min_order               = models.DecimalField(max_digits=8, decimal_places=2, default=100)
    wallet_balance          = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    rating                  = models.FloatField(default=0.0)
    total_reviews           = models.IntegerField(default=0)
    is_open                 = models.BooleanField(default=True)
    # Founder, 31 Dec 2026: the restaurant chooses whether the delivery partner must give the pickup code.
    # Off for everyone at first (busy kitchens, no receipt printer).
    pickup_code_required    = models.BooleanField(default=False)
    is_visible              = models.BooleanField(default=True)
    status                  = models.CharField(max_length=10, choices=STATUS_CHOICES, default='approved')
    created_at              = models.DateTimeField(auto_now_add=True)
    updated_at              = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.shop_name} ({self.town})"


class Product(models.Model):
    CATEGORY_CHOICES = (
        ('food_meals',      'Food & Meals'),
        ('grocery_staples', 'Grocery & Staples'),
        ('bakery_sweets',   'Bakery & Sweets'),
        ('fresh_produce',   'Fresh Produce'),
        ('vegetables',    'Vegetables'),
        ('fruits',        'Fruits'),
        ('dairy',         'Dairy'),
        ('bakery',        'Bakery'),
        ('snacks',        'Snacks'),
        ('beverages',     'Beverages'),
        ('food',          'Food'),
        ('grocery',       'Grocery'),
        ('restaurant',    'Restaurant'),
        ('supermarket',   'Supermarket'),
        ('fast_food',     'Fast Food'),
        ('chinese',       'Chinese'),
        ('ice_cream',     'Ice Cream'),
        ('fresh_leafies', 'Fresh Leafies'),
        ('fresh_veggies', 'Fresh Veggies'),
        ('staples',       'Staples'),
        ('dal_pulses',    'Dal & Pulses'),
        ('oils',          'Oils'),
        ('spices',        'Spices'),
        ('masala_powders','Masala Powders'),
        ('sugar_salt',    'Sugar & Salt'),
        ('dry_fruits',    'Dry Fruits'),
        ('milk',          'Milk'),
        ('curd',          'Curd'),
        ('butter',        'Butter'),
        ('paneer',        'Paneer'),
        ('ghee',          'Ghee'),
        ('eggs',          'Eggs'),
        ('breakfast',     'Breakfast'),
        ('lunch',         'Lunch'),
        ('dinner',        'Dinner'),
        ('main_course',   'Main Course'),
        ('biryani',       'Biryani'),
        ('other',         'Other'),
    )
    id           = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    vendor       = models.ForeignKey(Vendor, on_delete=models.CASCADE, related_name='products')
    name         = models.CharField(max_length=200)
    description  = models.TextField(blank=True, null=True)
    price        = models.DecimalField(max_digits=8, decimal_places=2)
    mrp          = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True, help_text='Original price before discount')
    gst_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=0, help_text='GST % e.g. 5, 12, 18')
    gst_pricing_mode = models.CharField(
        max_length=10,
        choices=[('exclusive', 'GST Exclusive'), ('inclusive', 'GST Inclusive')],
        default='exclusive',
    )
    # Food shops (Dec 2026) store the seller's main category name, e.g.
    # "Biryani & Rice", or their own name via "Other"; older products keep
    # the keys in CATEGORY_CHOICES. The app shows either as the menu section.
    category     = models.CharField(max_length=100, default='other')
    is_available = models.BooleanField(default=True)
    is_veg       = models.BooleanField(default=True)  # True=Veg, False=Non-veg
    FOOD_TYPE_CHOICES = (
        ('veg', 'Veg'), ('non_veg', 'Non-Veg'), ('egg', 'Egg'), ('vegan', 'Vegan'),
    )
    food_type    = models.CharField(max_length=10, choices=FOOD_TYPE_CHOICES, blank=True, default='')
    cuisine      = models.CharField(max_length=50, blank=True, default='')
    # Buyer customisation groups set by the seller; see vendors/customisation.py
    customisations = models.JSONField(default=list, blank=True)
    # Combo (founder, 15 Dec 2026): items sold together under one name and one price, e.g.
    # [{"name": "Crispy Fried Chicken", "qty": 18}, {"name": "Drinks", "qty": 4}]. Empty = not a combo.
    combo_items    = models.JSONField(default=list, blank=True)
    # Minutes to prepare, set on the product form (founder, 15 Dec 2026). 0 = readily available, empty = not set.
    prep_minutes   = models.PositiveSmallIntegerField(null=True, blank=True)
    image        = CloudinaryField('image', folder='shop2me/products', blank=True, null=True)
    created_at   = models.DateTimeField(auto_now_add=True)
    updated_at   = models.DateTimeField(auto_now=True)
    hsn_code       = models.CharField(max_length=20, blank=True, null=True)
    subcategory    = models.CharField(max_length=100, blank=True, null=True)
    is_returnable  = models.BooleanField(default=True)
    is_cod         = models.BooleanField(default=True)
    is_draft       = models.BooleanField(default=False)
    delivery_time  = models.PositiveIntegerField(default=30)
    # FSSAI compliance fields
    barcode            = models.CharField(max_length=50, blank=True, null=True)
    brand              = models.CharField(max_length=100, blank=True, null=True)
    manufacturer       = models.CharField(max_length=200, blank=True, null=True)
    net_weight         = models.CharField(max_length=50, blank=True, null=True)
    ingredients        = models.TextField(blank=True, null=True)
    nutritional_info   = models.TextField(blank=True, null=True)
    allergen_info      = models.CharField(max_length=200, blank=True, null=True)
    expiry_date        = models.DateField(blank=True, null=True)

    def __str__(self):
        return f"{self.name} - {self.vendor.shop_name}"

    def get_image_url(self):
        if self.image:
            return self.image.url
        return None


# ─── PRODUCT VARIANTS ─────────────────────────────────────────────────────────
class ProductVariant(models.Model):
    id             = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    product        = models.ForeignKey(
                         Product, on_delete=models.CASCADE,
                         related_name='variants')
    name           = models.CharField(max_length=100)
    price          = models.DecimalField(max_digits=8, decimal_places=2)
    mrp            = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    stock_quantity = models.PositiveIntegerField(default=100)
    is_available   = models.BooleanField(default=True)
    created_at     = models.DateTimeField(auto_now_add=True)


    class Meta:
        ordering = ['price']

    def __str__(self):
        return f"{self.product.name} — {self.name} (₹{self.price})"


# ─── WISHLIST ─────────────────────────────────────────────────────────────────
class Wishlist(models.Model):
    id         = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user       = models.ForeignKey(User, on_delete=models.CASCADE, related_name='wishlist')
    product    = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='wishlisted_by')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('user', 'product')

    def __str__(self):
        return f"{self.user.full_name} - {self.product.name}"

# ─── FOOD CATEGORY MASTER (admin-editable, Dec 2026) ─────────────────────────
# Main categories and subcategories offered to sellers on Add Food Item, by
# business type. Seeded from sir's Food & Beverage Category Master; the admin
# can add, rename, hide or reorder them in the app with no code change.
class FoodCategory(models.Model):
    BUSINESS_TYPES = (
        ('restaurant', 'Restaurant'), ('bakery', 'Bakery'),
        ('cafe', 'Cafe'), ('juice_shop', 'Juice Shop'),
    )
    business_type = models.CharField(max_length=20, choices=BUSINESS_TYPES)
    name          = models.CharField(max_length=60)
    sort_order    = models.PositiveIntegerField(default=0)
    is_active     = models.BooleanField(default=True)
    created_at    = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['business_type', 'sort_order', 'id']
        unique_together = ('business_type', 'name')
        verbose_name_plural = 'Food categories'

    def __str__(self):
        return f"{self.get_business_type_display()} › {self.name}"


class FoodSubcategory(models.Model):
    category   = models.ForeignKey(FoodCategory, on_delete=models.CASCADE, related_name='subcategories')
    name       = models.CharField(max_length=60)
    sort_order = models.PositiveIntegerField(default=0)
    is_active  = models.BooleanField(default=True)

    class Meta:
        ordering = ['sort_order', 'id']
        unique_together = ('category', 'name')
        verbose_name_plural = 'Food subcategories'

    def __str__(self):
        return f"{self.category} › {self.name}"
