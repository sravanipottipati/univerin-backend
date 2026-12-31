from .views import VendorRequestDeliveryView, CodCheckoutStatusView, AddPrepTimeView, FoodReadyView
from django.urls import path
from . import multi_shop_payment as multi
from .web_ordering import WebOrderingStatusView
from .usual import UsualView
from .schedule import ScheduleSlotsView
from .share import ShareOrderView, SharedTrackingView
from .again import OrderAgainAddView, OrderAgainLinesView, OrderAgainView
from .views import RefundRequestView, AdminRefundView
from .payment_views import payment_failed, create_razorpay_only, place_order_after_payment, razorpay_checkout_status, recover_razorpay_checkout
from .views import (ClearNotificationsView,submit_return, PlaceOrderView, BuyerOrdersView,
                    VendorOrdersView, UpdateOrderStatusView, cancel_order, cancel_order_otp,
                    OrderDetailView, NotificationListView,
                    MarkNotificationReadView, SubmitReviewView,
                    get_cart, add_to_cart, update_cart_item,
                    remove_from_cart, clear_cart,
                    ValidateCouponView)

from .views import BuyerDeliveryTrackingView
from .pulse import VendorPulseView

from .on_the_way import OnTheWayView

urlpatterns = [
    path('<uuid:order_id>/tracking/', BuyerDeliveryTrackingView.as_view(), name='buyer-delivery-tracking'),
    # ─── ORDERS ───────────────────────────────────────────────────────────────
    path('cod/checkout-status/', CodCheckoutStatusView.as_view(), name='cod-checkout-status'),
    path('place/',                               PlaceOrderView.as_view(),           name='place-order'),
    path('<uuid:order_id>/share/', ShareOrderView.as_view(), name='order-share'),
    path('track/<str:token>/', SharedTrackingView.as_view(), name='order-shared-tracking'),
    path('schedule/<uuid:vendor_id>/', ScheduleSlotsView.as_view(), name='order-schedule-slots'),
    path('usual/', UsualView.as_view(), name='order-usual'),
    path('again/',                               OrderAgainView.as_view(),           name='order-again'),
    path('again/<uuid:order_id>/lines/', OrderAgainLinesView.as_view(), name='order-again-lines'),
    path('again/<uuid:order_id>/',               OrderAgainAddView.as_view(),        name='order-again-add'),
    path('on-the-way/', OnTheWayView.as_view(), name='on-the-way'),   # 31 Dec 2026
    path('mine/',                                BuyerOrdersView.as_view(),          name='buyer-orders'),
    path('vendor/',                              VendorOrdersView.as_view(),         name='vendor-orders'),
    path('vendor/pulse/',                        VendorPulseView.as_view(),          name='vendor-orders-pulse'),
    path('<uuid:order_id>/',                     OrderDetailView.as_view(),          name='order-detail'),
    path('<uuid:order_id>/request-delivery/', VendorRequestDeliveryView.as_view(), name='vendor-request-delivery'),
    path('<uuid:order_id>/status/',              UpdateOrderStatusView.as_view(),    name='update-status'),
    path('<uuid:order_id>/prep-time/',           AddPrepTimeView.as_view(),          name='prep-time'),
    path('<uuid:order_id>/food-ready/',          FoodReadyView.as_view(),            name='food-ready'),
    path('<uuid:order_id>/return/',              submit_return,                      name='submit-return'),
    path('<uuid:order_id>/refund/',             RefundRequestView.as_view(),        name='refund-request'),
    path('admin/refunds/',                       AdminRefundView.as_view(),          name='admin-refunds'),
    path('admin/refunds/<uuid:refund_id>/',      AdminRefundView.as_view(),          name='admin-refund-action'),
    path('<uuid:order_id>/review/',              SubmitReviewView.as_view(),         name='submit-review'),

    # ─── NOTIFICATIONS ────────────────────────────────────────────────────────
    path('notifications/',                       NotificationListView.as_view(),     name='notifications'),
    path('notifications/read/',                  MarkNotificationReadView.as_view(), name='mark-all-read'),
    path('notifications/<uuid:notif_id>/read/',  MarkNotificationReadView.as_view(), name='mark-read'),
    path('notifications/clear/',                 ClearNotificationsView.as_view(),   name='clear-notifications'),

    # ─── CART ─────────────────────────────────────────────────────────────────
    path('cart/',                                get_cart,                           name='get-cart'),
    path('cart/add/',                            add_to_cart,                        name='add-to-cart'),
    path('cart/update/<uuid:item_id>/',          update_cart_item,                   name='update-cart'),
    path('cart/remove/<uuid:item_id>/',          remove_from_cart,                   name='remove-from-cart'),
    path('cart/clear/',                          clear_cart,                         name='clear-cart'),

    # ─── COUPON ───────────────────────────────────────────────────────────────
    path('coupon/validate/',                     ValidateCouponView.as_view(),       name='validate-coupon'),
    # ─── PAYMENT ──────────────────────────────────────────────────────────────
    path('payment/failed/',                      payment_failed,                     name='payment-failed'),
    path('web/status/', WebOrderingStatusView.as_view(), name='web-ordering-status'),
    path('payment/create-razorpay/',             create_razorpay_only,               name='create-razorpay-only'),
    path('payment/place-after-payment/',         place_order_after_payment,          name='place-after-payment'),
    # Multi-shop cart: one payment, one order per shop (orders/multi_shop_payment.py).
    path('payment/multi/create/',                multi.create_multi_payment,         name='multi-payment-create'),
    path('payment/multi/confirm/',               multi.confirm_multi_payment,        name='multi-payment-confirm'),
    path('payment/multi/recover/',               multi.recover_multi_payment,        name='multi-payment-recover'),
    path('payment/multi/<uuid:checkout_id>/',    multi.multi_checkout_detail,        name='multi-checkout-detail'),
    path('payment/recover-checkout/', recover_razorpay_checkout, name='razorpay-recover-checkout'),
    path('payment/checkout-status/',              razorpay_checkout_status,          name='razorpay-checkout-status'),
    path('<uuid:order_id>/cancel/otp/',          cancel_order_otp,             name='cancel-order-otp'),
    path('<uuid:order_id>/cancel/',              cancel_order,                 name='cancel-order'),
]