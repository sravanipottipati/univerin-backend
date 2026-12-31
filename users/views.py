from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated, AllowAny
from users.permissions import signup_type
from rest_framework.decorators import api_view, permission_classes
from rest_framework_simplejwt.tokens import RefreshToken
from django.contrib.auth import authenticate
from django.utils import timezone
from .serializers import RegisterSerializer, UserSerializer
from .models import User, Address, PasswordResetOTP, AccountDeletionRequest, AccountDeletionAsset


def get_tokens_for_user(user):
    refresh = RefreshToken.for_user(user)
    return {
        'refresh': str(refresh),
        'access':  str(refresh.access_token),
    }


class RegisterView(APIView):
    permission_classes = [AllowAny]
    def post(self, request):
        serializer = RegisterSerializer(data=request.data)
        if serializer.is_valid():
            user   = serializer.save()
            from .welcome_notifications import create_welcome_notification
            create_welcome_notification(user)
            tokens = get_tokens_for_user(user)
            return Response({
                'message': 'Registration successful',
                'user':    UserSerializer(user).data,
                'tokens':  tokens
            }, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


# ─── FIREBASE OTP LOGIN ──────────────────────────────────────────────────────
import firebase_admin
from firebase_admin import credentials, auth as firebase_auth

# Initialize Firebase Admin SDK (only once)
def _init_firebase():
    import os, json
    if firebase_admin._apps:
        return
    try:
        firebase_key = os.environ.get('FIREBASE_SERVICE_ACCOUNT_JSON')
        if firebase_key:
            cred = credentials.Certificate(json.loads(firebase_key))
        else:
            cred = credentials.Certificate('firebase-service-account.json')
        firebase_admin.initialize_app(cred)
    except Exception as e:
        print(f'Firebase init error: {e}')
_init_firebase()

@api_view(['POST'])
@permission_classes([AllowAny])
def firebase_otp_login(request):
    """Verify Firebase ID token and return JWT tokens"""
    id_token = request.data.get('id_token')
    user_type = signup_type(request.data.get('user_type', 'buyer'))  # never 'admin'
    full_name = request.data.get('full_name', '')

    if not id_token:
        return Response({'error': 'Firebase ID token is required'}, status=400)

    try:
        # Verify the Firebase token
        decoded_token = firebase_auth.verify_id_token(id_token)
        phone_number  = decoded_token.get('phone_number', '')

        if not phone_number:
            return Response({'error': 'Phone number not found in token'}, status=400)

        # Remove +91 prefix if present
        phone_number = phone_number.replace('+91', '').strip()

        # Find or create user
        try:
            user = User.objects.get(phone_number=phone_number)
        except User.DoesNotExist:
            # Create new user
            user = User.objects.create_user(
                phone_number=phone_number,
                password=None,
                user_type=user_type,
                full_name=full_name or phone_number,
            )
            user.set_unusable_password()
            user.save()

        if not user.is_active:
            return Response({'error': 'This account has been deactivated.'}, status=403)

        if is_account_deletion_processing(user):
            return Response(
                {'error': 'This account is undergoing deletion and cannot log in.'},
                status=403,
            )

        tokens = get_tokens_for_user(user)
        return Response({
            'message': 'Login successful',
            'user':    UserSerializer(user).data,
            'tokens':  tokens,
            'is_new_user': False,
        }, status=200)

    except firebase_auth.InvalidIdTokenError:
        return Response({'error': 'Invalid or expired OTP. Please try again.'}, status=401)
    except Exception as e:
        return Response({'error': str(e)}, status=500)


def is_account_deletion_processing(user):
    """Block access after deletion cleanup begins."""
    if user.is_deleted:
        return True

    deletion_requests = AccountDeletionRequest.objects.filter(
        user=user
    )

    if deletion_requests.filter(
        status__in=["processing", "completed"]
    ).exists():
        return True

    return AccountDeletionAsset.objects.filter(
        deletion_request__user=user,
        deletion_request__status__in=["pending", "processing"],
        attempts__gt=0,
    ).exists()


@api_view(['POST'])
@permission_classes([AllowAny])
def send_register_otp(request):
    """Send OTP for registration — creates account after verification"""
    phone_number = request.data.get('phone_number', '').strip()
    if not phone_number or len(phone_number) != 10:
        return Response({'error': 'Enter a valid 10-digit phone number'}, status=400)
    # Check if already registered
    if User.objects.filter(phone_number=phone_number, is_active=True).exists():
        return Response({'error': 'An account already exists with this phone number. Please login instead.'}, status=400)
    from .models import PasswordResetOTP
    # Create temp user or use existing inactive
    user, created = User.objects.get_or_create(
        phone_number=phone_number,
        defaults={'full_name': request.data.get('full_name', ''), 'user_type': signup_type(request.data.get('user_type', 'buyer')), 'is_active': False}
    )
    if not created:
        if is_account_deletion_processing(user):
            return Response(
                {'error': 'This account is undergoing deletion and cannot be reactivated.'},
                status=403,
            )
        user.full_name = request.data.get('full_name', user.full_name)
        user.save()
    otp_code = PasswordResetOTP.generate_otp()
    PasswordResetOTP.objects.create(user=user, otp=otp_code)
    import requests as req, os
    api_key = os.environ.get("TWOFACTOR_API_KEY", "")
    if api_key:
        try:
            url = f"https://2factor.in/API/V1/{api_key}/SMS/+91{phone_number}/{otp_code}"
            resp = req.get(url, timeout=10)
        except Exception as e:
            print(f"[Register OTP] SMS error: {e}")
    return Response({'message': 'OTP sent successfully'}, status=200)

@api_view(['POST'])
@permission_classes([AllowAny])
def verify_register_otp(request):
    """Verify OTP and activate account"""
    phone_number = request.data.get('phone_number', '').strip()
    otp_code     = request.data.get('otp', '').strip()
    full_name    = request.data.get('full_name', '').strip()
    user_type    = signup_type(request.data.get('user_type', 'buyer'))
    if not phone_number or not otp_code:
        return Response({'error': 'Phone number and OTP are required'}, status=400)
    try:
        user = User.objects.get(phone_number=phone_number)
    except User.DoesNotExist:
        return Response({'error': 'No account found'}, status=404)
    if is_account_deletion_processing(user):
        return Response(
            {'error': 'This account is undergoing deletion and cannot be reactivated.'},
            status=403,
        )

    if user.is_active:
        return Response({
            'error': 'This account is already registered. Please login instead.'
        }, status=400)
    from .models import PasswordResetOTP
    try:
        otp_record = PasswordResetOTP.objects.filter(
            user=user, otp=otp_code, is_used=False
        ).latest('created_at')
    except PasswordResetOTP.DoesNotExist:
        return Response({'error': 'Invalid OTP. Please check and try again.'}, status=400)
    if not otp_record.is_valid():
        return Response({'error': 'OTP has expired. Please request a new one.'}, status=400)
    otp_record.is_used = True
    otp_record.save()
    # Create welcome notification only on first activation.
    first_activation = not user.is_active
    # Activate user
    user.is_active = True
    if full_name:
        user.full_name = full_name
    user.user_type = user_type
    user.set_unusable_password()
    user.save()
    if first_activation:
        from .welcome_notifications import create_welcome_notification
        create_welcome_notification(user)
    tokens = get_tokens_for_user(user)
    return Response({
        'message': 'Registration successful',
        'user': UserSerializer(user).data,
        'tokens': tokens,
    }, status=201)

@api_view(['POST'])
@permission_classes([AllowAny])
def send_login_otp(request):
    """Send OTP for login (no password needed)"""
    phone_number = request.data.get('phone_number', '').strip()
    if not phone_number or len(phone_number) != 10:
        return Response({'error': 'Enter a valid 10-digit phone number'}, status=400)
    try:
        user = User.objects.get(phone_number=phone_number)
    except User.DoesNotExist:
        return Response({'error': 'No account found with this phone number. Please register first.'}, status=404)
    if not user.is_active:
        return Response({'error': 'This account has been deactivated.'}, status=403)

    if is_account_deletion_processing(user):
        return Response(
            {'error': 'This account has a deletion request and cannot log in.'},
            status=403,
        )

    # Limit OTP requests per phone number to reduce SMS abuse.
    import hashlib
    from django.core.cache import cache

    digest = hashlib.sha256(phone_number.encode()).hexdigest()
    send_key = 'login_otp_send_' + digest

    from django.db import connection, transaction

    lock_id = int.from_bytes(
        hashlib.sha256(
            ('otp-send-lock:' + phone_number).encode()
        ).digest()[:8],
        'big',
        signed=True,
    )

    with transaction.atomic():
        if connection.vendor == 'postgresql':
            with connection.cursor() as cursor:
                cursor.execute(
                    'SELECT pg_advisory_xact_lock(%s)',
                    [lock_id],
                )

        requests_made = cache.get(send_key, 0)

        if requests_made >= 3:
            return Response(
                {'error': 'Too many OTP requests. Try again in 15 minutes.'},
                status=429,
            )

        if requests_made == 0:
            cache.set(send_key, 1, timeout=900)
        else:
            cache.incr(send_key)

    # Review accounts use a separately configured OTP.
    # Never send an SMS or generate a random OTP for these accounts.
    from .play_review_otp import is_review_account
    if is_review_account(phone_number):
        if user.is_staff or user.is_admin:
            return Response({'error': 'Login unavailable'}, status=403)
        return Response({'message': 'OTP sent successfully'}, status=200)

    # Normal customer login: generate and send a temporary OTP.
    from .models import PasswordResetOTP
    otp_code = PasswordResetOTP.generate_otp()
    PasswordResetOTP.objects.create(user=user, otp=otp_code)
    # Send OTP via 2Factor.in
    import requests as req
    import os
    api_key = os.environ.get("TWOFACTOR_API_KEY", "")
    if api_key:
        try:
            url = f"https://2factor.in/API/V1/{api_key}/SMS/+91{phone_number}/{otp_code}"
            resp = req.get(url, timeout=10)
            result = resp.json()
        except Exception as e:
            print(f"[Login OTP] SMS error: {e}")
    return Response({'message': 'OTP sent successfully'}, status=200)

@api_view(['POST'])
@permission_classes([AllowAny])
def verify_login_otp(request):
    """Verify regular or explicitly configured Google Play reviewer OTP."""
    import hashlib
    import re
    from django.core.cache import cache
    from django.db import connection, transaction
    from .play_review_otp import is_review_account, verify_review_otp
    from .models import PasswordResetOTP

    phone_number = str(request.data.get('phone_number') or '').strip()
    otp_code = str(request.data.get('otp') or '').strip()

    if not re.fullmatch(r'[0-9]{10}', phone_number):
        return Response({'error': 'Enter a valid phone number'}, status=400)

    if not re.fullmatch(r'[0-9]{6}', otp_code):
        return Response({'error': 'Enter a valid 6-digit OTP'}, status=400)

    # A stable, non-sensitive cache key per phone number.
    digest = hashlib.sha256(phone_number.encode()).hexdigest()
    cache_key = 'login_otp_failures_' + digest
    lock_id = int.from_bytes(
        hashlib.sha256(('otp-lock:' + phone_number).encode()).digest()[:8],
        'big',
        signed=True,
    )

    with transaction.atomic():
        # Serialize attempts for this account across PostgreSQL workers.
        if connection.vendor == 'postgresql':
            with connection.cursor() as cursor:
                cursor.execute('SELECT pg_advisory_xact_lock(%s)', [lock_id])

        failures = cache.get(cache_key, 0)
        if failures >= 5:
            return Response(
                {'error': 'Too many attempts. Try again in 15 minutes.'},
                status=429,
            )

        try:
            user = User.objects.get(phone_number=phone_number)
        except User.DoesNotExist:
            return Response(
                {'error': 'Invalid phone number or OTP'},
                status=400,
            )

        if not user.is_active:
            return Response({'error': 'This account is deactivated'}, status=403)

        if is_account_deletion_processing(user):
            return Response(
                {'error': 'This account has a deletion request and cannot log in.'},
                status=403,
            )

        valid = False
        otp_record = None

        if is_review_account(phone_number):
            # Administrative accounts cannot use reviewer credentials.
            if not user.is_staff and not user.is_admin:
                valid = verify_review_otp(phone_number, otp_code)
        else:
            otp_record = (
                PasswordResetOTP.objects.filter(
                    user=user,
                    otp=otp_code,
                    is_used=False,
                )
                .order_by('-created_at')
                .first()
            )
            valid = otp_record is not None and otp_record.is_valid()

        if not valid:
            if failures == 0:
                cache.set(cache_key, 1, timeout=900)
            else:
                cache.incr(cache_key)
            return Response(
                {'error': 'Invalid or expired OTP'},
                status=400,
            )

        if otp_record is not None:
            otp_record.is_used = True
            otp_record.save(update_fields=['is_used'])

        cache.delete(cache_key)
        tokens = get_tokens_for_user(user)

        return Response({
            'message': 'Login successful',
            'user': UserSerializer(user).data,
            'tokens': tokens,
        }, status=200)

class LoginView(APIView):
    permission_classes = [AllowAny]
    def post(self, request):
        from users.ratelimit import blocked, clear, client_ip, hit
        phone_number = request.data.get('phone_number')
        password     = request.data.get('password')
        phone_key, ip_key = f'pwlogin:phone:{phone_number}', f'pwlogin:ip:{client_ip(request)}'
        if blocked(phone_key, 5) or blocked(ip_key, 30):
            return Response({'error': 'Too many attempts. Try again in 15 minutes.'},
                            status=status.HTTP_429_TOO_MANY_REQUESTS)
        user         = authenticate(request, phone_number=phone_number, password=password)
        if not user:
            hit(phone_key)
            hit(ip_key)
        else:
            clear(phone_key)
        if user:
            if is_account_deletion_processing(user):
                return Response(
                    {'error': 'This account has a deletion request and cannot log in.'},
                    status=status.HTTP_403_FORBIDDEN,
                )

            tokens = get_tokens_for_user(user)
            return Response({
                'message': 'Login successful',
                'user':    UserSerializer(user).data,
                'tokens':  tokens
            }, status=status.HTTP_200_OK)
        return Response(
            {'error': 'Invalid phone number or password'},
            status=status.HTTP_401_UNAUTHORIZED
        )


class ProfileView(APIView):
    permission_classes = [IsAuthenticated]
    def get(self, request):
        if request.user is None or not request.user.is_authenticated:
            return Response({'error': 'Not authenticated'}, status=401)
        return Response(UserSerializer(request.user).data)

    def patch(self, request):
        if request.user is None or not request.user.is_authenticated:
            return Response({'error': 'Not authenticated'}, status=401)
        user           = request.user
        user.full_name = request.data.get('full_name', user.full_name)
        user.email     = request.data.get('email', user.email)
        user.town      = request.data.get('town', user.town)
        user.save()
        return Response({
            'message': 'Profile updated successfully',
            'user':    UserSerializer(user).data,
        })


# ─── PROFILE PHOTO UPLOAD ─────────────────────────────────────────────────────

class UploadProfilePhotoView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if 'photo' not in request.FILES:
            return Response({'error': 'No photo provided'}, status=400)

        user  = request.user
        photo = request.FILES['photo']

        allowed_types = ['image/jpeg', 'image/jpg', 'image/png', 'image/webp']
        if photo.content_type not in allowed_types:
            return Response({'error': 'Only JPEG, PNG and WEBP images allowed'}, status=400)

        if photo.size > 5 * 1024 * 1024:
            return Response({'error': 'Image size must be under 5MB'}, status=400)

        if user.profile_photo:
            try:
                import os
                if os.path.isfile(user.profile_photo.path):
                    os.remove(user.profile_photo.path)
            except Exception:
                pass

        user.profile_photo = photo
        user.save()

        photo_url = request.build_absolute_uri(user.profile_photo.url)

        return Response({
            'message':   'Profile photo updated successfully!',
            'photo_url': photo_url,
            'user':      UserSerializer(user).data,
        })

    def delete(self, request):
        user = request.user
        if user.profile_photo:
            try:
                import os
                if os.path.isfile(user.profile_photo.path):
                    os.remove(user.profile_photo.path)
            except Exception:
                pass
            user.profile_photo = None
            user.save()
            return Response({'message': 'Profile photo removed'})
        return Response({'message': 'No photo to remove'})


# ─── ADDRESS VIEWS ────────────────────────────────────────────────────────────

def _point(data):
    """({latitude, longitude, location_source, location_saved_at} or {}, error). The buyer picked it on the map."""
    lat, lng = data.get('latitude'), data.get('longitude')
    if lat in (None, '') and lng in (None, ''):
        return {}, None
    try:
        lat, lng = float(lat), float(lng)
    except (TypeError, ValueError):
        return {}, 'This location is not valid.'
    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return {}, 'This location is not valid.'
    from django.utils import timezone
    return {'latitude': lat, 'longitude': lng, 'location_source': 'map', 'location_saved_at': timezone.now()}, None


class AddressListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        addresses = Address.objects.filter(user=request.user).order_by('-is_default', '-created_at')
        data = [{
            'id':           str(a.id),
            'label':        a.label,
            'full_address': a.full_address,
            'town':         a.town,
            'pincode':      a.pincode or '',
            'is_default':   a.is_default,
            # The exact point (31 Dec 2026): the app uses it instead of looking the text up again.
            'latitude':     a.latitude,
            'longitude':    a.longitude,
            'location_source': a.location_source,
        } for a in addresses]
        return Response(data)

    def post(self, request):
        label        = request.data.get('label', 'Home')
        full_address = request.data.get('full_address', '').strip()
        town         = request.data.get('town', '').strip()
        pincode      = request.data.get('pincode', '')
        is_default   = request.data.get('is_default', False)

        if not full_address:
            return Response({'error': 'Address is required'}, status=400)
        if not town:
            return Response({'error': 'Town is required'}, status=400)

        if not Address.objects.filter(user=request.user).exists():
            is_default = True
        point, problem = _point(request.data)
        if problem:
            return Response({'error': problem}, status=400)

        address = Address.objects.create(
            user=request.user,
            label=label,
            full_address=full_address,
            town=town,
            pincode=pincode,
            is_default=is_default,
            **point,
        )
        return Response({
            'message': 'Address added successfully',
            'address': {
                'id':           str(address.id),
                'label':        address.label,
                'full_address': address.full_address,
                'town':         address.town,
                'pincode':      address.pincode or '',
                'is_default':   address.is_default,
                'latitude':     address.latitude,
                'longitude':    address.longitude,
                'location_source': address.location_source,
            }
        }, status=201)


class AddressDetailView(APIView):
    permission_classes = [IsAuthenticated]

    def patch(self, request, address_id):
        try:
            address = Address.objects.get(id=address_id, user=request.user)
        except Address.DoesNotExist:
            return Response({'error': 'Address not found'}, status=404)

        address.label        = request.data.get('label', address.label)
        address.full_address = request.data.get('full_address', address.full_address)
        address.town         = request.data.get('town', address.town)
        address.pincode      = request.data.get('pincode', address.pincode)
        address.is_default   = request.data.get('is_default', address.is_default)
        point, problem = _point(request.data)
        if problem:
            return Response({'error': problem}, status=400)
        for k, v in point.items():
            setattr(address, k, v)
        address.save()
        return Response({'message': 'Address updated successfully'})

    def delete(self, request, address_id):
        try:
            address = Address.objects.get(id=address_id, user=request.user)
            address.delete()
            remaining = Address.objects.filter(user=request.user).first()
            if remaining:
                remaining.is_default = True
                remaining.save()
            return Response({'message': 'Address deleted'})
        except Address.DoesNotExist:
            return Response({'error': 'Address not found'}, status=404)


class SetDefaultAddressView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, address_id):
        try:
            address            = Address.objects.get(id=address_id, user=request.user)
            address.is_default = True
            address.save()
            return Response({'message': 'Default address updated'})
        except Address.DoesNotExist:
            return Response({'error': 'Address not found'}, status=404)


