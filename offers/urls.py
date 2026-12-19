from django.urls import path

from . import views

urlpatterns = [
    path('seller/coupons/', views.SellerCouponsView.as_view()),
    path('seller/coupons/<uuid:coupon_id>/', views.SellerCouponDetailView.as_view()),
    path('seller/coupons/<uuid:coupon_id>/<str:action>/', views.SellerCouponActionView.as_view()),
    path('seller/verify/', views.SellerVerifyView.as_view()),
    path('seller/redeem/', views.SellerRedeemView.as_view()),
    path('seller/redemptions/', views.SellerRedemptionsView.as_view()),
    path('seller/redemptions/<int:redemption_id>/reverse/', views.SellerReverseView.as_view()),
    path('shop/<uuid:vendor_id>/', views.ShopOffersView.as_view()),
    path('coupons/<uuid:coupon_id>/claim/', views.ClaimView.as_view()),
    path('rewards/birthday/', views.BirthdayView.as_view()),
    path('rewards/friend-code/', views.FriendCodeView.as_view()),
    path('rewards/', views.MyRewardsView.as_view()),
    path('mine/', views.MyCouponsView.as_view()),
]
