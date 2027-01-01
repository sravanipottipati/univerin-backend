from datetime import timedelta

from django.utils import timezone

from delivery_partner.geo_utils import haversine_km
from delivery_partner.models import DeliveryPartner
from users.play_review_otp import is_restricted_review_account


ACTIVE_DP_STATUSES = [
    "accepted",
    "arrived_at_shop",
    "picked_up",
    "arrived_at_buyer",
]


def find_nearby_delivery_partners(
    vendor,
    radius_km=5,
    max_location_age_minutes=5,
):
    """
    Return eligible (DeliveryPartner, distance_km) tuples,
    sorted nearest first.
    """
    if vendor.latitude is None or vendor.longitude is None:
        return []

    try:
        haversine_km(
            vendor.latitude,
            vendor.longitude,
            vendor.latitude,
            vendor.longitude,
        )
    except (ValueError, TypeError):
        return []

    cutoff = timezone.now() - timedelta(
        minutes=max_location_age_minutes
    )

    candidates = (
        DeliveryPartner.objects
        .select_related("user")
        .filter(
            status="approved",
            is_online=True,
            user__user_type="delivery_partner",
            current_latitude__isnull=False,
            current_longitude__isnull=False,
            location_updated_at__gte=cutoff,
        )
    )

    results = []

    for dp in candidates:
        # Never dispatch real deliveries to the Google Play reviewer.
        if is_restricted_review_account(dp.user.phone_number):
            continue

        # Check active deliveries separately to avoid excluding
        # partners merely because they have completed past orders.
        has_active_delivery = dp.user.deliveries.filter(
            dp_status__in=ACTIVE_DP_STATUSES,
        ).exclude(
            status__in=["cancelled", "rejected", "delivered"]
        ).exists()

        if has_active_delivery:
            continue

        # Security deposit: a rider who must pay (or top up) gets no new offers.
        from deposits.rules import can_take_orders
        if not can_take_orders(dp.user):
            continue

        try:
            distance = haversine_km(
                vendor.latitude,
                vendor.longitude,
                dp.current_latitude,
                dp.current_longitude,
            )
        except (ValueError, TypeError):
            continue

        if distance <= radius_km:
            results.append((dp, distance))

    # Nearest first; among partners within about half a kilometre of each
    # other, the one with fewer deliveries today goes first (addendum B fairness).
    if len(results) > 1:
        from orders.models import Order
        from django.db.models import Count
        today = timezone.localdate()
        done = dict(Order.objects.filter(
            delivery_partner_id__in=[dp.user_id for dp, _ in results],
            dp_status='delivered', updated_at__date=today,
        ).values_list('delivery_partner_id').annotate(n=Count('id')).values_list('delivery_partner_id', 'n'))
        # Founder, 1 Jan 2027: then the partner who has waited longest since their last delivery.
        from django.db.models import Max
        last = dict(Order.objects.filter(delivery_partner_id__in=[dp.user_id for dp, _ in results], dp_status='delivered')
                    .values_list('delivery_partner_id').annotate(t=Max('updated_at')).values_list('delivery_partner_id', 't'))
        waited = lambda dp: -(timezone.now() - (last.get(dp.user_id) or timezone.now() - timedelta(days=1))).total_seconds()
        results.sort(key=lambda item: (round(item[1] * 2) / 2, done.get(item[0].user_id, 0), waited(item[0]), item[1], str(item[0].id)))
    else:
        results.sort(key=lambda item: (item[1], str(item[0].id)))

    return results
