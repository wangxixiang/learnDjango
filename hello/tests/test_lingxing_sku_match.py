from unittest import TestCase

from hello.services.lingxing_sku_match import summarize_catalog_match


class LingxingSKUMatchingTests(TestCase):
    def test_exact_and_legacy_customer_codes_match_without_renaming(self):
        customers = [(1, "015马甲(5Q2P015)"), (2, "客户（ZX-002）"), (3, " direct ")]
        rows = [{"customerCode": c, "sku": s} for c, s in (
            ("5Q2P015", "AMD028"), ("zx-002", "B"), ("DIRECT", "C"), ("DIRECT", "D"),
            ("unknown", "C"),
        )]
        r = summarize_catalog_match(rows, customers, [(1, "AMD028"), (2, "B"), (3, "C")])
        self.assertEqual((r["matched"], r["new_candidates"], r["unknown_customer"]), (3, 1, 1))

    def test_conflicts_including_exact_vs_alias_never_guess(self):
        r = summarize_catalog_match([{"customerCode": "A1", "sku": "X"}],
                                    [(1, "A1"), (2, "客户(A1)")], [(1, "X")])
        self.assertEqual((r["conflicts"], r["matched"], r["new_candidates"]), (1, 0, 0))
        self.assertEqual(r["conflict_codes"], ["A1"])

    def test_no_sku_only_matching_and_deduplication(self):
        r = summarize_catalog_match([
            {"customerCode": "A1", "sku": "x"},
            {"customerCode": "a1", "sku": "x"},
            {"customerCode": "A1", "sku": ""},
        ], [(1, "A1"), (2, "B2")], [(2, "x"), (1, "X")])
        self.assertEqual((r["new_candidates"], r["duplicates"], r["missing"]), (1, 1, 1))

    def test_unmatched_groups_only_include_distinct_unknown_customer_skus(self):
        rows = [
            {"customerCode": "Un-2", "sku": "U3"},
            {"customerCode": "Un-1", "sku": "U2", "productName": "Test item"},
            {"customerCode": "Un-1", "sku": "U1"},
            {"customerCode": "un-1", "sku": "U2"},
            {"customerCode": "known", "sku": "N1"},
            {"customerCode": "conflict", "sku": "C1"},
            {"customerCode": "Un-2", "sku": ""},
        ]
        r = summarize_catalog_match(rows, [(1, "known"), (2, "conflict"), (3, "Legacy(conflict)")], [])
        self.assertEqual(r["unknown_customer"], 3)
        self.assertEqual(r["unmatched_groups"], [
            {"code": "UN-1", "count": 2, "items": [
                {"sku": "U1", "name": ""}, {"sku": "U2", "name": "Test item"},
            ]},
            {"code": "UN-2", "count": 1, "items": [{"sku": "U3", "name": ""}]},
        ])

    def test_leading_code_with_either_parenthesis_does_not_guess_at_conflicts(self):
        customers = [(1, "5Q2P009(旧客户)"), (2, "5Q2P012（另一客户）"), (3, "已归档(5Q2P012)")]
        rows = [{"customerCode":"5Q2P009", "sku":"A"}, {"customerCode":"5Q2P012", "sku":"B"}]
        r = summarize_catalog_match(rows, customers, [(1, "A"), (2, "B")])
        self.assertEqual((r["matched"], r["conflicts"], r["conflict_codes"]), (1, 1, ["5Q2P012"]))
