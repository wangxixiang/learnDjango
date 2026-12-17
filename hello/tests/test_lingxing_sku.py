import hashlib
import hmac
import json
from unittest import TestCase
from unittest.mock import patch, MagicMock

from hello.services import lingxing_sku as api


class LingxingSKUTests(TestCase):
    def test_signature_matches_omp_tool_format(self):
        key = "a" * 32
        secret = "local-test-secret"
        data = {"sku": "demo", "current": 1, "size": 5}
        body = api.make_body(key, secret, data, epoch=1744968917)
        expected = hmac.new(
            secret.encode(),
            (secret + api.PATH + "appKey" + key + "data{sku=demo, current=1, size=5}timestamp1744968917" + secret).encode(),
            hashlib.sha256,
        ).hexdigest().upper()
        self.assertEqual(body["sign"], expected)
        self.assertEqual(body["timestamp"], "1744968917")
        self.assertEqual(body["data"], data)
        self.assertNotIn(secret, json.dumps(body))

    def test_preview_counts_fields_without_printing_product_values(self):
        code, count, total, coverage = api.summarize({
            "code": "200", "data": {"total": 42, "records": [
                {"sku": "private", "wmsLength": 0, "customerCode": "ABC"},
                {"sku": "other", "wmsWeight": None, "fnsku": ""}
            ]}
        })
        self.assertEqual((code, count, total), ("200", 2, 42))
        self.assertEqual(coverage["WMS dimensions/weight"], ["wmsLength"])
        self.assertEqual(coverage["Customer"], ["customerCode"])
        self.assertEqual(coverage["FNSKU/barcodes"], [])

    def test_business_error_is_not_treated_as_success_or_echoed(self):
        with self.assertRaisesRegex(api.LingxingError, "11006"):
            api.summarize({"code": "11006", "message": "secret", "data": []})

    def test_unrecognized_response_does_not_report_zero(self):
        with self.assertRaisesRegex(api.LingxingError, "unrecognized"):
            api.summarize({"code": "200", "data": {}})

    def test_query_posts_only_to_fixed_product_endpoint(self):
        with patch.object(api, "build_opener") as factory:
            response = MagicMock()
            response.read.return_value = b'{"code":"200","data":[]}'
            factory.return_value.open.return_value.__enter__.return_value = response
            payload = api.request_page("a" * 32, "test-secret", {"current": 1, "size": 5})
        req = factory.return_value.open.call_args.args[0]
        self.assertEqual(req.full_url, api.ORIGIN + api.PATH)
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(json.loads(req.data)["data"], {"current": 1, "size": 5})
        self.assertEqual(api.summarize(payload)[1], 0)

    def test_only_explicit_signature_failure_tries_documented_variant(self):
        with patch.object(api, "_request_page", side_effect=[{"code": "11006"}, {"code": "200"}]) as send:
            self.assertEqual(api.request_page("a" * 32, "test-secret", {})["code"], "200")
        self.assertEqual([call.kwargs["include_app_key_name"] for call in send.call_args_list], [True, False])
        with patch.object(api, "_request_page", return_value={"code": "11008"}) as denied:
            api.request_page("a" * 32, "test-secret", {})
            denied.assert_called_once()


    def test_catalog_reads_all_pages_and_checks_total(self):
        batches = [
            {"code": "200", "data": {"total": 3, "records": [{"sku": "A"}, {"sku": "B"}]}},
            {"code": "200", "data": {"total": 3, "records": [{"sku": "C"}]}},
        ]
        with patch.object(api, "request_page", side_effect=batches) as request:
            rows, pages = api.fetch_catalog("key", "secret", page_size=2)
        self.assertEqual(pages, 2)
        self.assertEqual([row["sku"] for row in rows], ["A", "B", "C"])
        self.assertEqual([call.args[2]["current"] for call in request.call_args_list], [1, 2])

    def test_partial_or_repeated_pages_are_not_reported_as_complete(self):
        batch = {"code": "200", "data": {"total": 3, "records": [{"sku": "A"}]}}
        with patch.object(api, "request_page", return_value=batch):
            with self.assertRaises(api.LingxingError):
                api.fetch_catalog("key", "secret", max_pages=2)
