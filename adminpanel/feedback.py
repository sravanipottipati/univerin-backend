"""Feedback sent from the app. Town Admins see their own towns; the Super Admin sees all."""
from django.core.paginator import Paginator
from django.db.models import Avg, Count, Q
from django.utils import timezone
from rest_framework.response import Response

from users.models import Feedback
from vendors.image_url import https_image_url

from .auth import AdminPermission, audit
from .dashboard import allowed_towns, town_q
from .views import AdminView


def scoped(admin):
    qs = Feedback.objects.select_related('user').prefetch_related('photos')
    towns = allowed_towns(admin)
    return qs if towns is None else qs.filter(town_q('town', towns))


def feedback_json(f):
    return {'id': f.id, 'kind': f.kind, 'role': f.role, 'town': f.town, 'rating': f.rating, 'message': f.message,
            'name': f.user.full_name, 'phone': f.user.phone_number or '', 'app_version': f.app_version,
            'at': f.created_at.isoformat(), 'status': f.status, 'reply': f.reply, 'replied_by': f.replied_by,
            'replied_at': f.replied_at and f.replied_at.isoformat(), 'error_code': f.error_code,
            'photos': [https_image_url(p.image) for p in f.photos.all()]}


class FeedbackListView(AdminView):
    permission_classes = [AdminPermission.require('feedback.view')]

    def get(self, request):
        p, base = request.query_params, scoped(request.user)
        new = base.filter(status='new').count()
        if p.get('count'):                         # only the number for the menu
            return Response({'new': new})
        qs = base
        if p.get('role') in ('buyer', 'vendor', 'delivery_partner'):
            qs = qs.filter(role=p['role'])
        if p.get('kind') in dict(Feedback.KINDS):
            qs = qs.filter(kind=p['kind'])
        stars = qs.aggregate(avg=Avg('rating'), n=Count('rating'))
        if p.get('state') in ('new', 'done'):
            qs = qs.filter(status=p['state'])
        q = (p.get('q') or '').strip()
        if q:
            qs = qs.filter(Q(message__icontains=q) | Q(user__full_name__icontains=q) | Q(user__phone_number__icontains=q))
        page = Paginator(qs, 30).get_page(p.get('page'))
        return Response({'feedback': [feedback_json(f) for f in page], 'new': new, 'page': page.number, 'pages': page.paginator.num_pages,
                         'average': stars['avg'] and round(stars['avg'], 1), 'ratings': stars['n']})


class FeedbackActionView(AdminView):
    permission_classes = [AdminPermission.require('feedback.view')]

    def post(self, request, feedback_id, action):
        f = scoped(request.user).filter(id=feedback_id).first()
        if f is None:
            return Response({'error': 'Not found'}, status=404)
        me = request.user
        if action == 'reply':
            reply = str(request.data.get('reply') or '').strip()[:1000]
            if len(reply) < 2:
                return Response({'error': 'Write a reply.'}, status=400)
            f.reply, f.replied_by, f.replied_at, f.status = reply, me.full_name or me.email, timezone.now(), 'done'
            self.tell(f)
        elif action in ('done', 'reopen'):
            f.status = 'done' if action == 'done' else 'new'
        else:
            return Response({'error': 'Unknown action'}, status=400)
        f.save(update_fields=['reply', 'replied_by', 'replied_at', 'status'])
        audit(request, f'feedback_{action}', entity='feedback', entity_id=f.id, after={'town': f.town, 'role': f.role})
        return Response({'ok': True, 'feedback': feedback_json(f)})

    def tell(self, f):
        from orders.models import Notification
        from orders.push_service import queue_push_notification
        title = 'UNIVERIN replied to your feedback'
        n = Notification.objects.create(user=f.user, type='feedback', title=title, message=f.reply)
        queue_push_notification(user=f.user, title=title, message=f.reply[:150], notification=n, payload={'type': 'feedback'})
