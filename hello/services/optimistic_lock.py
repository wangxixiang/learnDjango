from django.core.exceptions import ValidationError
from django.db import OperationalError, transaction
from django.db.models import F

@transaction.atomic
def compare_and_swap(model, pk, expected_version, updates, state_filters=None):
    filters={"pk":pk,"version":expected_version}; filters.update(state_filters or {})
    try:
        changed=model.objects.filter(**filters).update(**updates,version=F("version")+1)
    except OperationalError as exc:
        if "locked" in str(exc).lower() or "busy" in str(exc).lower():
            raise ValidationError("数据库正忙，请稍后刷新并重试；未保存任何更改。") from exc
        raise
    if changed != 1:
        raise ValidationError("记录已被其他用户修改或状态已变化，请刷新后重试。")
