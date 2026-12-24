"""App errors page (founder, 22 Dec 2026): which errors happen in the apps, how often, for how many
people, on which version, and the error code a user can read out (E-7K2QD)."""
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone
from rest_framework.response import Response

from users.models import AppErrorEvent, AppErrorGroup

from .auth import AdminPermission, audit
from .views import AdminView


def group_json(g, now):
    return {'id': g.id, 'message': g.message, 'screen': g.screen, 'count': g.count, 'users': g.users,
            'last_day': g.last_day, 'fatal': g.fatal, 'first_seen': g.first_seen.isoformat(), 'last_seen': g.last_seen.isoformat(),
            'last_version': g.last_version, 'resolved': bool(g.resolved_at), 'new': now - g.first_seen < timedelta(days=1)}


def event_json(e):
    u = e.user
    return {'code': e.code, 'at': e.happened_at.isoformat(), 'fatal': e.fatal, 'screen': e.screen, 'version': e.app_version,
            'platform': e.platform, 'device': e.device, 'role': e.role, 'town': e.town,
            'who': (u.full_name or u.phone_number) if u else 'Not signed in', 'phone': u.phone_number if u else ''}


class AppErrorsView(AdminView):
    permission_classes = [AdminPermission.require('feedback.view')]

    def get(self, request):
        now = timezone.now()
        p = request.query_params
        code = (p.get('code') or '').strip().upper()
        if code:
            e = AppErrorEvent.objects.select_related('group', 'user').filter(code=code).first()
            return Response({'found': event_json(e) | {'group': e.group_id} if e else None})
        qs = AppErrorGroup.objects.annotate(
            users=Count('events__user', distinct=True),
            last_day=Count('events', filter=Q(events__happened_at__gte=now - timedelta(days=1))),
            fatal=Count('events', filter=Q(events__fatal=True)))
        if p.get('show') != 'all':
            qs = qs.filter(resolved_at__isnull=True)
        groups = list(qs.order_by('-last_seen')[:200])
        return Response({'groups': [group_json(g, now) for g in groups],
                         'last_day': AppErrorEvent.objects.filter(happened_at__gte=now - timedelta(days=1)).count()})


class AppErrorDetailView(AdminView):
    permission_classes = [AdminPermission.require('feedback.view')]

    def get(self, request, group_id):
        g = AppErrorGroup.objects.filter(id=group_id).first()
        if not g:
            return Response({'error': 'Not found'}, status=404)
        events = g.events.select_related('user')[:50]
        versions = list(g.events.values('app_version').annotate(n=Count('id')).order_by('-n')[:10])
        return Response({'id': g.id, 'message': g.message, 'stack': g.stack, 'screen': g.screen, 'count': g.count,
                         'resolved': bool(g.resolved_at), 'resolved_by': g.resolved_by, 'versions': versions,
                         'events': [event_json(e) for e in events]})

    def post(self, request, group_id):
        g = AppErrorGroup.objects.filter(id=group_id).first()
        if not g:
            return Response({'error': 'Not found'}, status=404)
        fixed = request.data.get('resolved') is True
        g.resolved_at = timezone.now() if fixed else None
        g.resolved_by = (request.user.full_name or request.user.email) if fixed else ''
        g.save(update_fields=['resolved_at', 'resolved_by'])
        audit(request, 'app_error_resolved' if fixed else 'app_error_reopened', entity='app_error', entity_id=g.id, reason=g.message[:150])
        return Response({'ok': True})


def error_problems(now):
    """For the alert scan: a new kind of error in the last day, or one that crashes the app often."""
    out = {}
    since = now - timedelta(days=1)
    qs = (AppErrorGroup.objects.filter(resolved_at__isnull=True, last_seen__gte=since)
          .annotate(n=Count('events', filter=Q(events__happened_at__gte=since)),
                    crashes=Count('events', filter=Q(events__happened_at__gte=since, events__fatal=True)),
                    people=Count('events__user', distinct=True, filter=Q(events__happened_at__gte=since))))
    for g in qs:
        if g.first_seen >= since or g.crashes >= 3:
            out[f'app_error:{g.id}'] = dict(
                kind='app_error', severity='critical' if g.crashes >= 3 else 'warning',
                title=f'App error ({g.n} time{"s" if g.n != 1 else ""} today, {g.people} people): {g.message[:110]}',
                detail=f'Screen: {g.screen or "unknown"}. App version {g.last_version or "unknown"}. Open App errors to see who and where.',
                entity='app_error', entity_id=str(g.id))
    return out
