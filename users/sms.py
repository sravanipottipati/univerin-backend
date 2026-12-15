"""One place to send an OTP by SMS (2Factor.in)."""
import os

import requests


def send_otp_sms(phone_number, code):
    """True only when 2Factor says the SMS was accepted."""
    key = os.environ.get('TWOFACTOR_API_KEY', '')
    if not key or not phone_number:
        return False
    try:
        r = requests.get(f'https://2factor.in/API/V1/{key}/SMS/+91{phone_number}/{code}', timeout=10)
        return r.json().get('Status') == 'Success'
    except (requests.RequestException, ValueError):
        print('[OTP SMS] could not be sent')   # never log the URL: it holds the key and the code
        return False
