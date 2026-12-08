from django.contrib.auth import get_user_model
from django.test import TestCase

from hello.models import OperationLog, Warehouse
from hello.services.operation_log import create_operation_log


class CreateOperationLogTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="operation_log_user",
            password="test-password",
        )
        self.warehouse = Warehouse.objects.create(
            name="Operation Log Warehouse", code="OPLOG-1", warehouse_type="OWNED",
            country="DE", postal_code="10115", city="Berlin", street_address="Test 1",
        )

    def test_create_operation_log_with_all_parameters(self):
        details = {"old_status": "draft", "new_status": "confirmed"}

        result = create_operation_log(
            operation_type="INBOUND_RECEIVE",
            module="INBOUND",
            object_type="InboundOrder",
            object_id=42,
            object_code="IN-2026-001",
            description="更新入库单状态",
            operator=self.user,
            details=details,
            before_state={"warehouse_id": self.warehouse.pk},
            after_state={"warehouse_id": self.warehouse.pk},
            scope_type="WAREHOUSE",
            warehouse_ids=[self.warehouse.pk],
        )

        saved_log = OperationLog.objects.get(pk=result.pk)
        self.assertIsInstance(result, OperationLog)
        self.assertEqual(saved_log.operation_type, "INBOUND_RECEIVE")
        self.assertEqual(saved_log.module, "INBOUND")
        self.assertEqual(saved_log.object_type, "InboundOrder")
        self.assertEqual(saved_log.object_id, 42)
        self.assertEqual(saved_log.object_code, "IN-2026-001")
        self.assertEqual(saved_log.description, "更新入库单状态")
        self.assertEqual(saved_log.operator_id, self.user.pk)
        self.assertEqual(saved_log.details, details)

    def test_details_defaults_to_empty_dict(self):
        result = create_operation_log(
            operation_type="INBOUND_RECEIVE",
            module="INBOUND",
            object_type="InboundOrder",
            object_id=7,
            object_code="INV-007",
            description="创建库存记录",
            operator=self.user,
            before_state={"warehouse_id": self.warehouse.pk},
            after_state={"warehouse_id": self.warehouse.pk},
            scope_type="WAREHOUSE",
            warehouse_ids=[self.warehouse.pk],
        )

        saved_log = OperationLog.objects.get(pk=result.pk)
        self.assertEqual(saved_log.details, {})

    def test_operator_defaults_to_none(self):
        result = create_operation_log(
            operation_type="INBOUND_RECEIVE",
            module="INBOUND",
            object_type="InboundOrder",
            object_id=9,
            object_code="OUT-009",
            description="删除出库单",
            before_state={"warehouse_id": self.warehouse.pk},
            after_state={"warehouse_id": self.warehouse.pk},
            scope_type="WAREHOUSE",
            warehouse_ids=[self.warehouse.pk],
        )

        saved_log = OperationLog.objects.get(pk=result.pk)
        self.assertIsNone(saved_log.operator_id)
