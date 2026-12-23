from django.urls import path

from . import views

urlpatterns = [
    path("health/", views.health, name="health"),
    path("contact/", views.contact_create, name="contact-create"),
    path("contact/<str:message_id>/", views.contact_status, name="contact-status"),
]
