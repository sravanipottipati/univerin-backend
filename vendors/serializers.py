import cloudinary
from rest_framework import serializers
from .models import Vendor, Product, ProductVariant
from .image_url import https_image_url
import math

def calculate_distance(lat1, lon1, lat2, lon2):
    """Calculate distance in km between two GPS coordinates using Haversine formula"""
    R    = 6371
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a    = (math.sin(dlat/2) ** 2 +
            math.cos(math.radians(lat1)) *
            math.cos(math.radians(lat2)) *
            math.sin(dlon/2) ** 2)
    c    = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return round(R * c, 1)

def validate_offer_price(attrs, instance=None):
    """`mrp` is the regular price and `price` is what the buyer pays (the
    offer price when there is one). An offer can't be above the regular price."""
    price = attrs.get('price', getattr(instance, 'price', None))
    mrp   = attrs.get('mrp',   getattr(instance, 'mrp', None))
    if price is not None and mrp is not None and price > mrp:
        raise serializers.ValidationError(
            {'price': 'Offer price must be lower than the regular price.'})


# ─── PRODUCT VARIANT SERIALIZER ───────────────────────────────────────────────
class ProductVariantSerializer(serializers.ModelSerializer):
    class Meta:
        model  = ProductVariant
        fields = ['id', 'name', 'price', 'mrp', 'stock_quantity', 'is_available']

# ─── PRODUCT SERIALIZER ───────────────────────────────────────────────────────
class ProductSerializer(serializers.ModelSerializer):
    variants  = ProductVariantSerializer(many=True, read_only=True)
    image_url = serializers.SerializerMethodField()

    class Meta:
        model  = Product
        fields = ['id', 'name', 'description', 'price', 'mrp', 'gst_percentage', 'gst_pricing_mode', 'category',
                  'is_available', 'is_veg', 'food_type', 'cuisine', 'customisations', 'combo_items', 'prep_minutes', 'image', 'image_url', 'variants', 'created_at',
                  'hsn_code', 'subcategory', 'is_returnable', 'is_cod', 'is_draft', 'delivery_time',
                  'barcode', 'brand', 'manufacturer', 'net_weight', 'ingredients', 'nutritional_info', 'allergen_info', 'expiry_date']

    def get_image_url(self, obj):
        if obj.image:
            return obj.image.url
        return None

# ─── VENDOR SERIALIZER ────────────────────────────────────────────────────────
class VendorSerializer(serializers.ModelSerializer):
    products = ProductSerializer(many=True, read_only=True)
    distance = serializers.SerializerMethodField()

    class Meta:
        model  = Vendor
        fields = ['id', 'shop_name', 'category', 'description',
                  'phone_number', 'address', 'town',
                  'latitude', 'longitude',
                  'delivery_type', 'estimated_delivery_time',
                  'delivery_radius',                          # ← NEW
                  'rating', 'total_reviews', 'platform_fee',
                  'is_open', 'status', 'products',
                  'distance', 'created_at',
                  'min_order_value', 'min_order', 'gstin', 'fssai_number', 'banner_image',
                  'opening_time', 'closing_time', 'weekly_off',
                  'breaks', 'categories', 'closed_reason', 'opens_at']
        # Public shop data. Bank details and PAN are private: they are
        # only in VendorOwnerSerializer, for the seller's own shop.

    # Buyers see whether the shop takes orders NOW: the Open switch plus
    # timings, breaks and the weekly holiday (vendors/hours.py, 12 Dec 2026).
    is_open = serializers.SerializerMethodField()
    closed_reason = serializers.SerializerMethodField()
    opens_at = serializers.SerializerMethodField()
    categories = serializers.SerializerMethodField()

    def _status(self, obj):
        cache = self.context.setdefault('_open_status', {})
        if obj.pk not in cache:
            from .hours import status as shop_status
            cache[obj.pk] = shop_status(obj)
        return cache[obj.pk]

    def get_is_open(self, obj):
        return self._status(obj)['open']

    def get_closed_reason(self, obj):
        st = self._status(obj)
        return None if st['open'] else st['reason']

    def get_opens_at(self, obj):
        return self._status(obj)['opens_at']

    def get_categories(self, obj):
        return [obj.category] + [c for c in (obj.extra_categories or []) if c != obj.category]

    min_order_value = serializers.SerializerMethodField()
    # The shop photo as a full https address (like product photos), not
    # Cloudinary's internal name, which the app cannot load. Uploads are
    # handled in MyShopView.patch, so this field is read-only here.
    banner_image = serializers.SerializerMethodField()

    def get_banner_image(self, obj):
        return https_image_url(obj.banner_image)

    def get_min_order_value(self, obj):
        from billing.commercial import FreeDelivery
        return FreeDelivery.of(self.context.get('request')).above(obj, float(obj.min_order) if obj.min_order else 100)

    def get_distance(self, obj):
        request = self.context.get('request')
        if not request:
            return None
        try:
            lat_str = request.query_params.get('lat')
            lng_str = request.query_params.get('lng')
            if not lat_str or not lng_str:
                return None
            buyer_lat = float(lat_str)
            buyer_lng = float(lng_str)
            if not obj.latitude or not obj.longitude:
                return None
            dist = calculate_distance(buyer_lat, buyer_lng, obj.latitude, obj.longitude)
            return dist
        except (ValueError, TypeError) as e:
            print(f"Distance error: {e}")
            return None

