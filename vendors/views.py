import json
from django.db.models import Q, prefetch_related_objects
from django.conf import settings

def auto_geocode(address, town):
    """Convert address to GPS coordinates using Google Geocoding API"""
    import requests
    from django.conf import settings
    if not settings.GOOGLE_MAPS_API_KEY:
        return None, None
    try:
        query = f"{address}, {town}, India"
        from urllib.parse import quote
        url = f"https://maps.googleapis.com/maps/api/geocode/json?address={quote(query)}&key={settings.GOOGLE_MAPS_API_KEY}"
        res = requests.get(url, timeout=5)
        data = res.json()
        if data['status'] == 'OK':
            loc = data['results'][0]['geometry']['location']
            return loc['lat'], loc['lng']
    except Exception as e:
        print(f"Geocoding error: {e}")
    return None, None

from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated, AllowAny
from .models import Vendor, Product, Wishlist
from .serializers import (VendorSerializer, VendorOwnerSerializer, VendorRegisterSerializer,
                          ProductSerializer, AddProductSerializer)
import math


class VendorRegisterView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        if hasattr(request.user, 'vendor'):
            return Response(
                {'error': 'You already have a shop registered'},
                status=status.HTTP_400_BAD_REQUEST
            )
        if request.user.user_type != 'vendor':
            return Response(
                {'error': 'Only vendor accounts can register a shop'},
                status=status.HTTP_403_FORBIDDEN
            )
        serializer = VendorRegisterSerializer(
            data=request.data,
            context={'request': request}
        )
        if serializer.is_valid():
            vendor = serializer.save()
            return Response({
                'message': 'Shop registered successfully!',
                'vendor':  VendorOwnerSerializer(vendor, context={'request': request}).data
            }, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


# ─── NEARBY SHOPS — WITH BUYER RADIUS + VENDOR DELIVERY RADIUS ───────────────
class NearbyShopsView(APIView):
    permission_classes = [AllowAny]

    def get(self, request):
        town      = request.query_params.get('town', '')
        category  = request.query_params.get('category', '')
        buyer_lat = request.query_params.get('lat', None)
        buyer_lng = request.query_params.get('lng', None)

        # ── Buyer search radius — default 10 km, max 50 km ───────────────────
        try:
            buyer_radius = float(request.query_params.get('radius', 10.0))
            if buyer_radius > 50: buyer_radius = 50.0
            if buyer_radius < 1:  buyer_radius = 1.0
        except (ValueError, TypeError):
            buyer_radius = 10.0

        shops = Vendor.objects.filter(status='approved', is_visible=True)
        # Swiggy style — if GPS available, skip town filter
        has_gps = request.query_params.get('lat') and request.query_params.get('lng')
        if town and not has_gps:
            from adminpanel.towns import canonical_town
            shops = shops.filter(town__icontains=canonical_town(town))
        if category:
            # Main category or one of the shop's extra categories (12 Dec 2026).
            shops = shops.filter(Q(category=category) | Q(extra_categories__icontains=f'"{category}"'))

        shops = list(shops)

        if buyer_lat and buyer_lng:
            try:
                blat = float(buyer_lat)
                blng = float(buyer_lng)

                TOWN_COORDS = {
                    'nellore': (14.4426, 79.9865),
                    'tirupati': (13.6288, 79.4192),
                    'hyderabad': (17.3850, 78.4867),
                    'warangal': (17.9784, 79.5941),
                    'vizag': (17.6868, 83.2185),
                    'guntur': (16.3067, 80.4365),
                    'kadapa': (14.4674, 78.8241),
                }
                def get_distance(v):
                    vlat = v.latitude
                    vlng = v.longitude
                    if not vlat or not vlng:
                        # Use town coordinates as fallback
                        town_key = (v.town or '').lower().strip()
                        if town_key in TOWN_COORDS:
                            vlat, vlng = TOWN_COORDS[town_key]
                        else:
                            return 999.0  # far away
                    if not vlat or not vlng:
                        return 999.0
                    R    = 6371
                    dlat = math.radians(vlat - blat)
                    dlon = math.radians(vlng - blng)
                    a    = (math.sin(dlat/2)**2 +
                            math.cos(math.radians(blat)) *
                            math.cos(math.radians(vlat)) *
                            math.sin(dlon/2)**2)
                    return round(R * 2 * math.atan2(math.sqrt(a), math.sqrt(1-a)), 1)

                filtered = []
                far_on = getattr(settings, 'DELIVERY_UP_TO_10KM', False)
                for s in shops:
                    dist = get_distance(s)

                    # Condition 1 — Shop within buyer's search radius
                    within_buyer_radius = dist <= buyer_radius

                    # Condition 2 — Buyer within vendor's delivery radius
                    vendor_delivery_radius = s.delivery_radius if s.delivery_radius is not None else 5.0
                    if far_on:      # founder, 31 Dec 2026: every shop is seen up to 10 km away
                        vendor_delivery_radius = max(vendor_delivery_radius, 10.0)
                    within_vendor_radius   = dist <= vendor_delivery_radius

                    # Show shop if within BOTH buyer radius AND vendor delivery radius
                    if within_buyer_radius and within_vendor_radius:
                        s._distance = dist
                        filtered.append(s)

                # Sort by distance — nearest first
                filtered.sort(key=lambda s: s._distance)
                shops = filtered

            except (ValueError, TypeError):
                pass

        # Menus are the same for every buyer: built once and kept ready (vendors/menu_cache.py, 30 Dec 2026).
        from .menu_cache import menus
        from .serializers import NearbyVendorSerializer, ProductSerializer

        def build(missing):
            # Each shop's products and sizes come in 2 queries in total, not one query per product.
            prefetch_related_objects(missing, 'products__variants')
            return {v.pk: [dict(p) for p in ProductSerializer(v.products.all(), many=True, context={'request': request}).data]
                    for v in missing}

        menu = menus(shops, build)
        data = NearbyVendorSerializer(shops, many=True, context={'request': request}).data
        # ?lite=1 (app 1.0.10, founder 30 Dec 2026): restaurant cards only, no menus; the shop page loads its own menu.
        lite = request.query_params.get('lite') in ('1', 'true')
        from .menu_cache import card_facts
        for v, row in zip(shops, data):
            if lite:
                row.update(card_facts(menu[v.pk], row.get('category')))
            else:
                row['products'] = menu[v.pk]
        return Response({
            'count':        len(shops),
            'buyer_radius': buyer_radius,
            'shops':        data
        })


class ShopDetailView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, vendor_id):
        try:
            vendor     = Vendor.objects.get(id=vendor_id, status='approved', is_visible=True)
            # Products and their sizes in 2 queries, not 1 per product.
            prefetch_related_objects([vendor], 'products__variants')
            serializer = VendorSerializer(vendor, context={'request': request})
            data = serializer.data
            from billing.choice import Pricer
            pricer = Pricer(request.user)
            if data.get('products'):
                data['products'] = [pricer.product(vendor, dict(p)) for p in data['products']]
            return Response(data)
        except Vendor.DoesNotExist:
            return Response(
                {'error': 'Shop not found'},
                status=status.HTTP_404_NOT_FOUND
            )


