from django.contrib import admin

from .models import ContactMessage


@admin.register(ContactMessage)
class ContactMessageAdmin(admin.ModelAdmin):
    list_display = ("name", "email", "subject", "status", "attempt_count", "received_at", "processed_at")
    list_filter = ("status",)
    search_fields = ("name", "email", "subject", "message", "message_id")
    date_hierarchy = "received_at"
    readonly_fields = (
        "message_id",
        "status",
        "name",
        "email",
        "subject",
        "message",
        "company",
        "source_ip",
        "user_agent",
        "payload",
        "attempt_count",
        "error",
        "received_at",
        "processed_at",
    )
    exclude = ()

    def has_add_permission(self, request):
        return False
