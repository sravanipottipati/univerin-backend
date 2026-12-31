from django.shortcuts import render

# Create your views here.
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated
from rest_framework import status

from .models import DeliveryPartner



def not_approved_text(dp):
    """Why a partner cannot work now, in plain words (31 Dec 2026: on hold has its own message)."""
    if dp.status == 'on_hold':
        why = f': {dp.rejection_reason}' if dp.rejection_reason else ''
        return f'Your account is on hold{why}. Please contact UNIVERIN support.'
    return 'Your account is not yet approved'

class DPOnboardingVehicleView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if request.user.user_type != 'delivery_partner':
            return Response({'error': 'Not a delivery partner account'}, status=status.HTTP_403_FORBIDDEN)

        vehicle_type = request.data.get('vehicle_type', '').strip()
        vehicle_number = request.data.get('vehicle_number', '').strip()

        if vehicle_type not in ['bike', 'scooter', 'bicycle']:
            return Response({'error': 'Select a valid vehicle type'}, status=status.HTTP_400_BAD_REQUEST)
        if not vehicle_number:
            return Response({'error': 'Vehicle registration number is required'}, status=status.HTTP_400_BAD_REQUEST)

        dp, created = DeliveryPartner.objects.get_or_create(user=request.user)
        dp.vehicle_type = vehicle_type
        dp.vehicle_number = vehicle_number
        dp.save()

        return Response({'message': 'Vehicle details saved', 'status': dp.status}, status=status.HTTP_200_OK)


class DPOnboardingDocumentsView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if request.user.user_type != 'delivery_partner':
            return Response({'error': 'Not a delivery partner account'}, status=status.HTTP_403_FORBIDDEN)

        dp, created = DeliveryPartner.objects.get_or_create(user=request.user)

        for field in ['aadhaar_number', 'pan_number', 'driving_licence_number']:
            if field in request.data:
                setattr(dp, field, request.data[field])

        for field in ['aadhaar_document', 'pan_document', 'driving_licence_document', 'selfie_photo']:
            if field in request.FILES:
                setattr(dp, field, request.FILES[field])

        dp.save()
        dp.submit_for_verification()

        return Response({
            'message': 'Documents saved',
            'status': dp.status,
            'has_all_documents': dp.has_all_documents(),
        }, status=status.HTTP_200_OK)


class DPOnboardingStatusView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        if request.user.user_type != 'delivery_partner':
            return Response({'error': 'Not a delivery partner account'}, status=status.HTTP_403_FORBIDDEN)

        try:
            dp = request.user.delivery_partner
        except DeliveryPartner.DoesNotExist:
            return Response({
                'status': 'pending_kyc', 'has_all_documents': False,
                'vehicle_type': None, 'vehicle_number': None,
            }, status=status.HTTP_200_OK)

        return Response({
            'status': dp.status,
            'has_all_documents': dp.has_all_documents(),
            'vehicle_type': dp.vehicle_type,
            'vehicle_number': dp.vehicle_number,
            'rejection_reason': dp.rejection_reason,
        }, status=status.HTTP_200_OK)
class DPDutyToggleView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if request.user.user_type != 'delivery_partner':
            return Response({'error': 'Not a delivery partner account'}, status=status.HTTP_403_FORBIDDEN)

        try:
            dp = request.user.delivery_partner
        except DeliveryPartner.DoesNotExist:
            return Response({'error': 'Complete onboarding first'}, status=status.HTTP_400_BAD_REQUEST)

        if dp.status != 'approved':
            return Response({'error': not_approved_text(dp)}, status=status.HTTP_403_FORBIDDEN)

        from users.play_review_otp import is_restricted_review_account
        if is_restricted_review_account(request.user.phone_number):
            if dp.is_online:
                dp.is_online = False
                dp._offline_reason = 'system'
                dp.save(update_fields=['is_online', 'updated_at'])
            return Response(
                {'error': 'Review accounts cannot go online', 'is_online': False},
                status=status.HTTP_403_FORBIDDEN,
            )

        is_online = request.data.get('is_online', False)
        # Security deposit (founder's document v2.0): no paid deposit, no going online. Going offline always works.
        from deposits.rules import BLOCKED, can_take_orders
        if is_online and not can_take_orders(request.user):
            return Response({'error': BLOCKED, 'deposit_required': True, 'is_online': dp.is_online},
                            status=status.HTTP_403_FORBIDDEN)
        dp.is_online = bool(is_online)
        if not dp.is_online:
            dp.going_home_until = None     # going home ends with the working day
        dp.save(update_fields=['is_online', 'going_home_until', 'updated_at'])
        # Going offline stops NEW offers; a delivery in progress must still be finished.
        from delivery_partner.availability import active_delivery_count
        active = active_delivery_count(request.user) if not dp.is_online else 0
        return Response({'message': 'Status updated', 'is_online': dp.is_online,
                         'active_deliveries': active,
                         'notice': 'You are offline for new orders. Please finish your current delivery.' if active else ''},
                        status=status.HTTP_200_OK)
