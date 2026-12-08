"""Food category master API (Dec 2026).

Sellers' Add Food Item screen reads the lists from here, so the admin can
add, rename, hide, reorder or delete categories and subcategories in the app
and sellers see the change at once, with no code change or app update.
Products keep the category name as text, so editing the lists never changes
existing products.
"""
from django.db import IntegrityError
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from users.permissions import IsPlatformAdmin, is_platform_admin
from .models import FoodCategory, FoodSubcategory

TYPES = dict(FoodCategory.BUSINESS_TYPES)


def _clean_name(value):
    name = ' '.join(str(value or '').split())
    if not name:
        return None, 'Please enter a name.'
    if len(name) > 60:
        return None, 'Name is too long (max 60 letters).'
    return name, None


def _category_json(cat, include_hidden):
    subs = cat.subcategories.all()
    if not include_hidden:
        subs = [s for s in subs if s.is_active]
    return {
        'id': cat.id, 'name': cat.name, 'is_active': cat.is_active, 'sort_order': cat.sort_order,
        'subcategories': [{'id': s.id, 'name': s.name, 'is_active': s.is_active, 'sort_order': s.sort_order}
                          for s in subs],
    }


class FoodCategoryListView(APIView):
    """GET ?type=restaurant → that type's lists. Admins can add ?all=1 to see hidden ones."""
    permission_classes = [AllowAny]

    def get(self, request):
        include_hidden = request.query_params.get('all') == '1' and is_platform_admin(request.user)
        wanted = request.query_params.get('type')
        if wanted and wanted not in TYPES:
            return Response({'error': 'Unknown business type'}, status=400)
        qs = FoodCategory.objects.prefetch_related('subcategories')
        if not include_hidden:
            qs = qs.filter(is_active=True)
        if wanted:
            qs = qs.filter(business_type=wanted)
        out = {t: [] for t in ([wanted] if wanted else TYPES)}
        for cat in qs:
            out[cat.business_type].append(_category_json(cat, include_hidden))
        if wanted:
            return Response({'business_type': wanted, 'categories': out[wanted]})
        return Response({'types': out, 'labels': TYPES})


class AdminFoodCategoryView(APIView):
    permission_classes = [IsPlatformAdmin]

    def post(self, request, pk=None):
        business_type = request.data.get('business_type')
        if business_type not in TYPES:
            return Response({'error': 'Choose a business type.'}, status=400)
        name, err = _clean_name(request.data.get('name'))
        if err:
            return Response({'error': err}, status=400)
        if FoodCategory.objects.filter(business_type=business_type, name__iexact=name).exists():
            return Response({'error': f'"{name}" already exists.'}, status=400)
        last = FoodCategory.objects.filter(business_type=business_type).order_by('-sort_order').first()
        cat = FoodCategory.objects.create(business_type=business_type, name=name,
                                          sort_order=(last.sort_order + 1) if last else 0)
        return Response(_category_json(cat, True), status=status.HTTP_201_CREATED)

    def patch(self, request, pk=None):
        cat = FoodCategory.objects.filter(pk=pk).first()
        if not cat:
            return Response({'error': 'Category not found'}, status=404)
        if 'name' in request.data:
            name, err = _clean_name(request.data.get('name'))
            if err:
                return Response({'error': err}, status=400)
            if FoodCategory.objects.filter(business_type=cat.business_type, name__iexact=name).exclude(pk=pk).exists():
                return Response({'error': f'"{name}" already exists.'}, status=400)
            cat.name = name
        if 'is_active' in request.data:
            cat.is_active = str(request.data.get('is_active')).lower() in ('true', '1')
        if 'sort_order' in request.data:
            try:
                cat.sort_order = max(0, int(request.data.get('sort_order')))
            except (TypeError, ValueError):
                return Response({'error': 'Invalid order'}, status=400)
        try:
            cat.save()
        except IntegrityError:
            return Response({'error': 'That name already exists.'}, status=400)
        return Response(_category_json(cat, True))

    def delete(self, request, pk=None):
        deleted, _ = FoodCategory.objects.filter(pk=pk).delete()
        if not deleted:
            return Response({'error': 'Category not found'}, status=404)
        return Response({'message': 'Category deleted'})


class AdminFoodSubcategoryView(APIView):
    permission_classes = [IsPlatformAdmin]

    def post(self, request, pk=None):
        cat = FoodCategory.objects.filter(pk=request.data.get('category')).first()
        if not cat:
            return Response({'error': 'Choose a main category.'}, status=400)
        name, err = _clean_name(request.data.get('name'))
        if err:
            return Response({'error': err}, status=400)
        if cat.subcategories.filter(name__iexact=name).exists():
            return Response({'error': f'"{name}" already exists in {cat.name}.'}, status=400)
        last = cat.subcategories.order_by('-sort_order').first()
        sub = FoodSubcategory.objects.create(category=cat, name=name,
                                             sort_order=(last.sort_order + 1) if last else 0)
        return Response({'id': sub.id, 'name': sub.name, 'is_active': sub.is_active,
                         'sort_order': sub.sort_order}, status=status.HTTP_201_CREATED)

    def patch(self, request, pk=None):
        sub = FoodSubcategory.objects.filter(pk=pk).first()
        if not sub:
            return Response({'error': 'Subcategory not found'}, status=404)
        if 'name' in request.data:
            name, err = _clean_name(request.data.get('name'))
            if err:
                return Response({'error': err}, status=400)
            if sub.category.subcategories.filter(name__iexact=name).exclude(pk=pk).exists():
                return Response({'error': f'"{name}" already exists.'}, status=400)
            sub.name = name
        if 'is_active' in request.data:
            sub.is_active = str(request.data.get('is_active')).lower() in ('true', '1')
        if 'sort_order' in request.data:
            try:
                sub.sort_order = max(0, int(request.data.get('sort_order')))
            except (TypeError, ValueError):
                return Response({'error': 'Invalid order'}, status=400)
        sub.save()
        return Response({'id': sub.id, 'name': sub.name, 'is_active': sub.is_active, 'sort_order': sub.sort_order})

    def delete(self, request, pk=None):
        deleted, _ = FoodSubcategory.objects.filter(pk=pk).delete()
        if not deleted:
            return Response({'error': 'Subcategory not found'}, status=404)
        return Response({'message': 'Subcategory deleted'})
