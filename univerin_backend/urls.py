from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from django.http import JsonResponse

def ping(request):
    return JsonResponse({'status': 'ok'})

urlpatterns = [
    path('admin/',        admin.site.urls),
    path('api/users/',    include('users.urls')),
    path('api/vendors/',  include('vendors.urls')),
    path('api/invoices/', include('invoices.urls')),
    path('api/orders/',   include('orders.urls')),
    path('api/wallet/',   include('wallet.urls')),
    path('api/billing/',  include('billing.urls')),
    path('api/admin-panel/', include('adminpanel.urls')),
    path('api/offers/', include('offers.urls')),
    path('api/towns/', __import__('adminpanel.geography', fromlist=['PublicTownsView']).PublicTownsView.as_view()),
    path('api/', include('delivery_partner.urls')),
    path('ping/',          ping),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)