# ─── FORGOT PASSWORD ──────────────────────────────────────────────────────────

class ForgotPasswordView(APIView):
    permission_classes = [AllowAny]
    def post(self, request):
        from users.ratelimit import blocked, client_ip, hit
        phone_number = request.data.get('phone_number', '').strip()

        if not phone_number:
            return Response(
                {'error': 'Phone number is required'},
                status=status.HTTP_400_BAD_REQUEST
            )
        # At most 3 reset SMS per number and 10 per network in 15 minutes.
        phone_key, ip_key = f'pwreset:send:{phone_number}', f'pwreset:send-ip:{client_ip(request)}'
        if blocked(phone_key, 3) or blocked(ip_key, 10):
            return Response({'error': 'Too many OTP requests. Try again in 15 minutes.'},
                            status=status.HTTP_429_TOO_MANY_REQUESTS)
        hit(phone_key)
        hit(ip_key)

        # Check if user exists
        try:
            user = User.objects.get(phone_number=phone_number)
        except User.DoesNotExist:
            return Response(
                {'error': 'No account found with this phone number'},
                status=status.HTTP_404_NOT_FOUND
            )

        # Delete any existing unused OTPs for this user
        PasswordResetOTP.objects.filter(user=user, is_used=False).delete()

        # Generate new OTP
        otp_code = PasswordResetOTP.generate_otp()

        # Save OTP to database
        from django.utils import timezone
        from datetime import timedelta
        PasswordResetOTP.objects.create(
            user=user,
            otp=otp_code,
            expires_at=timezone.now() + timedelta(minutes=30),
        )

        # Send OTP via 2Factor.in (SMS only)
        import requests as req
        import os
        api_key = os.environ.get("TWOFACTOR_API_KEY", "")
        sms_sent = False
        if api_key:
            try:
                url = f"https://2factor.in/API/V1/{api_key}/SMS/+91{phone_number}/AUTOGEN/OTP1"
                resp = req.get(url, timeout=10)
                result = resp.json()
                sms_sent = result.get("Status") == "Success"
                print(f"[SMS] 2Factor: {result}")
            except Exception as e:
                print(f"[SMS] Error: {e}")
        return Response({
            "message": "OTP sent successfully",
            "phone_number": phone_number,
        }, status=status.HTTP_200_OK)


