from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from unittest.mock import patch
from hello.tests.management_utils import grant_wms_access
from hello.models import (
    Customer,
    InboundItem,
    InboundOrderStatus,
    Inventory,
    InventoryStatus,
    InventoryTransaction,
    InventoryTransactionSource,
    InventoryTransactionType,
    Location,
    Product,
    CustomerProduct,
    Warehouse,
    InboundOrder,
    OperationLog,
)


class InboundReceiveTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="inbound_receive_user",
            password="test-password",
        )
        self.user.wms_profile.user_type = "NORMAL_USER"
        self.user.wms_profile.save(update_fields=["user_type"])
        self.client.force_login(self.user)

        # 1. 创建测试客户
        self.customer = Customer.objects.create(name="测试客户")

        # 2. 创建标准商品
        self.product = Product.objects.create(
            barcode="TEST-BARCODE-001",
            name="测试商品",
            weight=1000,
        )

        # 3. 创建客户商品
        self.customer_product = CustomerProduct.objects.create(
            customer=self.customer,
            product=self.product,
            customer_sku="TEST-SKU-001",
            name="测试客户商品",
        )

        # 4. 创建仓库
        self.warehouse = Warehouse.objects.create(name="测试仓库",code="TEST-RECEIVE",warehouse_type="OWNED",country="CN",postal_code="00000",city="Test",street_address="Test 1")
        grant_wms_access(self.user, self.warehouse, "view_inbound_orders", "create_inbound_orders", "edit_inbound_orders", "receive_inbound_orders")

        # 5. 创建入库单
        self.order = InboundOrder.objects.create(
            code="TEST-IN-001",
            customer=self.customer,
            warehouse=self.warehouse,
            status=InboundOrderStatus.DRAFT,
        )

        # 6. 创建入库单明细
        self.item = InboundItem.objects.create(
            inbound_order=self.order,
            customer_product=self.customer_product,
            quantity=1,
        )

        # 7. 创建库位
        self.location = Location.objects.create(
            warehouse=self.warehouse,
            code="RECEIVING-01",
        )

    def test_regular_receive(self):

        beforeInventoryTransactionCount = InventoryTransaction.objects.all().count()
        # 1. 发送收货请求
        response = self.client.post(reverse("inbound_receive", args=[self.order.id]))
        self.assertEqual(response.url, reverse("inbound_detail", args=[self.order.id]))
        afterInventoryCount = Inventory.objects.get(
            location=self.location,
            customer_product=self.order.items.first().customer_product,
            status=InventoryStatus.AVAILABLE,
        ).quantity

        afterInventoryTransactionCount = InventoryTransaction.objects.all().count()
        # 从数据库重新读取数据，更新当前 self.order 对象的字段值
        self.order.refresh_from_db()

        # 2. 检查响应状态码是否为302（重定向）
        self.assertEqual(response.status_code, 302)
        # 3. 检查入库单状态是否已更新为已收货
        self.assertEqual(
            self.order.items.first().quantity,
            afterInventoryCount,
        )
        self.assertEqual(1, afterInventoryTransactionCount)
        self.assertEqual(self.order.status, InboundOrderStatus.RECEIVED)

        inventory = Inventory.objects.get(
            location=self.location,
            customer_product=self.customer_product,
            status=InventoryStatus.AVAILABLE,
        )
        self.assertEqual(inventory.quantity, self.item.quantity)

        inventory_transaction = InventoryTransaction.objects.get(
            source=InventoryTransactionSource.INBOUND_ORDER,
            source_foreign_id=self.order.id,
        )
        self.assertEqual(inventory_transaction.customer_product, self.customer_product)
        self.assertEqual(inventory_transaction.quantity, self.item.quantity)
        self.assertEqual(inventory_transaction.type, InventoryTransactionType.INBOUND)
        self.assertEqual(inventory_transaction.source, InventoryTransactionSource.INBOUND_ORDER)
        self.assertEqual(inventory_transaction.source_foreign_id, self.order.id)
        self.assertEqual(inventory_transaction.location, self.location)

        detail_response = self.client.get(response.url)
        self.assertEqual(detail_response.status_code, 200)
        self.assertContains(detail_response, f"入库单 {self.order.code} 已收货成功！")
        self.assertContains(detail_response, "alert-success")
        self.assertContains(detail_response, "data-wms-return-to-list")

    def test_receive_creates_missing_receiving_location(self):
        self.location.delete()

        response = self.client.post(reverse("inbound_receive", args=[self.order.id]))

        self.assertEqual(response.status_code, 302)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, InboundOrderStatus.RECEIVED)
        location = Location.objects.get(warehouse=self.warehouse, code="RECEIVING-01")
        inventory = Inventory.objects.get(
            location=location,
            customer_product=self.customer_product,
            status=InventoryStatus.AVAILABLE,
        )
        self.assertEqual(inventory.quantity, self.item.quantity)

    def test_receive_with_duplicate(self):
        # 1. 发送第一次收货请求
        response1 = self.client.post(reverse("inbound_receive", args=[self.order.id]))
        self.assertEqual(response1.url, reverse("inbound_detail", args=[self.order.id]))
        # 2. 发送第二次收货请求
        first_detail_response = self.client.get(response1.url)
        self.assertEqual(first_detail_response.status_code, 200)
        response2 = self.client.post(reverse("inbound_receive", args=[self.order.id]))
        self.assertEqual(response2.url, reverse("inbound_detail", args=[self.order.id]))
        second_detail_response = self.client.get(response2.url)
        self.assertEqual(second_detail_response.status_code, 200)
        self.assertContains(second_detail_response, "该入库单已处理，不能重复收货。")
        self.assertContains(second_detail_response, "alert-warning")

        # 从数据库重新读取数据，更新当前 self.order 对象的字段值
        self.order.refresh_from_db()
        afterInventoryTransactionCount = InventoryTransaction.objects.all().count()
        self.assertEqual(1, afterInventoryTransactionCount)
        afterInventoryCount = Inventory.objects.get(
            location=self.location,
            customer_product=self.order.items.first().customer_product,
            status=InventoryStatus.AVAILABLE,
        ).quantity
        self.assertEqual(1, afterInventoryCount)

        # 3. 检查第一次响应状态码是否为302（重定向）
        self.assertEqual(response1.status_code, 302)
        # 4. 检查第二次响应状态码是否为400（错误请求）,代码里捕获异常了。
        self.assertEqual(response2.status_code, 302)
        # 5. 检查入库单状态是否仍为已收货
        self.assertEqual(self.order.status, InboundOrderStatus.RECEIVED)
        self.assertEqual(
            InventoryTransaction.objects.get().location,
            self.location,
        )
        self.assertEqual(
            InventoryTransaction.objects.filter(
                source=InventoryTransactionSource.INBOUND_ORDER,
                source_foreign_id=self.order.id,
            ).count(),
            1,
        )
        self.assertEqual(
            OperationLog.objects.filter(
                object_type="InboundOrder",
                object_id=self.order.id,
                operation_type="INBOUND_RECEIVE",
            ).count(),
            1,
        )

    # 测试mock patch，模拟库存流水创建失败，确保事务回滚
    def test_receive_rolls_back_when_inventory_transaction_creation_fails(self):
        inventory = Inventory.objects.create(
            location=self.location,
            customer_product=self.customer_product,
            quantity=5,
            status=InventoryStatus.AVAILABLE,
        )
        transaction_count_before = InventoryTransaction.objects.count()
        #       # 模拟库存流水创建失败，抛出异常
        with patch(
            # 路径为 hello/views.py 中的 InventoryTransaction.create 方法
            "hello.views.InventoryTransaction.objects.create",
            # side_effect 参数指定了一个异常，当调用该方法时会抛出这个异常
            side_effect=RuntimeError("Simulated inventory transaction failure"),
        ) as create_transaction:
            # 使用 assertRaises 上下文管理器来捕获异常，确保在事务中抛出异常时，事务会回滚
            with self.assertRaises(RuntimeError):
                self.client.post(reverse("inbound_receive", args=[self.order.id]))
            create_transaction.assert_called_once()

        inventory.refresh_from_db()
        self.order.refresh_from_db()

        self.assertEqual(inventory.quantity, 5)
        self.assertEqual(InventoryTransaction.objects.count(), transaction_count_before)
        self.assertEqual(self.order.status, InboundOrderStatus.DRAFT)
        self.assertEqual(Inventory.objects.count(), 1)
        self.assertFalse(
            OperationLog.objects.filter(
                object_type="InboundOrder",
                object_id=self.order.id,
            ).exists()
        )

    def test_regular_receive_creates_operation_log(self):
        self.client.post(reverse("inbound_receive", args=[self.order.id]))

        operation_logs = OperationLog.objects.filter(
            object_type="InboundOrder",
            object_id=self.order.id,
        )
        self.assertEqual(operation_logs.count(), 1)

        operation_log = operation_logs.get()
        self.assertEqual(operation_log.operation_type, "INBOUND_RECEIVE")
        self.assertEqual(operation_log.module, "INBOUND")
        self.assertEqual(operation_log.object_type, "InboundOrder")
        self.assertEqual(operation_log.object_id, self.order.id)
        self.assertEqual(operation_log.object_code, self.order.code)
        self.assertEqual(operation_log.operator_id, self.user.id)
        self.assertEqual(
            operation_log.details,
            {"items_count": 1, "total_quantity": 1},
        )

    def test_receive_rolls_back_when_operation_log_creation_fails(self):
        with patch(
            "hello.views.create_operation_log",
            side_effect=RuntimeError("Simulated operation log creation failure"),
        ) as create_log:
            with self.assertRaises(RuntimeError):
                self.client.post(reverse("inbound_receive", args=[self.order.id]))
            create_log.assert_called_once()

        self.order.refresh_from_db()

        self.assertEqual(self.order.status, InboundOrderStatus.DRAFT)
        self.assertEqual(Inventory.objects.count(), 0)
        self.assertEqual(InventoryTransaction.objects.count(), 0)
        self.assertEqual(OperationLog.objects.count(), 0)
