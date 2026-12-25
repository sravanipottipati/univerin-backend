from rest_framework import serializers
from .models import Order, OrderItem
from vendors.serializers import ProductSerializer
from vendors.image_url import https_image_url

class OrderItemSerializer(serializers.ModelSerializer):
    product_name = serializers.SerializerMethodField()
    product_mrp  = serializers.SerializerMethodField()
    product_gst  = serializers.SerializerMethodField()
    product_image = serializers.SerializerMethodField()

    def get_product_image(self, obj):
        return https_image_url(obj.product.image) if obj.product_id else None

    def get_product_name(self, obj):
        if obj.variant:
            return f"{obj.product.name} ({obj.variant.name})"
        return obj.product.name

    def get_product_mrp(self, obj):
        if obj.variant and obj.variant.mrp:
            return str(obj.variant.mrp)
        return str(obj.product.mrp) if obj.product.mrp else None

    product_combo = serializers.SerializerMethodField()

    def get_product_combo(self, obj):
        """What is inside a combo, so the kitchen and the partner see every item."""
        return getattr(obj.product, 'combo_items', None) or []

    def get_product_gst(self, obj):
        return str(obj.product.gst_percentage) if obj.product.gst_percentage else '0'

    class Meta:
        model = OrderItem
        fields = ['id', 'product', 'product_name', 'product_mrp', 'product_gst', 'product_image', 'quantity', 'price', 'customisation', 'product_combo']

class PlaceOrderSerializer(serializers.Serializer):
    vendor_id = serializers.UUIDField()
    client_request_id = serializers.UUIDField(required=False)
    delivery_address = serializers.CharField()
    delivery_latitude = serializers.FloatField(
        required=False, min_value=-90, max_value=90
    )
    delivery_longitude = serializers.FloatField(
        required=False, min_value=-180, max_value=180
    )
    instructions = serializers.CharField(required=False, allow_blank=True)
    receiver_phone = serializers.CharField(required=False, allow_blank=True, allow_null=True, default='')
    payment_mode = serializers.ChoiceField(choices=['cod', 'online'], default='cod')
    delivery_fee = serializers.DecimalField(max_digits=8, decimal_places=2, required=False, default=0)
    total        = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, default=0)
    items = serializers.ListField(
        child=serializers.DictField()
    )
    def validate(self, attrs):
        has_lat = 'delivery_latitude' in attrs
        has_lng = 'delivery_longitude' in attrs

        if has_lat != has_lng:
            raise serializers.ValidationError({
                'delivery_location': 'Both latitude and longitude are required together.'
            })

        if attrs.get('payment_mode', 'cod') == 'cod' and not attrs.get('client_request_id'):
            raise serializers.ValidationError({
                'client_request_id': 'A request ID is required for COD checkout.'
            })

        return attrs

    def validate_receiver_phone(self, value):
        from .receiver_phone import clean_receiver_phone
        try:
            return clean_receiver_phone(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))

    def validate_items(self, items):
        if not items:
            raise serializers.ValidationError("Order must have at least one item")
        for item in items:
            if 'product_id' not in item:
                raise serializers.ValidationError("Each item needs a product_id")
            if 'quantity' not in item:
                raise serializers.ValidationError("Each item needs a quantity")
        return items

class OrderSerializer(serializers.ModelSerializer):
    items = OrderItemSerializer(many=True, read_only=True)
    buyer_name  = serializers.CharField(source='buyer.full_name', read_only=True)
    buyer_phone = serializers.CharField(source='buyer.phone_number', read_only=True)
    shop_name    = serializers.CharField(source='vendor.shop_name', read_only=True)
    vendor_gstin = serializers.CharField(source='vendor.gstin', read_only=True, allow_null=True)
    has_review = serializers.SerializerMethodField()
    has_return = serializers.SerializerMethodField()

    def get_has_review(self, obj):
        return hasattr(obj, 'review')

    refund = serializers.SerializerMethodField()

    def get_has_return(self, obj):
        # A refund request counts too, so the app hides the Return button after one.
        return hasattr(obj, 'return_request') or hasattr(obj, 'refund')

    cancel_mode = serializers.SerializerMethodField()

    def get_cancel_mode(self, obj):
        from orders.buyer_cancel import cancel_mode
        return cancel_mode(obj)

    suggested_prep_minutes = serializers.SerializerMethodField()

    def get_suggested_prep_minutes(self, obj):
        from orders.eta import suggested_prep
        return suggested_prep(obj)

    eta = serializers.SerializerMethodField()
    schedule = serializers.SerializerMethodField()

    def get_schedule(self, obj):
        from orders.schedule import order_json
        return order_json(obj)

    def get_eta(self, obj):
        """Food-ready time and estimated delivery (founder, 13 Dec 2026)."""
        from orders.eta import estimate
        try:
            return estimate(obj)
        except Exception:
            return None

    def get_refund(self, obj):
        """Refund status the buyer may see. Admins' internal reasons are never sent."""
        from orders.refund_status import buyer_refund_status
        return buyer_refund_status(obj)

    class Meta:
        model = Order
        fields = ['id', 'order_number', 'buyer_name', 'buyer_phone', 'shop_name', 'vendor_id', 'status', 'total_amount', 'commission_rate', 'commission_amount', 'tcs_amount',
                  'platform_fee', 'delivery_fee', 'gst_on_delivery', 'delivery_address', 'receiver_phone', 'receiver_name', 'instructions',
                  'payment_mode', 'payment_status', 'gst_on_platform', 'subtotal', 'items', 'created_at', 'updated_at', 'has_review', 'has_return', 'refund', 'vendor_gstin', 'dp_status', 'delivery_partner',
                  'prep_minutes', 'suggested_prep_minutes', 'ready_at', 'food_ready_at', 'eta', 'cancel_mode', 'schedule']
