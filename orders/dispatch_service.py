from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from delivery_partner.assistant import allows
from delivery_partner.matching import find_nearby_delivery_partners
from orders import batching
from orders.models import DeliveryOffer, DeliveryProblem, Order


def create_next_delivery_offer(order_id):
    """
    Create an offer (DP_OFFER_SECONDS, 20 seconds) for the nearest eligible DP.

    Returns the new DeliveryOffer, or None when dispatch
    cannot proceed.
    """
    with transaction.atomic():
        order = (
            Order.objects.select_for_update()
            .select_related("vendor")
            .get(pk=order_id)
        )

        # Dispatch only for active, Seller-accepted orders.
        if order.status not in ["accepted", "preparing"]:
            return None

        # Scheduled orders: the rider search starts shortly before the time (25 Dec 2026).
        from orders.schedule import too_early_to_dispatch
        if too_early_to_dispatch(order):
            return None

        # Do not offer an order already assigned to a DP.
        if order.delivery_partner_id is not None:
            return None

        if order.dp_status not in ["unassigned", "offered"]:
            return None

        # Never create two simultaneous pending offers.
        if DeliveryOffer.objects.filter(
            order=order,
            status="pending",
        ).exists():
            return None

        candidates = find_nearby_delivery_partners(order.vendor)

        # Prefer partners who have never received this order.
        # Never retry a rejected or accepted offer.
        blocked_ids = set(
            DeliveryOffer.objects.filter(
                order=order,
                status__in=["rejected", "accepted", "pending"],
            ).values_list("delivery_partner_id", flat=True)
        )
        previously_offered_ids = set(
            DeliveryOffer.objects.filter(order=order)
            .values_list("delivery_partner_id", flat=True)
        )

        new_candidates = [
            (dp, distance_km)
            for dp, distance_km in candidates
            if dp.user_id not in previously_offered_ids
        ]
        expired_candidates = [
            (dp, distance_km)
            for dp, distance_km in candidates
            if dp.user_id in previously_offered_ids
            and dp.user_id not in blocked_ids
        ]

        # Partners already on a delivery who can add this order (off unless switched on).
        busy = batching.busy_candidates(order)
        on_route = [c for c in busy if c[1]["kind"] == "same_route"]
        others = [c for c in busy if c[1]["kind"] != "same_route"]
        free = [(dp, None) for dp, _ in new_candidates]
        # Founder, 28 Dec 2026: orders under Rs 350 go as batch orders, so a partner already on the same route
        # is asked first; bigger orders keep the usual order (free partners first, unless switched).
        small = order.subtotal is not None and order.subtotal < settings.MULTI_DELIVERY_SMALL_ORDER_BELOW
        if settings.MULTI_DELIVERY_SAME_ROUTE_FIRST or small:
            asked = on_route + free
        else:
            asked = free + on_route
        asked += others + [(dp, None) for dp, _ in expired_candidates]

        # Going home mode: only orders that take the partner nearer to home.
        asked = [c for c in asked if allows(c[0], order)]

        for dp, extra in asked:
            offer = DeliveryOffer.objects.create(
                order=order,
                delivery_partner=dp.user,
                status="pending",
                expires_at=timezone.now() + timedelta(
                    seconds=batching.BUSY_OFFER_SECONDS if extra else settings.DP_OFFER_SECONDS
                ),
                **(extra or {}),
            )

            order.dp_status = "offered"
            order.save(update_fields=["dp_status", "updated_at"])

            # Create an offer-specific notification and push job.
            # Both database records commit with the delivery offer.
            from orders.models import Notification
            from orders.push_service import queue_push_notification

            notification = Notification.objects.create(
                user=dp.user,
                type="delivery_offer",
                title=(
                    "One more order on your way"
                    if extra and extra["kind"] == "same_route"
                    else "Another order is waiting" if extra
                    else "New Delivery Request"
                ),
                message=(
                    f"{order.vendor.shop_name}: only {extra['extra_km']} km more. "
                    "Stop safely before you open UNIVERIN."
                    if extra
                    else "A new delivery request is available. "
                    "Open UNIVERIN to review it."
                ),
                order=order,
            )

            queue_push_notification(
                user=dp.user,
                title=notification.title,
                message=notification.message,
                notification=notification,
                delivery_offer=offer,
            )

            return offer

        return None


