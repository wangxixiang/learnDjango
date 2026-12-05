from io import StringIO
from unittest.mock import patch

from django.core.management import call_command, CommandError
from django.test import TestCase

from hello.models import Customer, InboundOrder, InboundStatus, Warehouse
from hello.test_data.common import validate_prefix


class SeedTestDataCommandTest(TestCase):
    def setUp(self):
        self.customer = Customer.objects.create(name="Seed test customer")
        self.warehouse = Warehouse.objects.create(name="Seed test warehouse",code="SEED-TEST",warehouse_type="OWNED",country="DE",postal_code="10115",city="Berlin",street_address="Seed 1")

    def run_command(self, *args, **kwargs):
        output = StringIO()
        call_command("seed_test_data", *args, stdout=output, **kwargs)
        return output.getvalue()

    def test_validate_prefix_rejects_code_longer_than_max_length(self):
        prefix = "TEST-" + "A" * 77

        with self.assertRaises(ValueError):
            validate_prefix(prefix, 5)

    def test_validate_prefix_rejects_invalid_prefixes(self):
        for prefix in ("", "TEST_ABC", "ABC123"):
            with self.subTest(prefix=prefix):
                with self.assertRaises(ValueError):
                    validate_prefix(prefix, 5)

    def test_validate_prefix_accepts_code_at_maximum_length(self):
        prefix = "TEST-" + "A" * 74

        self.assertEqual(validate_prefix(prefix, 5), prefix)

    def test_validate_prefix_rejects_code_over_maximum_length(self):
        prefix = "TEST-" + "A" * 75

        with self.assertRaises(ValueError):
            validate_prefix(prefix, 5)

    def test_validate_prefix_accepts_count_10000_at_maximum_length(self):
        prefix = "TEST-" + "A" * 73

        self.assertEqual(validate_prefix(prefix, 10000), prefix)

    def test_validate_prefix_rejects_count_10000_over_maximum_length(self):
        prefix = "TEST-" + "A" * 74

        with self.assertRaises(ValueError):
            validate_prefix(prefix, 10000)

    def test_default_count_generates_inbound_orders(self):
        output = self.run_command()

        orders = InboundOrder.objects.all()
        self.assertEqual(orders.count(), 100)
        self.assertIn("Module: inbound", output)
        self.assertIn("Generated count: 100", output)
        self.assertIn("Batch ID:", output)
        self.assertIn("Code range:", output)
        self.assertIn("Current TEST test data total: 100", output)
        self.assertTrue(all(order.code.startswith("TEST-") for order in orders))
        self.assertTrue(
            set(orders.values_list("status", flat=True)).issubset(
                {value for value, _label in InboundStatus.choices}
            )
        )
        self.assertFalse(any(order.items.exists() for order in orders))

    def test_specified_count_and_custom_test_prefix(self):
        self.run_command("--module", "inbound", "--count", "7", "--prefix", "TEST-PAGE")

        orders = list(InboundOrder.objects.all())
        self.assertEqual(len(orders), 7)
        self.assertTrue(all(order.code.startswith("TEST-PAGE-") for order in orders))
        self.assertEqual(len({order.code for order in orders}), 7)

    def test_dry_run_does_not_write(self):
        output = self.run_command("--count", "8", "--dry-run")

        self.assertEqual(InboundOrder.objects.count(), 0)
        self.assertIn("Dry run: no database changes made.", output)
        self.assertIn("Planned count: 8", output)

    def test_invalid_counts_are_rejected_without_writes(self):
        for count in ("0", "-1", "10001"):
            with self.subTest(count=count):
                with self.assertRaises(CommandError):
                    self.run_command("--count", count)
        self.assertEqual(InboundOrder.objects.count(), 0)

    def test_missing_customer_is_reported_without_writes(self):
        Customer.objects.all().delete()

        with self.assertRaisesMessage(CommandError, "No Customer exists"):
            self.run_command("--count", "2")
        self.assertEqual(InboundOrder.objects.count(), 0)

    def test_missing_warehouse_is_reported_without_writes(self):
        Warehouse.objects.all().delete()

        with self.assertRaisesMessage(CommandError, "No Warehouse exists"):
            self.run_command("--count", "2")
        self.assertEqual(InboundOrder.objects.count(), 0)

    def test_generated_codes_are_unique_across_batches(self):
        self.run_command("--count", "5")
        self.run_command("--count", "5")

        codes = list(InboundOrder.objects.values_list("code", flat=True))
        self.assertEqual(len(codes), 10)
        self.assertEqual(len(set(codes)), 10)
        self.assertTrue(all(code.startswith("TEST-") for code in codes))

    def test_existing_generated_number_is_not_overwritten(self):
        from hello.test_data.common import make_batch_id

        batch_id = make_batch_id()
        existing_code = f"TEST-{batch_id}-0001"
        existing = InboundOrder.objects.create(
            code=existing_code,
            customer=self.customer,
            warehouse=self.warehouse,
            status=InboundStatus.DRAFT,
        )

        with patch(
            "hello.management.commands.seed_test_data.make_batch_id",
            return_value=batch_id,
        ):
            with self.assertRaisesMessage(CommandError, "order number already exists"):
                self.run_command("--count", "1")
        existing.refresh_from_db()
        self.assertEqual(InboundOrder.objects.count(), 1)
        self.assertEqual(existing.code, existing_code)