class DPLocationUpdateView(APIView):
    """
    POST /dp/location/update/
    body: { "latitude": 17.4123, "longitude": 78.4567 }
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if request.user.user_type != 'delivery_partner':
            return Response({'error': 'Not a delivery partner account'}, status=status.HTTP_403_FORBIDDEN)

        try:
            dp = request.user.delivery_partner
        except DeliveryPartner.DoesNotExist:
            return Response({'error': 'Complete onboarding first'}, status=status.HTTP_400_BAD_REQUEST)

        latitude = request.data.get('latitude')
        longitude = request.data.get('longitude')

        if latitude is None or longitude is None:
            return Response({'error': 'latitude and longitude are required'}, status=status.HTTP_400_BAD_REQUEST)

        import math

        try:
            latitude = float(latitude)
            longitude = float(longitude)
        except (TypeError, ValueError, OverflowError):
            return Response(
                {'error': 'Latitude and longitude must be valid numbers'},
                status=status.HTTP_400_BAD_REQUEST
            )

        if (
            not math.isfinite(latitude)
            or not math.isfinite(longitude)
            or not -90 <= latitude <= 90
            or not -180 <= longitude <= 180
        ):
            return Response(
                {'error': 'Latitude or longitude is outside the valid range'},
                status=status.HTTP_400_BAD_REQUEST
            )

        from django.utils import timezone
        dp.current_latitude = latitude
        dp.current_longitude = longitude
        dp.location_updated_at = timezone.now()
        # Older apps can show only one order, so they are never offered a second one.
        dp.carries_many = request.data.get('many_orders') is True
        dp.save(update_fields=['current_latitude', 'current_longitude', 'location_updated_at', 'carries_many'])

        return Response({'message': 'Location updated'}, status=status.HTTP_200_OK)

class DPAvailabilityView(APIView):
    """GET/PUT the partner's optional availability preferences (addendum B).
    Preferences are information for planning only, never compulsory shifts."""
    permission_classes = [IsAuthenticated]

    def _dp(self, request):
        if request.user.user_type != 'delivery_partner':
            return None
        return DeliveryPartner.objects.filter(user=request.user).first()

    def get(self, request):
        from delivery_partner.availability import preference_json, today_summary
        dp = self._dp(request)
        if not dp:
            return Response({'error': 'Not a delivery partner account'}, status=status.HTTP_403_FORBIDDEN)
        return Response({'preferences': preference_json(dp), 'today': today_summary(dp)})

    def put(self, request):
        from delivery_partner.availability import preference_json, save_preferences
        dp = self._dp(request)
        if not dp:
            return Response({'error': 'Not a delivery partner account'}, status=status.HTTP_403_FORBIDDEN)
        err = save_preferences(dp, request.data)
        if err:
            return Response({'error': err}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'preferences': preference_json(dp)})


class DPPayoutView(APIView):
    """GET/PUT where the partner's earnings are paid (UPI or bank)."""
    permission_classes = [IsAuthenticated]

    def _dp(self, request):
        if request.user.user_type != 'delivery_partner':
            return None
        return DeliveryPartner.objects.filter(user=request.user).first()

    def get(self, request):
        from delivery_partner.payout import payout_json
        dp = self._dp(request)
        if not dp:
            return Response({'error': 'Not a delivery partner account'}, status=status.HTTP_403_FORBIDDEN)
        return Response({'payout': payout_json(dp)})

    def put(self, request):
        from delivery_partner.payout import payout_json, save_payout
        dp = self._dp(request)
        if not dp:
            return Response({'error': 'Not a delivery partner account'}, status=status.HTTP_403_FORBIDDEN)
        err = save_payout(dp, request.data)
        if err:
            return Response({'error': err}, status=status.HTTP_400_BAD_REQUEST)
        return Response({'payout': payout_json(dp)})
