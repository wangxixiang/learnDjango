"""Request-local actor context used by audited WMS models."""

from contextvars import ContextVar
from contextlib import contextmanager


_current_audit_user = ContextVar("current_audit_user", default=None)
_operation_log_write_enabled = ContextVar("operation_log_write_enabled", default=False)


def get_current_audit_user():
    user = _current_audit_user.get()
    return user if user is not None and getattr(user, "is_authenticated", False) else None


def set_current_audit_user(user):
    if user is not None and not getattr(user, "is_authenticated", False):
        user = None
    return _current_audit_user.set(user)


def reset_current_audit_user(token):
    _current_audit_user.reset(token)


def operation_log_write_allowed():
    return _operation_log_write_enabled.get()


@contextmanager
def _operation_log_write_context():
    token = _operation_log_write_enabled.set(True)
    try:
        yield
    finally:
        _operation_log_write_enabled.reset(token)
