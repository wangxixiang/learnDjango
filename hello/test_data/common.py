import re
import secrets
from datetime import datetime


MAX_GENERATION_COUNT = 10000


def validate_prefix(prefix, count):
    prefix = prefix.strip()
    if not prefix:
        raise ValueError("Prefix cannot be empty.")
    if not re.fullmatch(r"[A-Za-z0-9-]+", prefix):
        raise ValueError("Prefix may contain only letters, numbers, and hyphens.")
    if "TEST" not in prefix.upper():
        raise ValueError("Prefix must contain the TEST marker.")
    sequence_length = max(4, len(str(count)))
    largest_code_length = len(prefix) + 1 + 15 + 1 + sequence_length
    if largest_code_length > 100:
        raise ValueError("Prefix is too long for the InboundOrder code field.")
    return prefix


def make_batch_id():
    return f"{datetime.now().strftime('%Y%m%d')}-{secrets.token_hex(3).upper()}"


def make_codes(prefix, batch_id, count):
    return [f"{prefix}-{batch_id}-{index:04d}" for index in range(1, count + 1)]
