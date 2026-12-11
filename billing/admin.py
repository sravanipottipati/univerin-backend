from django.contrib import admin

from .models import DeliveryBand, OrderPricingBreakdown, PricingConfig


class DeliveryBandInline(admin.TabularInline):
    model = DeliveryBand
    extra = 0


@admin.register(PricingConfig)
class PricingConfigAdmin(admin.ModelAdmin):
    list_display = ('version', 'effective_from', 'is_approved', 'approved_by')
    inlines = [DeliveryBandInline]

    def get_readonly_fields(self, request, obj=None):
        # An approved version is frozen; changes need a new version.
        if obj and obj.is_approved:
            return [f.name for f in obj._meta.fields]
        return ('approved_by', 'approved_at')


@admin.register(OrderPricingBreakdown)
class OrderPricingBreakdownAdmin(admin.ModelAdmin):
    list_display = ('order', 'customer_total', 'restaurant_settlement', 'partner_compensation',
                    'rules_version', 'created_at')

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
