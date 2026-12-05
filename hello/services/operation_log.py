from hello.models import OperationLog


def create_operation_log(
    operation_type,
    module,
    object_type,
    object_id,
    object_code,
    description,
    operator=None,
    details=None,
    before_state=None,
    after_state=None,
):
    """创建并返回一条操作日志记录。"""
    if details is None:
        details = {}

    operation_log = OperationLog.objects.create(
        operation_type=operation_type,
        module=module,
        object_type=object_type,
        object_id=object_id,
        object_code=object_code,
        description=description,
        operator=operator,
        details=details,
        before_state=before_state or {},
        after_state=after_state or {},
    )
    return operation_log
