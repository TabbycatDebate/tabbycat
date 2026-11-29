import os

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    """Create a superuser from environment variables if one does not already exist."""

    help = (
        "Ensure a superuser exists using DJANGO_SUPERUSER_EMAIL, "
        "DJANGO_SUPERUSER_PASSWORD, and optional DJANGO_SUPERUSER_USERNAME."
    )

    def handle(self, *args, **options):
        email = os.environ.get("DJANGO_SUPERUSER_EMAIL", "").strip()
        password = os.environ.get("DJANGO_SUPERUSER_PASSWORD", "")
        username = os.environ.get("DJANGO_SUPERUSER_USERNAME", "").strip() or email

        if not email or not password:
            self.stdout.write(
                self.style.WARNING(
                    "Skipping auto-superuser: DJANGO_SUPERUSER_EMAIL or "
                    "DJANGO_SUPERUSER_PASSWORD is not set."
                )
            )
            return

        User = get_user_model()
        existing = User.objects.filter(email=email).first() or User.objects.filter(
            username=username
        ).first()

        if existing:
            self.stdout.write(
                f"Superuser '{existing.username}' ({existing.email}) already exists."
            )
            return

        User.objects.create_superuser(
            username=username,
            email=email,
            password=password,
        )
        self.stdout.write(
            self.style.SUCCESS(f"Created superuser '{username}' ({email}).")
        )