class AddProductView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        try:
            vendor = request.user.vendor
        except Exception:
            return Response(
                {'error': 'You do not have a shop yet'},
                status=status.HTTP_400_BAD_REQUEST
            )
        serializer = AddProductSerializer(data=request.data)
        if serializer.is_valid():
            product = serializer.save(vendor=vendor)
            return Response({
                'message': 'Product added successfully',
                'product': ProductSerializer(product).data
            }, status=status.HTTP_201_CREATED)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class ShopProductsView(APIView):
    permission_classes = [AllowAny]

    def get(self, request, vendor_id):
        try:
            vendor   = Vendor.objects.get(id=vendor_id, status='approved', is_visible=True)
            products = list(Product.objects.filter(vendor=vendor).prefetch_related('variants'))
            serializer = ProductSerializer(products, many=True)
            from billing.choice import Pricer
            pricer = Pricer(request.user)      # buyers see Model A prices; the owner sees their own
            return Response({
                'shop':     vendor.shop_name,
                'count':    len(products),
                'products': [pricer.product(vendor, dict(p)) for p in serializer.data]
            })
        except Vendor.DoesNotExist:
            return Response(
                {'error': 'Shop not found'},
                status=status.HTTP_404_NOT_FOUND
            )


class MyShopView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            vendor     = request.user.vendor
            serializer = VendorOwnerSerializer(vendor, context={'request': request})
            return Response(serializer.data)
        except Exception:
            return Response(
                {'error': 'You do not have a shop yet'},
                status=status.HTTP_404_NOT_FOUND
            )

    def patch(self, request):
        try:
            vendor = request.user.vendor
        except Exception:
            return Response({'error': 'You do not have a shop yet'}, status=404)
        # Phase 9: category and minimum order are set by UNIVERIN (the app shows them locked).
        allowed_fields = ['shop_name', 'address', 'town', 'state', 'gstin', 'pan', 'fssai_number', 'phone_number', 'description', 'delivery_radius', 'latitude', 'longitude', 'bank_account_name', 'bank_account_number', 'bank_ifsc_code', 'bank_name', 'opening_time', 'closing_time', 'weekly_off']
        bank_fields = ('bank_account_name', 'bank_account_number', 'bank_ifsc_code', 'bank_name')
        bank_before = tuple((getattr(vendor, f) or '') for f in bank_fields)
        for field in allowed_fields:
            if field in request.data:
                setattr(vendor, field, request.data[field])
        bank_changed = any(bank_before) and tuple((getattr(vendor, f) or '') for f in bank_fields) != bank_before
        # Delivery time in minutes. (The old app sends 'delivery_time' text that was never
        # saved and always reads "30 mins", so it is ignored on purpose.)
        if 'pickup_code_required' in request.data:          # 31 Dec 2026: the restaurant chooses
            vendor.pickup_code_required = request.data['pickup_code_required'] in (True, 'true', '1', 1)
        if 'estimated_delivery_time' in request.data:
            try:
                minutes = int(request.data['estimated_delivery_time'])
            except (TypeError, ValueError):
                minutes = 0
            if not 1 <= minutes <= 180:
                return Response({'error': 'Delivery time must be 1 to 180 minutes.'}, status=400)
            vendor.estimated_delivery_time = minutes
        owner_name = None
        if 'owner_name' in request.data:
            owner_name = str(request.data['owner_name'] or '').strip()
            if not owner_name or len(owner_name) > request.user._meta.get_field('full_name').max_length:
                return Response({'error': 'Enter the owner name.'}, status=400)
        # Timings must be real times (they now decide when the shop takes orders).
        from .hours import clean_breaks, parse
        for f in ('opening_time', 'closing_time'):
            if f in request.data and request.data[f] and not parse(request.data[f]):
                return Response({'error': 'Use a time like 9:00 AM.'}, status=400)
        if 'breaks' in request.data:
            raw = request.data.get('breaks')
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw or '[]')
                except ValueError:
                    return Response({'error': 'Breaks are not valid.'}, status=400)
            breaks, err = clean_breaks(raw, vendor.opening_time, vendor.closing_time)
            if err:
                return Response({'error': err}, status=400)
            vendor.breaks = breaks
        if 'extra_categories' in request.data:
            raw = request.data.get('extra_categories')
            if isinstance(raw, str):
                try:
                    raw = json.loads(raw or '[]')
                except ValueError:
                    raw = None
            allowed = {'restaurant', 'bakery', 'cafe', 'juice_shop'}
            if not isinstance(raw, list) or any(c not in allowed for c in raw):
                return Response({'error': 'Choose categories from the list.'}, status=400)
            vendor.extra_categories = sorted({c for c in raw if c != vendor.category})
        elif 'category' in request.data and vendor.category in (vendor.extra_categories or []):
            vendor.extra_categories = [c for c in vendor.extra_categories if c != vendor.category]
        if 'banner_image' in request.FILES:
            vendor.banner_image = request.FILES['banner_image']
        # FSSAI certificate photo. The old signup screen asked for it but never
        # sent it (fixed 7 Dec 2026), so sellers can upload it here.
        if 'fssai_certificate' in request.FILES:
            cert = request.FILES['fssai_certificate']
            if not (cert.content_type or '').startswith('image/'):
                return Response({'error': 'Please upload a photo (JPG or PNG) of the FSSAI certificate.'}, status=400)
            if cert.size > 8 * 1024 * 1024:
                return Response({'error': 'The photo is too large. Please use one under 8 MB.'}, status=400)
            vendor.fssai_certificate = cert
        # Auto-geocode if no GPS provided
        if not vendor.latitude or not vendor.longitude:
            addr = vendor.address or ''
            town = vendor.town or ''
            if addr or town:
                lat, lng = auto_geocode(addr, town)
                if lat and lng:
                    vendor.latitude = lat
                    vendor.longitude = lng
        if bank_changed:
            from django.utils import timezone as tz
            vendor.bank_changed_at = tz.now()
        vendor.save()
        if owner_name and owner_name != request.user.full_name:
            request.user.full_name = owner_name
            request.user.save(update_fields=['full_name'])
        if bank_changed:
            from orders.views import create_notification
            create_notification(user=request.user, notif_type='settlement', title='Bank details changed',
                                message='Your shop bank details were changed just now. If this was not you, contact UNIVERIN support at once.')
        return Response({
            'message': 'Shop updated successfully',
            'vendor': VendorOwnerSerializer(vendor, context={'request': request}).data
        })


