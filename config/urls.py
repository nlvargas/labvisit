from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from labs import views as lab_views

urlpatterns = [
    path("admin/", admin.site.urls),
    path("whatsapp/", include("whatsapp.urls")),
    path("panel/", include("panel.urls")),
    path("track/<slug:tag>.gif", lab_views.email_pixel, name="email_pixel"),
    path("track/internal/", lab_views.mark_internal, name="mark_internal"),
    path("share.jpg", lab_views.share_image, name="share_image"),
    path("", include("orders.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
