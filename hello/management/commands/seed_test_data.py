from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, transaction

from hello.test_data.common import (
    MAX_GENERATION_COUNT,
    make_batch_id,
    validate_prefix,
)
from hello.test_data.inbound import build_inbound_orders
from hello.models import InboundOrder


class Command(BaseCommand):
    help = "Generate clearly marked test data for supported WMS modules."

    def add_arguments(self, parser):
        parser.add_argument("--module", choices=("inbound",), default="inbound")
        parser.add_argument("--count", type=int, default=100)
        parser.add_argument("--prefix", default="TEST")
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        count = options["count"]
        if count < 1 or count > MAX_GENERATION_COUNT:
            raise CommandError(
                f"--count must be between 1 and {MAX_GENERATION_COUNT}."
            )
        try:
            prefix = validate_prefix(options["prefix"], count)
        except ValueError as error:
            raise CommandError(str(error)) from error

        module = options["module"]
        batch_id = make_batch_id()
        try:
            if module == "inbound":
                orders, codes = build_inbound_orders(count, prefix, batch_id)
            else:  # The parser currently limits this to supported modules.
                raise CommandError(f"Unsupported module: {module}")
        except ValueError as error:
            raise CommandError(str(error)) from error

        matching_total = InboundOrder.objects.filter(
            code__startswith=f"{prefix}-"
        ).count()
        if options["dry_run"]:
            self.stdout.write(self.style.WARNING("Dry run: no database changes made."))
            self.stdout.write(f"Module: {module}")
            self.stdout.write(f"Planned count: {count}")
            self.stdout.write(f"Batch ID: {batch_id}")
            self.stdout.write(f"Code range: {codes[0]} .. {codes[-1]}")
            self.stdout.write(f"Current {prefix} test data total: {matching_total}")
            return

        try:
            with transaction.atomic():
                InboundOrder.objects.bulk_create(orders, batch_size=min(count, 1000))
        except IntegrityError as error:
            raise CommandError(
                "Could not create test data because an order number conflicts with existing data."
            ) from error

        matching_total = InboundOrder.objects.filter(
            code__startswith=f"{prefix}-"
        ).count()
        self.stdout.write(self.style.SUCCESS(f"Module: {module}"))
        self.stdout.write(f"Generated count: {len(orders)}")
        self.stdout.write(f"Batch ID: {batch_id}")
        self.stdout.write(f"Code range: {codes[0]} .. {codes[-1]}")
        self.stdout.write(f"Current {prefix} test data total: {matching_total}")
