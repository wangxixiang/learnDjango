import re

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _


class WMSPasswordComplexityValidator:
    def validate(self, password, user=None):
        if not re.search(r"[A-Z]", password):
            raise ValidationError(
                _("密码必须至少包含一个大写英文字母。"),
                code="password_no_uppercase",
            )
        if not re.search(r"[a-z]", password):
            raise ValidationError(
                _("密码必须至少包含一个小写英文字母。"),
                code="password_no_lowercase",
            )
        if not re.search(r"[0-9]", password):
            raise ValidationError(
                _("密码必须至少包含一个数字。"),
                code="password_no_digit",
            )

    def get_help_text(self):
        return _("密码至少 12 位，并包含大写字母、小写字母和数字。")