def expire_delivery_offer(offer_id):
    """
    Expire a pending offer whose deadline has passed, then
    attempt to offer the order to the next eligible partner.

    Returns True if an offer was expired; otherwise False.
    """
    with transaction.atomic():
        # Read the order ID without acquiring a row lock.
        try:
            offer_order_id = DeliveryOffer.objects.values_list(
                "order_id", flat=True
            ).get(pk=offer_id)
        except DeliveryOffer.DoesNotExist:
            return False

        # Consistent lock order: Order first, then DeliveryOffer.
        order = Order.objects.select_for_update().get(pk=offer_order_id)

        try:
            offer = DeliveryOffer.objects.select_for_update().get(
                pk=offer_id,
                order_id=order.id,
            )
        except DeliveryOffer.DoesNotExist:
            return False

        now = timezone.now()

        # Recheck after acquiring both locks.
        if offer.status != "pending" or offer.expires_at > now:
            return False

        offer.status = "expired"
        offer.responded_at = now
        offer.save(update_fields=["status", "responded_at"])
        auto_offline_if_ignoring(offer.delivery_partner_id)

        # Do not retry for orders that are no longer dispatchable.
        if (
            order.delivery_partner_id is not None
            or order.status not in ["accepted", "preparing"]
            or order.dp_status not in ["unassigned", "offered"]
        ):
            return True

        order.dp_status = "unassigned"
        order.save(update_fields=["dp_status", "updated_at"])

    # Start the next offer outside the expiration transaction.
    create_next_delivery_offer(order.id)
    return True


def expire_due_delivery_offers():
    """
    Expire all offers that have reached their deadline.
    Returns the number successfully expired.
    """
    due_offer_ids = list(
        DeliveryOffer.objects.filter(
            status="pending",
            expires_at__lte=timezone.now(),
        ).values_list("id", flat=True)
    )

    expired_count = 0

    for offer_id in due_offer_ids:
        if expire_delivery_offer(offer_id):
            expired_count += 1

    return expired_count


def _scheduled_due(max_age_minutes):
    """Scheduled orders (25 Dec 2026), placed long ago, whose rider-search time has come."""
    from orders.schedule import DISPATCH_BEFORE
    now = timezone.now()
    return list(
        Order.objects.exclude(scheduled_for__isnull=True).filter(
            status__in=["accepted", "preparing"],
            dp_status="unassigned",
            delivery_partner__isnull=True,
            scheduled_for__lte=now + timedelta(minutes=DISPATCH_BEFORE),
            scheduled_for__gte=now - timedelta(minutes=max_age_minutes),
        ).order_by("scheduled_for").values_list("id", flat=True)
    )


def _orders_after_breakdown(cutoff):
    """Older orders that need a new partner because the first one's vehicle broke down."""
    return list(
        DeliveryProblem.objects.filter(
            kind="breakdown",
            created_at__gte=cutoff,
            order__status__in=["accepted", "preparing"],
            order__dp_status="unassigned",
            order__delivery_partner__isnull=True,
        ).values_list("order_id", flat=True).distinct().order_by("order_id")
    )


def retry_recent_unassigned_orders(max_age_minutes=30):
    """
    Retry dispatch for recently created, unassigned orders.

    Existing dispatch safeguards prevent duplicate pending offers
    and repeated offers to the same delivery partner.
    """
    cutoff = timezone.now() - timedelta(minutes=max_age_minutes)

    order_ids = list(
        Order.objects.filter(
            status__in=["accepted", "preparing"],
            dp_status="unassigned",
            delivery_partner__isnull=True,
            created_at__gte=cutoff,
        )
        .order_by("created_at")
        .values_list("id", flat=True)
    )

    order_ids += [i for i in _orders_after_breakdown(cutoff) if i not in order_ids]
    order_ids += [i for i in _scheduled_due(max_age_minutes) if i not in order_ids]

    created_count = 0

    for order_id in order_ids:
        offer = create_next_delivery_offer(order_id)
        if offer is not None:
            created_count += 1

    return created_count


def auto_offline_if_ignoring(partner_user_id):
    """Founder, 1 Jan 2027: a partner who lets DP_AUTO_OFFLINE_AFTER offers in a row run out is set
    Offline, so the next orders don't wait on them. 0 (default) = never. They can go Online again."""
    from django.conf import settings
    limit = int(getattr(settings, "DP_AUTO_OFFLINE_AFTER", 0) or 0)
    if limit <= 0:
        return False
    last = list(DeliveryOffer.objects.filter(delivery_partner_id=partner_user_id)
                .exclude(status="pending").order_by("-offered_at").values_list("status", flat=True)[:limit])
    if len(last) < limit or any(s != "expired" for s in last):
        return False
    from delivery_partner.models import DeliveryPartner
    dp = DeliveryPartner.objects.filter(user_id=partner_user_id, is_online=True).first()
    if not dp:
        return False
    dp.is_online = False
    dp.save()
    from orders.models import Notification
    from orders.push_service import queue_push_notification
    title = "You are Offline now"
    message = f"You did not answer {limit} orders in a row, so we set you Offline. Go Online again when you are ready."
    n = Notification.objects.create(user=dp.user, type="order_update", title=title, message=message)
    queue_push_notification(user=dp.user, title=title, message=message, notification=n)
    return True
