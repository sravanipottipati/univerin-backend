"""
Buyer personal-data erasure.

Only buyers with no transaction or review history are eligible.
This function must be called inside the authorized deletion processor.
"""

from django.db import transaction
from django.utils import timezone

from orders.models import Order, RazorpayCheckout, ReturnRequest, Refund


class BuyerErasureNotReadyError(Exception):
    """Buyer cannot safely be erased yet."""


@transaction.atomic
def erase_buyer_personal_data(user):
    if user.user_type != "buyer":
        raise ValueError("Buyer erasure requires a buyer account.")

    if user.is_staff or user.is_admin or user.is_deleted:
        raise BuyerErasureNotReadyError(
            "Protected or previously deleted account."
        )

    if (
        Order.objects.filter(buyer=user).exists()
        or Order.objects.filter(delivery_partner=user).exists()
        or RazorpayCheckout.objects.filter(buyer=user).exists()
        or user.multi_shop_checkouts.exists()
        or Refund.objects.filter(requested_by=user).exists()
        or Refund.objects.filter(approved_by=user).exists()
        or ReturnRequest.objects.filter(buyer=user).exists()
        or user.reviews.exists()
    ):
        raise BuyerErasureNotReadyError(
            "Account has historical records requiring retention review."
        )

    # External asset cleanup must be completed through the
    # separate cleanup and reconciliation workflow.
    # Never delete storage objects inside this database transaction.
    if user.profile_photo and user.profile_photo.name:
        raise BuyerErasureNotReadyError(
            "Profile photo requires verified external cleanup."
        )

    user.addresses.all().delete()
    user.cart_items.all().delete()
    user.wishlist.all().delete()
    user.notifications.all().delete()
    user.feedback.all().delete()
    user.offer_message_choices.all().delete()
    from offers.models import Birthday, Invite, InviteCode
    for model, field in ((Birthday, 'buyer'), (InviteCode, 'buyer'), (Invite, 'friend'), (Invite, 'inviter')):
        model.objects.filter(**{field: user}).delete()
    user.reset_otps.all().delete()
    user.push_notification_jobs.all().delete()

    user.full_name = "Deleted User"
    user.phone_number = None
    user.email = None
    user.fcm_token = None
    user.town = None
    user.profile_photo = None

    user.set_unusable_password()
    user.is_active = False
    user.is_deleted = True
    user.deleted_at = timezone.now()

    user.save()

    return user


ACTIVE_DONE = ("delivered", "cancelled", "rejected")


@transaction.atomic
def close_buyer_keep_records(user):
    """Founder, 1 Jan 2027: close a buyer account that has past orders, so the phone number is free
    again (e.g. to join as a seller). Orders, payments and refunds stay as they are, for accounts
    and GST; the person's name stays on them. Sign-in, phone, email, addresses and cart are removed.
    Refused while an order is still running or a refund is open."""
    if user.user_type != "buyer":
        raise ValueError("Only a buyer account can be closed here.")
    if user.is_staff or user.is_admin or user.is_deleted:
        raise BuyerErasureNotReadyError("Protected or previously deleted account.")
    if Order.objects.filter(buyer=user).exclude(status__in=ACTIVE_DONE).exists():
        raise BuyerErasureNotReadyError("An order is still running.")
    if Order.objects.filter(delivery_partner=user).exists():
        raise BuyerErasureNotReadyError("Account has deliveries.")
    if Refund.objects.filter(requested_by=user, status__in=("requested", "approved")).exists():
        raise BuyerErasureNotReadyError("A refund is still open.")

    user.addresses.all().delete()
    user.cart_items.all().delete()
    user.wishlist.all().delete()
    user.reset_otps.all().delete()
    user.push_notification_jobs.all().delete()

    user.phone_number = None
    user.email = None
    user.fcm_token = None
    user.set_unusable_password()
    user.is_active = False
    user.is_deleted = True
    user.deleted_at = timezone.now()
    user.save()
    return user
