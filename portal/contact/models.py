from django.db import models


class ContactMessage(models.Model):
    """A contact enquiry after the worker has consumed it from RabbitMQ."""

    STATUS_PROCESSED = "processed"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_PROCESSED, "Processed"),
        (STATUS_FAILED, "Failed — parked in dead queue"),
    ]

    message_id = models.UUIDField(unique=True)
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PROCESSED)
    name = models.CharField(max_length=160, blank=True)
    email = models.CharField(max_length=254, blank=True)
    subject = models.CharField(max_length=200, blank=True)
    message = models.TextField(blank=True)
    company = models.CharField(max_length=160, blank=True)
    source_ip = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.TextField(blank=True)
    payload = models.JSONField(default=dict, blank=True)
    attempt_count = models.PositiveIntegerField(default=1)
    error = models.TextField(blank=True)
    received_at = models.DateTimeField()
    processed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-received_at"]
        indexes = [models.Index(fields=["status", "-received_at"])]

    def __str__(self):
        return f"{self.name or 'unknown'} <{self.email or '?'}> ({self.status})"
