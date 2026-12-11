from django.urls import path

from . import dashboard, orders_admin, restaurants, views

urlpatterns = [
    path('auth/login/', views.LoginView.as_view()),
    path('auth/verify/', views.VerifyCodeView.as_view()),
    path('auth/logout/', views.LogoutView.as_view()),
    path('auth/me/', views.MeView.as_view()),
    path('auth/sessions/', views.SessionsView.as_view()),
    path('auth/sessions/<uuid:session_id>/revoke/', views.RevokeSessionView.as_view()),
    path('invite/details/', views.InvitationDetailView.as_view()),
    path('invite/accept/', views.AcceptInvitationView.as_view()),
    path('invite/confirm/', views.ConfirmInvitationView.as_view()),
    path('roles/', views.RolesView.as_view()),
    path('admins/', views.AdminsView.as_view()),
    path('admins/<uuid:admin_id>/<str:action>/', views.AdminStatusView.as_view()),
    path('invitations/', views.InvitationsView.as_view()),
    path('invitations/<uuid:invitation_id>/revoke/', views.RevokeInvitationView.as_view()),
    path('audit/', views.AuditLogView.as_view()),
    path('dashboard/', dashboard.DashboardView.as_view()),
    path('orders/', orders_admin.OrdersView.as_view()),
    path('orders/<uuid:order_id>/', orders_admin.OrderDetailView.as_view()),
    path('orders/<uuid:order_id>/notes/', orders_admin.OrderNoteView.as_view()),
    path('refunds/', orders_admin.RefundsView.as_view()),
    path('refunds/<uuid:refund_id>/<str:action>/', orders_admin.RefundActionView.as_view()),
    path('settings/refund-limits/', orders_admin.RefundLimitsView.as_view()),
    path('restaurants/', restaurants.RestaurantsView.as_view()),
    path('restaurants/<uuid:vendor_id>/', restaurants.RestaurantDetailView.as_view()),
    path('restaurants/<uuid:vendor_id>/<str:action>/', restaurants.RestaurantActionView.as_view()),
]
