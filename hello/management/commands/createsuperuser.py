from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Disabled to prevent bypassing the controlled WMS administrator setup."

    def handle(self, *args, **options):
        raise CommandError(
            "Django createsuperuser is disabled. Choose the initial account explicitly "
            "with init_superadmin; create ordinary accounts through the WMS user-management flow."
        )