class VendorOwnerSerializer(VendorSerializer):
    """The seller's own shop: everything public plus private details."""

    class Meta(VendorSerializer.Meta):
        fields = VendorSerializer.Meta.fields + [
            'pan', 'bank_account_name', 'bank_account_number',
            'bank_ifsc_code', 'bank_name', 'fssai_certificate',
            'open_now', 'extra_categories', 'state', 'owner_name',
            'pickup_code_required',          # the restaurant chooses (31 Dec 2026)
        ]

    owner_name = serializers.CharField(source='user.full_name', read_only=True)

    # The seller's own Open switch stays as they set it; open_now adds the timings.
    is_open = serializers.BooleanField(read_only=True)
    open_now = serializers.SerializerMethodField()

    def get_open_now(self, obj):
        return self._status(obj)['open']


# ─── VENDOR REGISTER SERIALIZER ───────────────────────────────────────────────
class VendorRegisterSerializer(serializers.ModelSerializer):
    class Meta:
        model  = Vendor
        fields = ['shop_name', 'category', 'description',
                  'phone_number', 'address', 'town', 'state',
                  'latitude', 'longitude',
                  'delivery_type', 'estimated_delivery_time',
                  'delivery_radius', 'min_order',
                  'gstin', 'pan', 'fssai_number', 'fssai_certificate',
                  'bank_account_name', 'bank_name',
                  'bank_account_number', 'bank_ifsc_code',
                  'opening_time', 'closing_time', 'weekly_off']

    # Free-delivery threshold (MOV) for new sellers.
    DEFAULT_MIN_ORDER = 350

    def create(self, validated_data):
        user     = self.context['request'].user
        fee_map  = {
            'vegetables':  5,
            'fruits':      5,
            'dairy':       5,
            'bakery':      7,
            'grocery':     7,
            'restaurant':  10,
            'cafe':        10,
            'juice_shop':  10,
            'supermarket': 7,
            'other':       7,
        }
        category     = validated_data.get('category', 'other')
        platform_fee = fee_map.get(category, 7)
        validated_data.setdefault('min_order', self.DEFAULT_MIN_ORDER)
        from billing.choice import NEW_SHOP_MODEL
        vendor = Vendor.objects.create(
            user=user,
            platform_fee=platform_fee,
            pricing_model=NEW_SHOP_MODEL,
            **validated_data
        )
        return vendor

# ─── ADD PRODUCT SERIALIZER ───────────────────────────────────────────────────
class AddProductSerializer(serializers.ModelSerializer):
    class Meta:
        model  = Product
        fields = ['name', 'description', 'price', 'mrp', 'gst_percentage', 'gst_pricing_mode', 'category', 'is_available', 'is_veg', 'food_type', 'cuisine', 'customisations', 'combo_items', 'prep_minutes', 'image', 'hsn_code', 'subcategory', 'is_returnable', 'is_cod', 'is_draft', 'delivery_time',
                  'barcode', 'brand', 'manufacturer', 'net_weight', 'ingredients', 'nutritional_info', 'allergen_info', 'expiry_date']

    def validate_prep_minutes(self, value):
        if value is not None and value > 120:
            raise serializers.ValidationError('Preparation time can be at most 120 minutes.')
        return value

    def validate_combo_items(self, value):
        """Combo contents: up to 20 lines of {name, qty}. Blank lines are dropped."""
        if value in (None, ''):
            return []
        if isinstance(value, str):
            import json
            try:
                value = json.loads(value)
            except ValueError:
                raise serializers.ValidationError('Combo items are not valid.')
        if not isinstance(value, list):
            raise serializers.ValidationError('Combo items are not valid.')
        out = []
        for line in value:
            if not isinstance(line, dict):
                raise serializers.ValidationError('Combo items are not valid.')
            name = ' '.join(str(line.get('name') or '').split())[:60]
            if not name:
                continue
            try:
                qty = int(line.get('qty') or 1)
            except (TypeError, ValueError):
                raise serializers.ValidationError(f'Quantity for "{name}" must be a number.')
            if not 1 <= qty <= 99:
                raise serializers.ValidationError(f'Quantity for "{name}" must be 1 to 99.')
            out.append({'name': name, 'qty': qty})
        if len(out) > 20:
            raise serializers.ValidationError('A combo can have at most 20 items.')
        return out

    def validate_customisations(self, value):
        from vendors.customisation import CustomisationError, clean_definition
        try:
            return clean_definition(value)
        except CustomisationError as exc:
            raise serializers.ValidationError(str(exc))

    def validate(self, attrs):
        attrs = super().validate(attrs)
        food_type = attrs.get('food_type')
        if food_type:
            # Keep the older veg/non-veg flag in step for screens that still use it.
            attrs['is_veg'] = food_type in ('veg', 'vegan')
        validate_offer_price(attrs, self.instance)
        return attrs

# ─── ADD VARIANT SERIALIZER ───────────────────────────────────────────────────
class AddVariantSerializer(serializers.ModelSerializer):
    class Meta:
        model  = ProductVariant
        fields = ['name', 'price', 'mrp', 'stock_quantity', 'is_available']

    def validate(self, attrs):
        attrs = super().validate(attrs)
        validate_offer_price(attrs, self.instance)
        return attrs


class NearbyVendorSerializer(VendorSerializer):
    """The home list: the same shop fields, with the menu added from vendors/menu_cache.py."""
    products = None

    class Meta(VendorSerializer.Meta):
        fields = [f for f in VendorSerializer.Meta.fields if f != 'products']
