from decimal import Decimal

from django.test import SimpleTestCase

from hello.services.measurement_display import compact_decimal, compact_measurement, compact_measurement_in_column, total_box_weight_kg


class MeasurementDisplayTests(SimpleTestCase):
    def test_numeric_fields(self):
        for value, expected in ((Decimal("14.450"), "14.45"), (Decimal("40.000"), "40"),
                                (Decimal("0.000"), "0"), ("0.0123400", "0.01234"),
                                ("1200", "1200"), (None, None)):
            with self.subTest(value=value):
                self.assertEqual(compact_decimal(value), expected)

    def test_box_weight_multiplies_by_count_and_requires_complete_data(self):
        self.assertEqual(total_box_weight_kg([(2, "12.700 kg"), (1, "14.450 KG")]), Decimal("39.85"))
        self.assertIsNone(total_box_weight_kg([(1, "21.4 kg"), (1, "")]))
        self.assertIsNone(total_box_weight_kg([(1, "47 lb")]))
        self.assertIsNone(total_box_weight_kg([]))

    def test_imported_weights_and_dimensions(self):
        for value, expected in (("1,240.500 kg", "1,240.5 kg"), ("40.000 × 60.500 * 120 cm", "40 × 60.5 * 120 cm"),
                                ("60.00x40.10x40.000 cm", "60x40.1x40 cm"), ("—", "—")):
            with self.subTest(value=value):
                self.assertEqual(compact_measurement(value), expected)

    def test_column_units_remove_only_the_matching_unit(self):
        for value, unit, expected in (
            ("21.400 KG", "kg", "21.4"),
            ("60.00 cm × 40.00厘米 × 40.0 cm", "cm", "60 × 40 × 40"),
            ("47 lb", "kg", "47 lb"),
            ("12 in", "cm", "12 in"),
            ("—", "kg", "—"),
        ):
            with self.subTest(value=value, unit=unit):
                self.assertEqual(compact_measurement_in_column(value, unit), expected)
