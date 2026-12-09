from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from orders.views import nearby_riders, update_rider_location

urlpatterns = [
    path('admin/', admin.site.urls),
    path('api/auth/', include("authentication.urls")),
    path('api/orders/', include('orders.urls')),
    path('api/riders/nearby/', nearby_riders, name='nearby-riders'),
    path('api/riders/location/', update_rider_location, name='update-rider-location'),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
