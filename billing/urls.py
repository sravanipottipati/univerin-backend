from django.urls import path

from . import views

urlpatterns = [
    path('quote/', views.checkout_quote, name='billing-quote'),
    path('multi-quote/', views.multi_shop_quote, name='billing-multi-quote'),
    path('terms/', views.current_terms, name='billing-terms'),
    path('my-agreement/', views.my_agreement, name='my-agreement'),
    path('my-agreement/model/', views.choose_model, name='choose-model'),
]
