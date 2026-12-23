import os

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Create or update the Django admin superuser from env vars (ADMIN_USERNAME/ADMIN_EMAIL/ADMIN_PASSWORD)."

    def handle(self, *args, **options):
        username = os.environ.get("ADMIN_USERNAME", "admin").strip() or "admin"
        email = os.environ.get("ADMIN_EMAIL", "").strip()
        password = os.environ.get("ADMIN_PASSWORD", "")
        if not password:
            self.stdout.write("ADMIN_PASSWORD not set; skipping admin account setup.")
            return

        User = get_user_model()
        user, created = User.objects.get_or_create(username=username)
        user.email = email or user.email
        user.is_staff = True
        user.is_superuser = True
        user.is_active = True
        user.set_password(password)
        user.save()
        action = "created" if created else "updated"
        self.stdout.write(f"Admin account {action}: {username}")
