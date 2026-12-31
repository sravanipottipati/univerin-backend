from delivery_partner import referral
from django.urls import path
from . import assistant, views
from orders import dp_views as order_dp_views, partner_help

from billing.statement import PartnerStatementView
from orders.transfer import OrderTransferView, TakeOverView
from orders.exact_location import DPExactLocationView
from deposits import views as deposit_views

urlpatterns = [
    path('dp/referral/', referral.ReferralView.as_view()),
    path('dp/month/', referral.MonthStatusView.as_view()),
    path('dp/referral/apply/', referral.ApplyReferralView.as_view()),
    path('dp/deposit/', deposit_views.DepositView.as_view()),
    path('dp/deposit/pay/', deposit_views.DepositPayView.as_view()),
    path('dp/deposit/code/', deposit_views.DepositCodeView.as_view()),
    path('dp/deposit/verify/', deposit_views.DepositVerifyView.as_view()),
    path('dp/deposit/receipt/<str:reference>/', deposit_views.DepositReceiptView.as_view()),
    path('payments/razorpay/webhook/', deposit_views.RazorpayWebhookView.as_view()),
    path('statement/<int:line_id>/', PartnerStatementView.as_view(), name='partner-statement'),
    path("dp/onboarding/vehicle/",   views.DPOnboardingVehicleView.as_view()),
    path("dp/onboarding/documents/", views.DPOnboardingDocumentsView.as_view()),
    path("dp/onboarding/status/",    views.DPOnboardingStatusView.as_view()),
    path("dp/duty/toggle/",          views.DPDutyToggleView.as_view()),
    path("dp/availability/",         views.DPAvailabilityView.as_view()),
    path("dp/payout/",               views.DPPayoutView.as_view()),
    path("dp/location/update/",      views.DPLocationUpdateView.as_view()),
    path("dp/assistant/",            assistant.AssistantView.as_view()),
    path("dp/going-home/",           assistant.GoingHomeView.as_view()),
    path("dp/sos/",                  assistant.SOSView.as_view()),
    path("dp/earnings/",             order_dp_views.DPEarningsView.as_view()),

    # ─── Order flow ──────────────────────────────────────────────
    path("dp/orders/available/",                       order_dp_views.DPAvailableOrdersView.as_view()),
    path("dp/orders/active/",                           order_dp_views.DPMyActiveOrderView.as_view()),
    path("dp/orders/<uuid:order_id>/accept/",           order_dp_views.DPOrderAcceptView.as_view()),
    path("dp/orders/<uuid:order_id>/reject/",           order_dp_views.DPOrderRejectView.as_view()),
    path("dp/orders/<uuid:order_id>/transfer/",         OrderTransferView.as_view()),
    path("dp/transfer/",                                TakeOverView.as_view()),
    path("dp/orders/<uuid:order_id>/status/",           order_dp_views.DPOrderStatusUpdateView.as_view()),
    path("dp/orders/<uuid:order_id>/problem/",          partner_help.DPProblemView.as_view()),
    path("dp/orders/<uuid:order_id>/message/",          partner_help.DPMessageView.as_view()),
    path("dp/orders/<uuid:order_id>/verify-delivery-otp/", order_dp_views.DPVerifyDeliveryOTPView.as_view()),
    path("dp/orders/<uuid:order_id>/exact-location/",   DPExactLocationView.as_view()),
]