# ─── RESET PASSWORD ───────────────────────────────────────────────────────────

class ResetPasswordView(APIView):
    permission_classes = [AllowAny]
    def post(self, request):
        phone_number = request.data.get('phone_number', '').strip()
        otp_code     = request.data.get('otp', '').strip()
        new_password = request.data.get('new_password', '').strip()

        # Validate fields
        if not phone_number:
            return Response({'error': 'Phone number is required'}, status=400)
        if not otp_code:
            return Response({'error': 'OTP is required'}, status=400)
        if not new_password or len(new_password) < 6:
            return Response({'error': 'Password must be at least 6 characters'}, status=400)

        # Check user exists
        try:
            user = User.objects.get(phone_number=phone_number)
        except User.DoesNotExist:
            return Response(
                {'error': 'No account found with this phone number'},
                status=404
            )

        # 5 wrong OTPs cancel the OTP and lock the number for 15 minutes.
        from users.ratelimit import blocked, hit
        fail_key = f'pwreset:fail:{phone_number}'
        if blocked(fail_key, 5):
            PasswordResetOTP.objects.filter(user=user, is_used=False).update(is_used=True)
            return Response({'error': 'Too many wrong OTPs. Request a new OTP after 15 minutes.'}, status=429)

        # Check OTP exists and is valid
        try:
            otp_record = PasswordResetOTP.objects.filter(
                user=user,
                otp=otp_code,
                is_used=False
            ).latest('created_at')
        except PasswordResetOTP.DoesNotExist:
            hit(fail_key)
            return Response(
                {'error': 'Invalid OTP. Please request a new one.'},
                status=400
            )

        # Check OTP is not expired
        if not otp_record.is_valid():
            return Response(
                {'error': 'OTP has expired. Please request a new one.'},
                status=400
            )

        # Reset password
        user.set_password(new_password)
        user.save()

        # Mark OTP as used
        otp_record.is_used = True
        otp_record.save()

        print(f"\n[DEV] Password reset successful for {phone_number}\n")

        return Response({
            'message': 'Password reset successful. Please login with your new password.'
        }, status=status.HTTP_200_OK)

