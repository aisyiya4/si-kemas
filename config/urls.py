from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("django-admin/", admin.site.urls),
    path("", include("accounts.urls")),
    path("", include("core.urls")),
    path("", include("master.urls")),
    path("", include("inbound.urls")),
    path("", include("qc.urls")),
    path("", include("outbound.urls")),
    path("", include("inventory.urls")),
    path("dashboard-demo/", include("dashboard.urls")),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

if settings.DEBUG and "django_browser_reload" in settings.INSTALLED_APPS:
    urlpatterns += [path("__reload__/", include("django_browser_reload.urls"))]

handler403 = "core.views.error_403"
handler404 = "core.views.error_404"