"""Super Admin -> Pricing settings (founder's finance document, 1 Jan 2027).

Markup %, rider share %, rider minimum, rider Rs per km, free-delivery MOV by distance, whole-rupee
rounding and the gateway charge. Every save is a new version with a reason; orders keep the
version they were priced with. Used for pricing when DOC_PRICING=True in Railway.
"""
from dataclasses import replace
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from rest_framework.response import Response

from billing.config import rules_from_config, settings_values
from billing.engine import MODEL_A, MODEL_B, LineItem, calculate
from billing.models import PricingSettings

from .auth import AdminPermission, audit
from .views import AdminView

FIELDS = ('markup_rate', 'rider_rate', 'rider_minimum', 'rider_per_km', 'gateway_rate', 'gateway_gst_rate')
LIMITS = {'markup_rate': (0, 100), 'rider_rate': (0, 50), 'rider_minimum': (0, 500), 'rider_per_km': (0, 100),
          'gateway_rate': (0, 10), 'gateway_gst_rate': (0, 28)}
EXAMPLES = ((150, 3), (250, 4), (400, 7), (600, 7), (700, 9), (900, 9))


def as_json(row):
    return {'version': row.version, **{f: str(getattr(row, f)) for f in FIELDS},
            'mov_bands': [[str(km), str(mov)] for km, mov in row.mov_bands], 'round_rupee': row.round_rupee,
            'reason': row.reason, 'by': row.created_by, 'at': row.created_at.isoformat() if row.created_at else None}


def examples(row):
    """What buyer and rider get for a few orders with these numbers (Model B food value)."""
    from billing.models import PricingSettings as PS
    out = []
    base = rules_from_config(None)
    bands = tuple(sorted((Decimal(str(km)), Decimal(str(m))) for km, m in row.mov_bands))
    rules = replace(base, doc_pricing=True, smart_delivery=False, rider_food_share_only=False,
                    margin_rate=Decimal(row.markup_rate), allocation_rate=Decimal(row.rider_rate),
                    contribution_rate=Decimal(row.rider_rate), partner_minimum=Decimal(row.rider_minimum),
                    per_km_fee=Decimal(row.rider_per_km), mov_bands=bands, mov=bands[0][1],
                    round_rupee=row.round_rupee, delivery_bands=tuple((km, Decimal('0')) for km, _ in bands))
    for food, km in EXAMPLES:
        try:
            a = calculate([LineItem(Decimal(food), 1)], Decimal(km), replace(rules, pricing_model=MODEL_A))
            b = calculate([LineItem(Decimal(food), 1)], Decimal(km), replace(rules, pricing_model=MODEL_B))
        except Exception:
            out.append({'food': food, 'km': km, 'serviceable': False})
            continue
        out.append({'food': food, 'km': km, 'serviceable': True, 'buyer_food_a': str(a.food_value),
                    'fee_a': str(a.customer_delivery_fee), 'fee_b': str(b.customer_delivery_fee),
                    'rider_a': str(a.partner_compensation), 'rider_b': str(b.partner_compensation),
                    'subsidy_a': str(a.delivery_subsidy), 'subsidy_b': str(b.delivery_subsidy)})
    return out


class PricingSettingsView(AdminView):
    permission_classes = [__import__('adminpanel.ledger_admin', fromlist=['CompanyBooks']).CompanyBooks]

    def get(self, request):
        row = settings_values()
        history = [as_json(r) for r in PricingSettings.objects.order_by('-version')[:20]]
        return Response({'current': as_json(row), 'history': history, 'live': getattr(settings, 'DOC_PRICING', False),
                         'examples': examples(row), 'can_edit': request.user.role.key == 'super_admin'})

    def post(self, request):
        if request.user.role.key != 'super_admin':
            return Response({'error': 'Only a Super Admin can change pricing.'}, status=403)
        data = request.data or {}
        reason = (data.get('reason') or '').strip()
        if len(reason) < 5:
            return Response({'error': 'Please write a reason (at least 5 characters).'}, status=400)
        values = {}
        try:
            for f in FIELDS:
                v = Decimal(str(data.get(f)))
                lo, hi = LIMITS[f]
                if not lo <= v <= hi:
                    return Response({'error': f'{f.replace("_", " ")} must be {lo} to {hi}.'}, status=400)
                values[f] = v
            bands = sorted((Decimal(str(km)), Decimal(str(mov))) for km, mov in (data.get('mov_bands') or []))
        except (InvalidOperation, TypeError, ValueError):
            return Response({'error': 'Please check the numbers.'}, status=400)
        if not bands or any(km <= 0 or km > 30 or mov < 0 for km, mov in bands) or len({k for k, _ in bands}) != len(bands):
            return Response({'error': 'Distance bands need different km values (up to 30 km) and a MOV of 0 or more.'}, status=400)
        with transaction.atomic():
            last = PricingSettings.objects.select_for_update().order_by('-version').first()
            before = as_json(settings_values(last))
            row = PricingSettings.objects.create(
                version=(last.version + 1) if last else 1, mov_bands=[[str(k), str(m)] for k, m in bands],
                round_rupee=bool(data.get('round_rupee', True)), reason=reason,
                created_by=getattr(request.user, 'email', '') or '', **values)
            audit(request, 'pricing_settings_change', entity='pricing_settings', entity_id=row.version, reason=reason,
                  before={k: before[k] for k in (*FIELDS, 'mov_bands', 'round_rupee')},
                  after={k: as_json(row)[k] for k in (*FIELDS, 'mov_bands', 'round_rupee')})
        return Response({'ok': True, 'current': as_json(row), 'examples': examples(row)})
