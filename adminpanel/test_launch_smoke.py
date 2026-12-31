"""Launch smoke check (29 Dec 2026): open every GET page of the API with all launch switches on,
as each kind of user, and fail if any page crashes (500). Found: restaurant page broke with the new billing."""
import re
import uuid
from decimal import Decimal as D

from django.test import TestCase, override_settings
from django.urls import URLPattern, URLResolver, get_resolver
from rest_framework.test import APIClient

from users.models import User
from vendors.models import Product, Vendor
from orders.models import Order
from .test_dashboard import signed_in

LAUNCH = dict(
    DEBUG=False, BILLING_V2_ENABLED=True, BUYER_REWARDS_ENABLED=True, BUYER_REWARDS_PART2_ENABLED=True,
    BUYER_REWARDS_PART3_ENABLED=True, WEB_ORDERING_ENABLED=True, SCHEDULED_ORDERS_ENABLED=True,
    MULTI_SHOP_CART_ENABLED=True, MULTI_DELIVERY_ENABLED=True, SMART_SEARCH_ENABLED=True, USUAL_ENABLED=True,
    DELAY_INFO_ENABLED=True, SHARE_TRACKING_ENABLED=True, AUTO_SETTLEMENTS_ENABLED=True, RIDER_REFERRAL_ENABLED=True,
    MONTHLY_REWARDS_ENABLED=False, DEPOSIT_ENABLED=True, FREE_DELIVERY_RIDER_PAY_ENABLED=False,
    RIDER_PAY_FOOD_SHARE_ONLY=True, PICKUP_CODE_REQUIRED=True, ROUGH_LOCATION_BLOCK=True,   # as in Railway, 31 Dec 2026
)
SKIP = ('admin/', 'payments/razorpay/webhook', 'export', 'download', 'csv', 'pdf', 'invoice', 'certificate', 'logout')


def walk(resolver, prefix=''):
    for p in resolver.url_patterns:
        route = prefix + str(p.pattern)
        if isinstance(p, URLResolver):
            yield from walk(p, route)
        elif isinstance(p, URLPattern):
            yield route, p


@override_settings(**LAUNCH)
class LaunchSmoke(TestCase):
    def setUp(self):
        self.buyer = User.objects.create(full_name='Buyer', phone_number='9000011111', user_type='buyer', town='Rajampet')
        self.owner = User.objects.create(full_name='Owner', phone_number='9000022222', user_type='vendor')
        self.rider = User.objects.create(full_name='Rider', phone_number='9000033333', user_type='delivery_partner', town='Rajampet')
        self.shop = Vendor.objects.create(user=self.owner, shop_name='Shop', category='restaurant', phone_number='9', address='x',
                                          town='Rajampet', status='approved', latitude=14.19, longitude=79.16)
        self.dish = Product.objects.create(vendor=self.shop, name='Meal', price=D('150'), gst_percentage=D('5'), category='Meals')
        self.order = Order.objects.create(buyer=self.buyer, vendor=self.shop, delivery_partner=self.rider, total_amount=150,
                                          delivery_address='x', status='delivered')
        self.ids = {'vendor': self.shop.id, 'shop': self.shop.id, 'restaurant': self.shop.id, 'buyer': self.buyer.id,
                    'user': self.buyer.id, 'order': self.order.id, 'partner': self.rider.id, 'rider': self.rider.id,
                    'product': self.dish.id, 'item': self.dish.id}

    def fill(self, route):
        def sub(m):
            conv, name = m.group(1) or 'str', m.group(2)
            for k, v in self.ids.items():
                if k in name:
                    return str(v)
            if conv == 'int':
                return '1'
            if conv == 'uuid':
                return str(uuid.uuid4())
            return 'x'
        return '/' + re.sub(r'<(?:(\w+):)?(\w+)>', sub, route).replace('^', '').replace('$', '')

    def clients(self):
        out = {}
        for name, u in (('buyer', self.buyer), ('seller', self.owner), ('rider', self.rider)):
            c = APIClient(); c.force_authenticate(u); out[name] = c
        out['guest'] = APIClient()
        out['super_admin'] = signed_in('super_admin', scope_all=True)
        return out

    def test_no_page_crashes(self):
        clients, crashed, seen = self.clients(), [], 0
        for route, p in walk(get_resolver()):
            if not route.startswith('api/') or any(s in route for s in SKIP) or '(?P' in route:
                continue
            url = self.fill(route)
            who = ['super_admin'] if 'admin-panel' in route else ['buyer', 'seller', 'rider', 'guest']
            for w in who:
                seen += 1
                try:
                    r = clients[w].get(url)
                    if r.status_code >= 500:
                        crashed.append(f'{w} GET {url} -> {r.status_code}')
                except Exception as e:  # noqa: BLE001
                    crashed.append(f'{w} GET {url} -> {type(e).__name__}: {str(e)[:120]}')
        print(f'\nSMOKE: {seen} page opens checked')
        self.assertEqual(crashed, [], '\n' + '\n'.join(crashed))
