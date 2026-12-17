"""Read-only, one-page smoke test of the official Lingxing WMS product API."""
import argparse
import getpass
import hashlib
import hmac
import json
import os
import re
import sys
import subprocess
import time
import warnings
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

ORIGIN = "https://api.xlwms.com"
PATH = "/openapi/v2/product/page"
MAX_RESPONSE = 2 * 1024 * 1024

FIELD_GROUPS = {
    "SKU": ("sku",),
    "FNSKU/barcodes": ("fnsku", "fnSku", "fnskuList", "fnSkuList", "barcode", "barcodes", "barcodeList", "productBarcode"),
    "Customer": ("customerCode", "customerNo", "customerName", "ownerCode", "customerId"),
    "OMS dimensions/weight": ("length", "width", "height", "weight", "sizeUnit", "weightUnit"),
    "WMS dimensions/weight": ("wmsLength", "wmsWidth", "wmsHeight", "wmsWeight", "wmsSizeUnit", "wmsWeightUnit"),
}


class LingxingError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def render_for_signing(value):
    """Match the documented map/list representation, preserving nested key order."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{key}={render_for_signing(item)}" for key, item in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(render_for_signing(item) for item in value) + "]"
    if value is None or isinstance(value, bool):
        return json.dumps(value)
    return str(value)


def make_body(app_key, app_secret, data, epoch=None, *, include_app_key_name=True):
    if not re.fullmatch(r"[A-Za-z0-9]{32}", app_key) or not app_secret:
        raise LingxingError("Check the App Key (32 characters) and App Secret.")
    stamp = str(int(time.time()) if epoch is None else epoch)
    if not re.fullmatch(r"[0-9]{10}", stamp):
        raise LingxingError("The Unix timestamp must have ten digits.")
    params = {"appKey": app_key, "data": data, "timestamp": stamp}
    # OMP's signer shows the appKey name. Its guide also illustrates a variant
    # without that name; the caller can retry that variant on signature error.
    joined = "".join(
        (key if key != "appKey" or include_app_key_name else "")
        + render_for_signing(params[key]) for key in sorted(params)
    )
    source = app_secret + PATH + joined + app_secret
    sign = hmac.new(app_secret.encode("utf-8"), source.encode("utf-8"), hashlib.sha256)
    return {**params, "sign": sign.hexdigest().upper()}


def request_page(app_key, app_secret, data):
    payload = _request_page(app_key, app_secret, data, include_app_key_name=True)
    if isinstance(payload, dict) and str(payload.get("code")) == "11006":
        return _request_page(app_key, app_secret, data, include_app_key_name=False)
    return payload


def _request_page(app_key, app_secret, data, *, include_app_key_name):
    request = Request(
        ORIGIN + PATH,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
        data=json.dumps(make_body(app_key, app_secret, data, include_app_key_name=include_app_key_name), ensure_ascii=False).encode("utf-8"),
        method="POST",
    )
    try:
        # Never forward a signed request to another endpoint.
        with build_opener(NoRedirect()).open(request, timeout=20) as response:
            payload = response.read(MAX_RESPONSE + 1)
    except HTTPError as exc:
        raise LingxingError(f"Lingxing returned HTTP {exc.code}.") from None
    except (URLError, TimeoutError, OSError):
        raise LingxingError("Could not reach Lingxing over HTTPS. Check the network and retry.") from None
    if len(payload) > MAX_RESPONSE:
        raise LingxingError("Response too large. Retry with a smaller --size.")
    try:
        return json.loads(payload)
    except (ValueError, UnicodeError):
        raise LingxingError("Lingxing did not return valid JSON.") from None


def unpack_products(payload):
    if not isinstance(payload, dict):
        raise LingxingError("Unexpected response envelope.")
    code = str(payload.get("code", ""))
    if code not in {"0", "0000", "00000", "000000", "200", "SUCCESS"}:
        safe_code = code if re.fullmatch(r"[0-9]{1,10}", code) else "(missing or unrecognized)"
        hints = {
            "11002": "Check the Windows clock.", "11005": "Check the App Key.",
            "11006": "The signature did not match.", "11008": "No API permission.",
        }
        raise LingxingError(f"Lingxing business code {safe_code}. {hints.get(code, '')}".rstrip())
    data = payload.get("data")
    total = data.get("total") if isinstance(data, dict) else None
    if isinstance(data, dict):
        rows = next((data[k] for k in ("records", "list", "rows", "items", "dataList")
                     if isinstance(data.get(k), list)), None)
    else:
        rows = data
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise LingxingError("The API returned success, but the product pagination format is unrecognized.")
    return code, rows, total if type(total) is int and total >= 0 else None


def summarize(payload):
    code, rows, total = unpack_products(payload)
    fields = {k for row in rows for k, v in row.items() if v is not None and v != "" and v != []}
    return (
        code, len(rows), total,
        {group: [field for field in keys if field in fields] for group, keys in FIELD_GROUPS.items()},
    )


def fetch_catalog(app_key, app_secret, *, page_size=100, max_pages=50):
    """Fetch until the reported total or a short page; fail on partial scans."""
    rows = []
    fingerprints = set()
    expected_total = None
    started = time.monotonic()
    for current in range(1, max_pages + 1):
        if time.monotonic() - started > 25:
            raise LingxingError("SKU 拉取超时，未生成预览；请稍后重试。")
        _, batch, reported = unpack_products(request_page(app_key, app_secret, {"current": current, "size": page_size}))
        if expected_total is not None and reported is not None and reported != expected_total:
            raise LingxingError("拉取期间领星商品总数变化，请重新拉取。")
        if reported is not None:
            expected_total = reported
        fingerprint = hashlib.sha256(json.dumps(batch, ensure_ascii=False, sort_keys=True).encode()).digest()
        if batch and fingerprint in fingerprints:
            raise LingxingError("领星返回了重复分页，未生成预览。")
        fingerprints.add(fingerprint)
        rows.extend(batch)
        if expected_total is not None:
            if len(rows) == expected_total:
                return rows, current
            if len(rows) > expected_total or not batch:
                raise LingxingError("分页记录数量与领星总数不一致，未生成预览。")
        elif len(batch) < page_size:
            return rows, current
    raise LingxingError("商品超过单次预览的分页上限，未生成不完整的结果。")


def configured_credentials():
    return os.getenv("LINGXING_WMS_APP_KEY", "").strip(), os.getenv("LINGXING_WMS_APP_SECRET", "").strip()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Preview one SKU page; no database or files are written.")
    parser.add_argument("--sku", help="Optional exact SKU for a small comparison")
    parser.add_argument("--size", type=int, default=5, choices=range(1, 21), metavar="1..20")
    parser.add_argument("--serve", action="store_true", help="After the smoke test, open a local-only development server on port 8011")
    parser.add_argument("--json", action="store_true", help="Print one exact SKU record as JSON")
    args = parser.parse_args(argv)
    if args.json and (not args.sku or not args.sku.strip() or "," in args.sku or args.serve):
        parser.error("--json requires one exact --sku and cannot be used with --serve")
    data = {"current": 1, "size": args.size}
    if args.sku:
        data = {"sku": args.sku.strip(), **data}
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            key = os.getenv("LINGXING_WMS_APP_KEY") or getpass.getpass("Lingxing App Key (hidden): ")
            secret = os.getenv("LINGXING_WMS_APP_SECRET") or getpass.getpass("Lingxing App Secret (hidden): ")
        payload = request_page(key.strip(), secret.strip(), data)
        if args.json:
            _, rows, _ = unpack_products(payload)
            exact = [row for row in rows if row.get("sku") == args.sku.strip()]
            if len(exact) != 1:
                raise LingxingError(f"Expected one exact SKU record; found {len(exact)} on the returned page.")
            print(json.dumps(exact[0], ensure_ascii=True, indent=2))
            return 0
        code, count, total, coverage = summarize(payload)
    except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        print("Use an interactive terminal to enter the credentials securely.", file=sys.stderr)
        return 2
    except LingxingError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(f"API code: {code}; product rows on page: {count}; total: {total if total is not None else 'not reported'}")
    if count:
        for group, fields in coverage.items():
            print(f"{group}: {', '.join(fields) if fields else 'not found in sample'}")
    print("Read-only preview; no WMS data written.", flush=True)
    if args.serve:
        if not count:
            print("No SKU was returned. Verify the credentials and filter before starting the preview.", file=sys.stderr)
            return 1
        env = os.environ.copy()
        env.update(LINGXING_WMS_APP_KEY=key.strip(), LINGXING_WMS_APP_SECRET=secret.strip())
        print("Open http://127.0.0.1:8011/products/ after the server starts.", flush=True)
        try:
            return subprocess.call(
                [sys.executable, "manage.py", "runserver", "127.0.0.1:8011", "--noreload"], env=env,
            )
        except KeyboardInterrupt:
            return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
