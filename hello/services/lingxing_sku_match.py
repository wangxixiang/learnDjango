"""Compare a Lingxing SKU preview without changing local customers or products."""
from collections import defaultdict
import re

TRAILING_CODE = re.compile(r"(?:\(\s*([A-Za-z0-9][A-Za-z0-9_-]*)\s*\)|（\s*([A-Za-z0-9][A-Za-z0-9_-]*)\s*）)\s*$")

LEADING_CODE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_-]*)\s*(?:\([^()（）]+\)|（[^()（）]+）)\s*$")

def customer_code_index(customers):
    index = defaultdict(set)
    names = {}
    for customer_id, label, name in customers:
        names[customer_id] = name
        code = (label or "").strip()
        if not code:
            continue
        index[code.upper()].add(customer_id)
        match = TRAILING_CODE.search(code)
        if match:
            index[(match.group(1) or match.group(2)).upper()].add(customer_id)
        match = LEADING_CODE.fullmatch(code)
        if match:
            index[match.group(1).upper()].add(customer_id)
    return index, names


def summarize_catalog_match(rows, customers, products):
    index, _ = customer_code_index((customer_id, label, "") for customer_id, label in customers)
    existing = {(customer_id, sku.strip()) for customer_id, sku in products}
    counts = dict(matched=0, new_candidates=0, missing=0, unknown_customer=0, conflicts=0, duplicates=0)
    conflict_codes = set()
    unmatched = defaultdict(list)
    seen = set()
    for row in rows:
        code = row.get("customerCode")
        sku = row.get("sku")
        if not isinstance(code, str) or not code.strip() or not isinstance(sku, str) or not sku.strip():
            counts["missing"] += 1
            continue
        code, sku = code.strip().upper(), sku.strip()
        if (code, sku) in seen:
            counts["duplicates"] += 1
            continue
        seen.add((code, sku))
        candidates = index.get(code, set())
        if len(candidates) > 1:
            counts["conflicts"] += 1
            conflict_codes.add(code)
        elif not candidates:
            counts["unknown_customer"] += 1
            name = row.get("productName")
            unmatched[code].append({"sku": sku, "name": name.strip() if isinstance(name, str) else ""})
        elif (next(iter(candidates)), sku) in existing:
            counts["matched"] += 1
        else:
            counts["new_candidates"] += 1
    groups = [
        {"code": code, "count": len(items), "items": sorted(items, key=lambda item: item["sku"])}
        for code, items in sorted(unmatched.items(), key=lambda pair: (-len(pair[1]), pair[0]))
    ]
    return {**counts, "conflict_codes": sorted(conflict_codes), "unmatched_groups": groups}
