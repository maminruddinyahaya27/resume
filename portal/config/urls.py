from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", include("contact.urls")),
    path("", include("contact.urls_public")),
]
