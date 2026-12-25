from .public_towns import PublicTownsView
from django.urls import path
from .views import (VendorRegisterView, NearbyShopsView, PopularProductsView,
                    ShopDetailView, AddProductView,
                    ShopProductsView, MyShopView, ToggleShopView,
                    EditProductView, SearchView, WishlistView,
                    ProductVariantView, EditVariantView, vendor_reviews, VendorInsightsView)

from .category_views import AdminFoodCategoryView, AdminFoodSubcategoryView, FoodCategoryListView

urlpatterns = [
    # ─── VENDOR ───────────────────────────────────────────────────────────────
    path('register/',                                VendorRegisterView.as_view(),  name='vendor-register'),
    path('towns/', PublicTownsView.as_view(), name='public-towns'),
    path('nearby/',                                  NearbyShopsView.as_view(),     name='nearby-shops'),
    path('myshop/',                                  MyShopView.as_view(),          name='my-shop'),
    path('toggle/',                                  ToggleShopView.as_view(),      name='toggle-shop'),

    # ─── SEARCH & WISHLIST ────────────────────────────────────────────────────
    path('food-categories/',                         FoodCategoryListView.as_view(), name='food-categories'),
    path('food-categories/admin/categories/',        AdminFoodCategoryView.as_view()),
    path('food-categories/admin/categories/<int:pk>/', AdminFoodCategoryView.as_view()),
    path('food-categories/admin/subcategories/',     AdminFoodSubcategoryView.as_view()),
    path('food-categories/admin/subcategories/<int:pk>/', AdminFoodSubcategoryView.as_view()),
    path('search/',                                  SearchView.as_view(),          name='search'),
    path('wishlist/',                                WishlistView.as_view(),        name='wishlist'),

    # ─── PRODUCTS ─────────────────────────────────────────────────────────────
    path('products/add/',                            AddProductView.as_view(),      name='add-product'),
    path('products/<uuid:product_id>/',              EditProductView.as_view(),     name='edit-product'),

    # ─── PRODUCT VARIANTS ─────────────────────────────────────────────────────
    path('products/<uuid:product_id>/variants/',     ProductVariantView.as_view(),  name='product-variants'),
    path('variants/<uuid:variant_id>/',              EditVariantView.as_view(),     name='edit-variant'),

    # ─── SHOP ─────────────────────────────────────────────────────────────────
    path('insights/',                                VendorInsightsView.as_view(),  name='vendor-insights'),
    path('popular-products/',                        PopularProductsView.as_view(), name='popular-products'),
    path('<uuid:vendor_id>/reviews/',                vendor_reviews,                 name='vendor-reviews'),
    path('<uuid:vendor_id>/',                        ShopDetailView.as_view(),      name='shop-detail'),
    path('<uuid:vendor_id>/products/',               ShopProductsView.as_view(),    name='shop-products'),
]