class ToggleShopView(APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        try:
            vendor         = Vendor.objects.get(user=request.user)
            vendor.is_open = not vendor.is_open
            vendor.save()
            return Response({
                'is_open': vendor.is_open,
                'message': 'Shop is now Open!' if vendor.is_open else 'Shop is now Closed!'
            })
        except Vendor.DoesNotExist:
            return Response({'error': 'Vendor not found'}, status=404)


class EditProductView(APIView):
    permission_classes = [IsAuthenticated]

    def patch(self, request, product_id):
        try:
            product = Product.objects.get(id=product_id, vendor=request.user.vendor)
        except Product.DoesNotExist:
            return Response({'error': 'Product not found'}, status=404)
        serializer = AddProductSerializer(product, data=request.data, partial=True)
        if serializer.is_valid():
            serializer.save()
            # Update base price to lowest variant price if variants exist
            min_price = ProductVariant.objects.filter(product=product).order_by('price').values_list('price', flat=True).first()
            if min_price:
                Product.objects.filter(id=product.id).update(price=min_price)
                product.refresh_from_db()
            return Response({
                'message': 'Product updated',
                'product': ProductSerializer(product).data
            })
        return Response(serializer.errors, status=400)

    def delete(self, request, product_id):
        try:
            product = Product.objects.get(id=product_id, vendor=request.user.vendor)
            product.delete()
            return Response({'message': 'Product deleted'})
        except Product.DoesNotExist:
            return Response({'error': 'Product not found'}, status=404)


# ─── SEARCH WITH FILTERS + SORT ───────────────────────────────────────────────
class SearchView(APIView):
    permission_classes = [AllowAny]

    # Launch speed (31 Dec 2026): the same search gives every buyer the same answer, so it is kept ready for
    # SEARCH_SECONDS. Sellers always get a fresh answer (they can see their own shop's prices).
    SEARCH_SECONDS = 60

    def get(self, request):
        import hashlib
        from django.core.cache import caches
        from billing.config import billing_v2_enabled
        from .smart_search import enabled_for
        user = request.user
        key = None
        if getattr(user, 'user_type', '') != 'vendor':
            raw = '&'.join(f'{k}={v}' for k, v in sorted(request.query_params.items()))
            raw = f'{raw}|{billing_v2_enabled(user if getattr(user, "is_authenticated", False) else None)}|{enabled_for(user)}'
            key = 'search:' + hashlib.md5(raw.lower().encode()).hexdigest()
            try:
                hit = caches['menus'].get(key)
            except Exception:  # noqa: BLE001
                hit = None
            if hit is not None:
                return Response(hit)
        r = self._search(request)
        if key and getattr(r, 'status_code', 500) == 200:
            try:
                caches['menus'].set(key, r.data, self.SEARCH_SECONDS)
            except Exception:  # noqa: BLE001
                pass
        return r

    def _search(self, request):
        q         = request.query_params.get('q', '').strip()
        town      = request.query_params.get('town', '').strip()
        min_price = request.query_params.get('min_price', None)
        max_price = request.query_params.get('max_price', None)
        sort_by   = request.query_params.get('sort_by', 'relevant')
        buyer_lat = request.query_params.get('lat', None)
        buyer_lng = request.query_params.get('lng', None)
        radius    = request.query_params.get('radius', 20)

        if not q:
            return Response({'shops': [], 'products': []})

        nearby_ids = None
        if buyer_lat and buyer_lng:
            try:
                blat = float(buyer_lat)
                blng = float(buyer_lng)
                r = float(radius)
                nearby_ids = []
                for v in Vendor.objects.filter(status='approved', is_visible=True):
                    if v.latitude and v.longitude:
                        dlat = math.radians(v.latitude - blat)
                        dlon = math.radians(v.longitude - blng)
                        a = math.sin(dlat/2)**2 + math.cos(math.radians(blat)) * math.cos(math.radians(v.latitude)) * math.sin(dlon/2)**2
                        dist = 6371 * 2 * math.atan2(math.sqrt(a), math.sqrt(1-a))
                        if dist <= r:
                            nearby_ids.append(v.id)
            except (ValueError, TypeError):
                nearby_ids = None

        # ── Shops ──────────────────────────────────────────────────────────────
        shops = Vendor.objects.filter(status='approved', is_visible=True)
        if town:
            shops = shops.filter(town__icontains=town)
        from .smart_search import enabled_for, rank
        smart = enabled_for(request.user)
        if smart:
            # Smart search (25 Dec 2026): spelling mistakes and Telugu; exact names first.
            exact_ids = set(shops.filter(shop_name__icontains=q).values_list('id', flat=True))
            pool = list(shops.filter(id__in=nearby_ids) if nearby_ids is not None else shops)
            close = rank(q, [s for s in pool if s.id not in exact_ids], lambda s: (s.shop_name,), limit=20)
            shops = shops.filter(id__in=exact_ids | {s.id for s in close})
        else:
            shops = shops.filter(shop_name__icontains=q)
        if sort_by == 'rating':
            shops = shops.order_by('-rating')
        elif sort_by == 'name':
            shops = shops.order_by('shop_name')
        else:
            shops = shops.order_by('-rating')

        shops = list(shops)
        prefetch_related_objects(shops, 'products__variants')     # launch speed fix: 2 lookups, not 1 per shop
        shop_data = VendorSerializer(
            shops, many=True, context={'request': request}
        ).data

        # ── Products ───────────────────────────────────────────────────────────
        products = Product.objects.filter(is_available=True, vendor__is_visible=True, vendor__status='approved').select_related('vendor')
        if nearby_ids is not None:
            products = products.filter(vendor__id__in=nearby_ids)
        elif town:
            products = products.filter(vendor__town__icontains=town)
        # Match the item name and, for food shops, its menu section,
        # subcategory or cuisine (Home "Explore by Category").
        from django.db.models import Q
        exact = Q(name__icontains=q) | Q(category__icontains=q) | Q(subcategory__icontains=q) | Q(cuisine__icontains=q)
        smart_order = None
        if smart:
            exact_list = list(products.filter(exact).select_related('vendor').order_by('name')[:200])
            seen = {p.id for p in exact_list}
            pool = [p for p in products.select_related('vendor')[:3000] if p.id not in seen]
            close = rank(q, pool, lambda p: (p.name, p.category, p.subcategory, p.cuisine), limit=60)
            smart_order = exact_list + close
            products = products.filter(id__in=[p.id for p in smart_order])
        else:
            products = products.filter(exact)

        if min_price:
            try:
                products = products.filter(price__gte=float(min_price))
            except ValueError:
                pass
        if max_price:
            try:
                products = products.filter(price__lte=float(max_price))
            except ValueError:
                pass

        if sort_by == 'price_low':
            products = products.order_by('price')
        elif sort_by == 'price_high':
            products = products.order_by('-price')
        elif sort_by == 'rating':
            products = products.order_by('-vendor__rating')
        elif sort_by == 'name':
            products = products.order_by('name')
        else:
            products = products.order_by('name')

        from billing.choice import Pricer
        pricer = Pricer(request.user)
        product_data = []
        if smart_order is not None and sort_by in ('relevant', '', None):
            keep = set(products.values_list('id', flat=True))      # price filters still apply
            products = [p for p in smart_order if p.id in keep]   # exact matches first, then the closest spellings
        for p in products:
            product_data.append({
                'id':                    str(p.id),
                'name':                  p.name,
                'price':                 pricer.price(p.vendor, str(p.price)),
                'category':              p.category,
                # Veg mode on the website and app (25 Dec 2026)
                'food_type':             p.food_type or '',
                'is_veg':                p.is_veg,
                'description':           p.description or '',
                'image_url':             p.image.url if p.image else None,
                'shop_name':             p.vendor.shop_name,
                'shop_id':               str(p.vendor.id),
                'town':                  p.vendor.town,
                'rating':                str(p.vendor.rating),
                'estimated_delivery_time': p.vendor.estimated_delivery_time or 30,
            })

        return Response({'shops': shop_data, 'products': product_data})


# ─── WISHLIST ─────────────────────────────────────────────────────────────────
class WishlistView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        items = Wishlist.objects.filter(
            user=request.user,
            product__vendor__is_visible=True
        ).select_related('product__vendor')
        from billing.choice import Pricer
        pricer = Pricer(request.user)
        data = [{
            'id':           str(w.id),
            'product_id':   str(w.product.id),
            'name':         w.product.name,
            'price':        pricer.price(w.product.vendor, str(w.product.price)),
            'shop_name':    w.product.vendor.shop_name,
            'shop_id':      str(w.product.vendor.id),
            'town':         w.product.vendor.town,
            'is_available': w.product.is_available,
            'added_at':     w.created_at.isoformat(),
        } for w in items]
        return Response({'count': len(data), 'wishlist': data})

    def post(self, request):
        product_id = request.data.get('product_id')
        if not product_id:
            return Response({'error': 'product_id required'}, status=400)
        try:
            product = Product.objects.get(id=product_id, vendor__is_visible=True)
        except Product.DoesNotExist:
            return Response({'error': 'Product not found'}, status=404)

        wishlist, created = Wishlist.objects.get_or_create(
            user=request.user, product=product
        )
        if created:
            return Response({'message': 'Added to wishlist', 'wishlisted': True}, status=201)
        else:
            wishlist.delete()
            return Response({'message': 'Removed from wishlist', 'wishlisted': False})


# ─── PRODUCT VARIANT VIEWS ────────────────────────────────────────────────────
from .models import ProductVariant
from .serializers import AddVariantSerializer, ProductVariantSerializer

class ProductVariantView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, product_id):
        try:
            product  = Product.objects.get(id=product_id)
            if not product.vendor.is_visible and product.vendor.user_id != request.user.id:
                return Response({'error': 'Product not found'}, status=404)
            variants = ProductVariant.objects.filter(product=product, is_available=True)
            return Response({
                'product_id':   str(product.id),
                'product_name': product.name,
                'base_price':   str(product.price),
                'variants':     ProductVariantSerializer(variants, many=True).data
            })
        except Product.DoesNotExist:
            return Response({'error': 'Product not found'}, status=404)

    def post(self, request, product_id):
        try:
            product = Product.objects.get(id=product_id, vendor=request.user.vendor)
        except Product.DoesNotExist:
            return Response({'error': 'Product not found'}, status=404)
        serializer = AddVariantSerializer(data=request.data)
        if serializer.is_valid():
            variant = serializer.save(product=product)
            # Update product base price to lowest variant price
            min_price = ProductVariant.objects.filter(product=product).order_by('price').values_list('price', flat=True).first()
            if min_price:
                Product.objects.filter(id=product.id).update(price=min_price)
            return Response({
                'message': 'Variant added successfully',
                'variant': ProductVariantSerializer(variant).data
            }, status=201)
        return Response(serializer.errors, status=400)