from rest_framework.decorators import api_view, permission_classes

@api_view(['POST'])
@permission_classes([IsAuthenticated])
def delete_account_request(request):
    """Submit an authenticated account deletion request without deactivation."""

    from .deletion.service import create_deletion_request

    try:
        result = create_deletion_request(request.user)
    except ValueError as exc:
        return Response(
            {"error": str(exc)},
            status=status.HTTP_400_BAD_REQUEST,
        )

    deletion_request = result["request"]
    assessment = result["assessment"]

    return Response(
        {
            "message": (
                "Account deletion request submitted successfully."
                if result["created"]
                else "An active deletion request already exists."
            ),
            "request_id": str(deletion_request.id),
            "request_status": deletion_request.status,
            "created": result["created"],
            "account_type": assessment.account_type,
            "can_proceed": assessment.can_proceed,
            "blockers": assessment.blockers,
            "retained_records": assessment.retained_records,
            "personal_data_categories": assessment.personal_data_categories,
        },
        status=(
            status.HTTP_201_CREATED
            if result["created"]
            else status.HTTP_200_OK
        ),
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def deletion_status(request):
    """Return the authenticated user's latest deletion request."""

    deletion_request = AccountDeletionRequest.objects.filter(
        user=request.user
    ).first()

    if deletion_request is None:
        return Response(
            {"message": "No account deletion request found."},
            status=status.HTTP_404_NOT_FOUND,
        )

    return Response(
        {
            "request_id": str(deletion_request.id),
            "account_type": deletion_request.account_type,
            "status": deletion_request.status,
            "retention_summary": deletion_request.retention_summary,
            "failure_reason": deletion_request.failure_reason,
            "requested_at": deletion_request.requested_at.isoformat(),
            "updated_at": deletion_request.updated_at.isoformat(),
            "completed_at": (
                deletion_request.completed_at.isoformat()
                if deletion_request.completed_at
                else None
            ),
        },
        status=status.HTTP_200_OK,
    )


class VerifyOTPView(APIView):
    permission_classes = [AllowAny]
    def post(self, request):
        phone_number = request.data.get('phone_number', '').strip()
        otp_code     = request.data.get('otp', '').strip()
        if not phone_number or not otp_code:
            return Response({'error': 'Phone number and OTP are required'}, status=400)
        try:
            user = User.objects.get(phone_number=phone_number)
        except User.DoesNotExist:
            return Response({'error': 'No account found with this phone number'}, status=404)
        from users.ratelimit import blocked, hit
        fail_key = f'pwreset:fail:{phone_number}'
        if blocked(fail_key, 5):
            PasswordResetOTP.objects.filter(user=user, is_used=False).update(is_used=True)
            return Response({'error': 'Too many wrong OTPs. Request a new OTP after 15 minutes.'}, status=429)
        try:
            otp_record = PasswordResetOTP.objects.filter(
                user=user, otp=otp_code, is_used=False
            ).latest('created_at')
        except PasswordResetOTP.DoesNotExist:
            hit(fail_key)
            return Response({'error': 'Invalid OTP. Please request a new one.'}, status=400)
        if not otp_record.is_valid():
            return Response({'error': 'OTP has expired. Please request a new one.'}, status=400)
        return Response({'message': 'OTP verified successfully', 'valid': True})


@api_view(['POST'])
@permission_classes([IsAuthenticated])
def save_push_token(request):
    """Save Expo push token for the logged-in user"""
    token = request.data.get('push_token', '').strip()
    if not token:
        return Response({'error': 'push_token is required'}, status=400)
    from django.db import transaction
    from orders.models import Notification, PushNotificationJob
    from orders.push_service import queue_push_notification

    with transaction.atomic():
        user = type(request.user).objects.select_for_update().get(
            pk=request.user.pk
        )
        user.fcm_token = token
        user.has_order_sound = request.data.get('order_sound') is True
        user.save(update_fields=['fcm_token', 'has_order_sound'])

        welcome = Notification.objects.filter(
            user=user,
            type='welcome',
        ).order_by('created_at').first()

        if welcome and not PushNotificationJob.objects.filter(
            notification=welcome,
            payload__type='welcome',
        ).exists():
            queue_push_notification(
                user=user,
                title=welcome.title,
                message=welcome.message,
                notification=welcome,
                payload={'type': 'welcome'},
            )

    return Response({'message': 'Push token saved successfully'})
