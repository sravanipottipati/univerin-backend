"""Offer messages: yes or no, the buyer's choice (founder's rewards specification, 19 Dec 2026).

Nothing is ticked for the buyer: until they say yes, offers are not sent to their phone. They are asked
once, after their first delivered order, and can change it in Profile any time. Messages about orders,
refunds and the account are always sent.
"""
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import OfferMessageChoice

OFFER_TYPES = ('coupon', 'reward', 'offer')


def choice_of(user):
    """True, False, or None when never asked."""
    return OfferMessageChoice.objects.filter(user=user).values_list('yes', flat=True).first()


def may_push(user, notif_type):
    return notif_type not in OFFER_TYPES or user.user_type != 'buyer' or choice_of(user) is True


class OfferMessagesView(APIView):
    """GET {choice, ask}; POST {yes: true|false, place: 'ask'|'profile'}."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from orders.models import Order
        choice = choice_of(request.user)
        ask = (choice is None and request.user.user_type == 'buyer'
               and Order.objects.filter(buyer=request.user, status='delivered').exists())
        return Response({'choice': choice, 'ask': ask})

    def post(self, request):
        yes, place = request.data.get('yes'), request.data.get('place')
        if request.user.user_type != 'buyer':
            return Response({'error': 'This is only for buyers.'}, status=403)
        if not isinstance(yes, bool) or place not in ('ask', 'profile'):
            return Response({'error': 'Choose yes or no.'}, status=400)
        if choice_of(request.user) is not yes:
            OfferMessageChoice.objects.create(user=request.user, yes=yes, place=place)
        return Response({'choice': yes, 'ask': False})
