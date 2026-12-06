"""Request-local actor context used by audited WMS models."""

from contextvars import ContextVar


_current_audit_user = ContextVar("current_audit_user", default=None)


def get_current_audit_user():
    user = _current_audit_user.get()
    return user if user is not None and getattr(user, "is_authenticated", False) else None


def set_current_audit_user(user):
    if user is not None and not getattr(user, "is_authenticated", False):
        user = None
    return _current_audit_user.set(user)


def reset_current_audit_user(token):
    _current_audit_user.reset(token)
