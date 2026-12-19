"""Feedback from the app (founder, 18 Dec 2026): buyers, restaurants and delivery partners tell
UNIVERIN what they think; the Town Admin and Super Admin read it, and can reply.

GET  /api/users/feedback/   my own feedback with the replies
POST /api/users/feedback/   {"kind", "message", "rating", "app_version"}
"""
from datetime import timedelta

from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Feedback

MAX_A_DAY = 10
SENDERS = ('buyer', 'vendor', 'delivery_partner')


def town_of(user):
    """Where this person belongs, so the right Town Admin sees it. Empty: only all-town admins."""
    vendor = getattr(user, 'vendor', None) if user.user_type == 'vendor' else None
    town = (vendor.town if vendor else user.town) or ''
    if not town.strip() and user.user_type == 'buyer':
        from orders.models import Order
        town = Order.objects.filter(buyer=user).order_by('-created_at').values_list('vendor__town', flat=True).first() or ''
    return town.strip()[:100]


def mine(f):
    return {'id': f.id, 'kind': f.kind, 'rating': f.rating, 'message': f.message, 'at': f.created_at.isoformat(),
            'reply': f.reply, 'replied_at': f.replied_at and f.replied_at.isoformat(), 'done': f.status == 'done'}


class FeedbackView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response([mine(f) for f in Feedback.objects.filter(user=request.user)[:20]])

    def post(self, request):
        user, d = request.user, request.data
        if user.user_type not in SENDERS:
            return Response({'error': 'This account cannot send feedback.'}, status=403)
        kind, message = d.get('kind'), str(d.get('message') or '').strip()
        if kind not in dict(Feedback.KINDS):
            return Response({'error': 'Choose what it is about.'}, status=400)
        if len(message) < 3:
            return Response({'error': 'Please write your feedback.'}, status=400)
        rating = d.get('rating')
        if rating is not None and (isinstance(rating, bool) or rating not in (1, 2, 3, 4, 5)):
            return Response({'error': 'The rating must be 1 to 5 stars.'}, status=400)
        if Feedback.objects.filter(user=user, created_at__gte=timezone.now() - timedelta(days=1)).count() >= MAX_A_DAY:
            return Response({'error': 'You sent many messages today. Please call support if it is urgent.'}, status=429)
        f = Feedback.objects.create(user=user, role=user.user_type, town=town_of(user), kind=kind, rating=rating,
                                    message=message[:1000], app_version=str(d.get('app_version') or '')[:20])
        return Response(mine(f), status=201)
