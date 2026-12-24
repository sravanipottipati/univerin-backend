"""Feedback from the app (founder, 18 Dec 2026): buyers, restaurants and delivery partners tell
UNIVERIN what they think; the Town Admin and Super Admin read it, and can reply.

GET  /api/users/feedback/   my own feedback with the replies
POST /api/users/feedback/   {"kind", "message", "rating", "app_version", "error_code"}, or multipart with up to 3
                            screenshots as "photo" (founder, 22 Dec 2026)
"""
import re
from datetime import timedelta

from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Feedback, FeedbackPhoto

MAX_PHOTOS = 3
PHOTO_TYPES = ('image/jpeg', 'image/png', 'image/webp')
MAX_PHOTO = 8 * 1024 * 1024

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
            'photos': f.photos.count(), 'error_code': f.error_code,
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
        if (request.content_type or '').startswith('multipart/'):   # a form with screenshots sends text
            rating = int(rating) if isinstance(rating, str) and rating.isdigit() else (None if rating in ('', 'null', None) else rating)
        if rating is not None and (isinstance(rating, bool) or rating not in (1, 2, 3, 4, 5)):
            return Response({'error': 'The rating must be 1 to 5 stars.'}, status=400)
        if Feedback.objects.filter(user=user, created_at__gte=timezone.now() - timedelta(days=1)).count() >= MAX_A_DAY:
            return Response({'error': 'You sent many messages today. Please call support if it is urgent.'}, status=429)
        photos = request.FILES.getlist('photo')
        if len(photos) > MAX_PHOTOS:
            return Response({'error': f'You can add up to {MAX_PHOTOS} screenshots.'}, status=400)
        for p in photos:
            if p.content_type not in PHOTO_TYPES:
                return Response({'error': 'Please add JPG or PNG screenshots.'}, status=400)
            if p.size > MAX_PHOTO:
                return Response({'error': 'A screenshot is too large. Please use one under 8 MB.'}, status=400)
        code = str(d.get('error_code') or '').strip().upper()
        f = Feedback.objects.create(user=user, role=user.user_type, town=town_of(user), kind=kind, rating=rating,
                                    message=message[:1000], app_version=str(d.get('app_version') or '')[:20],
                                    error_code=code if re.match(r'^E-[A-Z0-9]{4,8}$', code) else '')
        for p in photos:
            FeedbackPhoto.objects.create(feedback=f, image=p)
        return Response(mine(f), status=201)
