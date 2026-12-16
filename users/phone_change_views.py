from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from users.models import LoginNumberChange
from users.phone_change import PhoneChangeError, change_json, confirm, start


class LoginNumberView(APIView):
    """GET status. POST {"new_phone", "old_lost"} sends the OTP(s). PUT {"new_otp", "old_otp"} confirms."""
    permission_classes = [IsAuthenticated]

    def _refuse(self, request):
        if request.user.user_type != 'vendor':
            return Response({'error': 'Only restaurant accounts can change the login number here.'}, status=403)

    def get(self, request):
        last = LoginNumberChange.objects.filter(user=request.user, status__in=('pending', 'rejected', 'done')).order_by('-id').first()
        return Response({'phone_number': request.user.phone_number, 'last': last and change_json(last)})

    def post(self, request):
        bad = self._refuse(request)
        if bad:
            return bad
        try:
            c = start(request.user, request.data.get('new_phone'), old_lost=request.data.get('old_lost') is True)
        except PhoneChangeError as e:
            return Response({'error': str(e)}, status=e.status)
        return Response({'ok': True, 'needs_old_otp': not c.old_lost, 'new_phone': c.new_phone})

    def put(self, request):
        bad = self._refuse(request)
        if bad:
            return bad
        try:
            c = confirm(request.user, request.data.get('new_otp'), request.data.get('old_otp'))
        except PhoneChangeError as e:
            return Response({'error': str(e)}, status=e.status)
        return Response({'ok': True, 'change': change_json(c)})