class EditVariantView(APIView):
    permission_classes = [IsAuthenticated]

    def patch(self, request, variant_id):
        try:
            variant = ProductVariant.objects.get(
                id=variant_id, product__vendor=request.user.vendor
            )
        except ProductVariant.DoesNotExist:
            return Response({'error': 'Variant not found'}, status=404)
        serializer = AddVariantSerializer(variant, data=request.data, partial=True)
        if serializer.is_valid():
            serializer.save()
            # Update product base price to lowest variant price
            product = variant.product
            min_price = ProductVariant.objects.filter(product=product).order_by('price').values_list('price', flat=True).first()
            if min_price:
                Product.objects.filter(id=product.id).update(price=min_price)
            return Response({
                'message': 'Variant updated',
                'variant': ProductVariantSerializer(variant).data
            })
        return Response(serializer.errors, status=400)

    def delete(self, request, variant_id):
        try:
            variant = ProductVariant.objects.get(
                id=variant_id, product__vendor=request.user.vendor
            )
            variant.delete()
            return Response({'message': 'Variant deleted'})
        except ProductVariant.DoesNotExist:
            return Response({'error': 'Variant not found'}, status=404)

# ── Popular Products — for Home Screen ───────────────────────────────────────
class PopularProductsView(APIView):
    permission_classes = []
    def get(self, request):
        from orders.models import OrderItem
        from django.db.models import Count, Case, When, IntegerField
        from datetime import datetime, timedelta

        town     = request.query_params.get('town', '')
        category = request.query_params.get('category', '')
        buyer_lat = request.query_params.get('lat', None)
        buyer_lng = request.query_params.get('lng', None)
        buyer_radius = float(request.query_params.get('radius', 20.0))

        vendors = Vendor.objects.filter(status='approved', is_visible=True)
        if buyer_lat and buyer_lng:
            try:
                blat = float(buyer_lat)
                blng = float(buyer_lng)
                nearby_ids = []
                for v in vendors:
                    if v.latitude and v.longitude:
                        dlat = math.radians(v.latitude - blat)
                        dlon = math.radians(v.longitude - blng)
                        a = math.sin(dlat/2)**2 + math.cos(math.radians(blat)) * math.cos(math.radians(v.latitude)) * math.sin(dlon/2)**2
                        dist = 6371 * 2 * math.atan2(math.sqrt(a), math.sqrt(1-a))
                        if dist <= buyer_radius:
                            nearby_ids.append(v.id)
                vendors = vendors.filter(id__in=nearby_ids)
            except (ValueError, TypeError):
                if town:
                    vendors = vendors.filter(town__icontains=town)
        elif town:
            vendors = vendors.filter(town__icontains=town)
        if category:
            vendors = vendors.filter(Q(category=category) | Q(extra_categories__icontains=f'"{category}"'))

        last_30_days = datetime.now() - timedelta(days=30)
        popular_ids = list(OrderItem.objects.filter(
            order__vendor__in=vendors,
            order__created_at__gte=last_30_days,
            order__status='delivered',
        ).values('product_id').annotate(
            order_count=Count('id')
        ).order_by('-order_count').values_list('product_id', flat=True)[:20])

        products = []
        if popular_ids:
            preserved = Case(
                *[When(id=pk, then=pos) for pos, pk in enumerate(popular_ids)],
                output_field=IntegerField()
            )
            products = list(Product.objects.filter(
                id__in=popular_ids,
                vendor__in=vendors,
                is_available=True,
            ).select_related('vendor').order_by(preserved))

        if not products:
            products = list(Product.objects.filter(
                vendor__in=vendors,
                is_available=True,
            ).select_related('vendor').order_by('?')[:12])

        from billing.choice import Pricer
        pricer = Pricer(request.user)
        data = []
        for i, p in enumerate(products):
            data.append({
                'id':           str(p.id),
                'name':         p.name,
                'price':        pricer.price(p.vendor, str(p.price)),
                'mrp':          pricer.price(p.vendor, str(p.mrp)) if p.mrp else None,
                'category':     p.category,
                'image_url':    p.image.url if p.image else None,
                'vendor_id':    str(p.vendor.id),
                'shop_name':    p.vendor.shop_name,
                'is_available': p.is_available,
                'order_count':  i + 1,
            })
        return Response(data)


from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny

@api_view(['GET'])
@permission_classes([AllowAny])
def vendor_reviews(request, vendor_id):
    """List all reviews for a given vendor/shop"""
    from orders.models import Review
    try:
        vendor = Vendor.objects.get(id=vendor_id)
    except Vendor.DoesNotExist:
        return Response({'error': 'Shop not found'}, status=404)
    reviews = Review.objects.filter(vendor=vendor).select_related('buyer').order_by('-created_at')
    data = [{
        'id':         str(r.id),
        'buyer_name': r.buyer.full_name,
        'rating':     r.rating,
        'comment':    r.comment or '',
        'created_at': r.created_at.isoformat(),
    } for r in reviews]
    return Response({
        'count':        len(data),
        'average_rating': float(vendor.rating),
        'reviews':      data,
    })


class VendorInsightsView(APIView):
    """GET /api/vendors/insights/?days=7|30|90 for the signed-in restaurant owner."""
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from .insights import insights
        vendor = getattr(request.user, 'vendor', None)
        if vendor is None:
            return Response({'error': 'Only restaurant owners can see insights.'}, status=403)
        try:
            days = int(request.query_params.get('days', 30))
        except (TypeError, ValueError):
            days = 30
        return Response(insights(vendor, days))
