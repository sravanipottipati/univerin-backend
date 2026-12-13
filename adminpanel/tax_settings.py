"""GST settings on the admin website (founder, 11 Dec 2026).

Each change is saved as a new approved pricing version starting now, so orders
already placed keep the GST they were charged. Only the Super Admin can change.
"""
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone
from rest_framework.response import Response

from billing.config import active_config, rules_from_config
from billing.models import DeliveryBand, PricingConfig

from .auth import AdminPermission, audit
from .views import AdminView

RATE_FIELDS = {
    'restaurant_gst_rate': 'GST on food',
    'delivery_gst_rate': 'GST on delivery',
    'platform_gst_rate': 'GST on platform fee',
    'commission_gst_rate': 'GST on commission',
}
METHODS = dict(PricingConfig.DELIVERY_VALUE_CHOICES)


def current():
    config = active_config()
    rules = rules_from_config(config)
    first_fee = rules.delivery_bands[0][1]
    contribution_example = (Decimal('90') * rules.contribution_rate / 100).quantize(Decimal('0.01'))
    base = first_fee if rules.delivery_value_method == 'fee_only' else first_fee + contribution_example
    return config, rules, {
        'version': rules.version if config else 'built-in defaults',
        'since': config.effective_from.isoformat() if config else None,
        'rates': {k: str(getattr(rules, k).normalize()) for k in RATE_FIELDS},
        # Bills say "Provisional" until a CA confirmation reference is saved (founder, 13 Dec 2026).
        'ca_reference': (config.legal_reference if config else '') or '',
        'ca_confirmed': bool(config and (config.legal_reference or '').strip()),
        'labels': RATE_FIELDS,
        'delivery_value_method': rules.delivery_value_method,
        'methods': METHODS,
        'example': {'delivery_fee': str(first_fee), 'food': '90.00', 'contribution': str(contribution_example),
                    'delivery_gst': str((base * rules.delivery_gst_rate / 100).quantize(Decimal('0.01')))},
    }


class TaxSettingsView(AdminView):
    permission_classes = [AdminPermission.require('dashboard.view')]

    def get(self, request):
        _, _, data = current()
        return Response({**data, 'editable': request.user.is_super_admin})

    def put(self, request):
        if not request.user.is_super_admin:
            return Response({'error': 'Only the Super Admin can change GST settings.'}, status=403)
        reason = (request.data.get('reason') or '').strip()
        if len(reason) < 5:
            return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)
        config, rules, before = current()
        new = {}
        for k in RATE_FIELDS:
            raw = (request.data.get('rates') or {}).get(k, before['rates'][k])
            try:
                val = Decimal(str(raw))
            except (InvalidOperation, TypeError):
                return Response({'error': f'{RATE_FIELDS[k]}: enter a number.'}, status=400)
            if val < 0 or val > 28:
                return Response({'error': f'{RATE_FIELDS[k]} must be between 0% and 28%.'}, status=400)
            new[k] = val
        method = request.data.get('delivery_value_method', before['delivery_value_method'])
        if method not in METHODS:
            return Response({'error': 'Choose how GST on delivery is worked out.'}, status=400)
        changed = {k: str(v.normalize()) for k, v in new.items() if str(v.normalize()) != before['rates'][k]}
        if method != before['delivery_value_method']:
            changed['delivery_value_method'] = method
        ca_ref = (request.data.get('ca_reference', before['ca_reference']) or '').strip()[:500]
        if ca_ref != before['ca_reference']:
            changed['ca_reference'] = ca_ref or '(removed: bills are provisional again)'
        if not changed:
            return Response({'error': 'Nothing changed.'}, status=400)
        now = timezone.now()
        with transaction.atomic():
            cfg = PricingConfig.objects.create(
                version=f"gst-{timezone.localtime(now):%Y%m%d-%H%M%S}", effective_from=now,
                is_approved=True, approved_at=now,
                notes=f'GST settings changed by {request.user.full_name or request.user.email} on the admin website: {reason}',
                platform_fee=rules.platform_fee, commission_rate=rules.commission_rate,
                contribution_rate=rules.contribution_rate, mov=rules.mov, tds_rate=rules.tds_rate,
                delivery_value_method=method, legal_reference=ca_ref,
                # Model A settings carry over unchanged.
                margin_rate=rules.margin_rate, allocation_rate=rules.allocation_rate,
                modela_food_gst_on=rules.modela_food_gst_on, modela_margin_gst_rate=rules.modela_margin_gst_rate,
                modela_delivery_value_method=rules.modela_delivery_value_method, **new)
            for limit, fee in rules.delivery_bands:
                DeliveryBand.objects.create(config=cfg, up_to_km=limit, fee=fee)
            audit(request, 'gst_settings_changed', entity='pricing', entity_id=cfg.id, reason=reason,
                  before={'version': before['version'], **before['rates'], 'delivery_value_method': before['delivery_value_method']},
                  after={'version': cfg.version, **changed})
        _, _, data = current()
        return Response({**data, 'editable': True})
