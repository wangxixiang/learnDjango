from django.db import models
from django.conf import settings

# =========================
# 1. Customer 客户
# =========================


class Customer(models.Model):
    id = models.BigAutoField(primary_key=True)
    name = models.CharField(max_length=100)

    def __str__(self):
        return self.name


# =========================
# 2. Product 标准商品
# =========================


class Product(models.Model):
    id = models.BigAutoField(primary_key=True)
    barcode = models.CharField(max_length=50, blank=True)
    name = models.CharField(max_length=200)
    weight = models.BigIntegerField(help_text="单位：g")

    def __str__(self):
        return self.name


# =========================
# 3. CustomerProduct 客户商品
# =========================


class CustomerProduct(models.Model):
    id = models.BigAutoField(primary_key=True)

    customer = models.ForeignKey(
        Customer, on_delete=models.PROTECT, related_name="products"
    )

    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, related_name="customer_products"
    )

    customer_sku = models.CharField(max_length=100)
    name = models.CharField(max_length=200)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["customer", "customer_sku"], name="unique_customer_sku"
            )
        ]

    def __str__(self):
        return f"{self.customer.name} - {self.customer_sku}"


# =========================
# 4. Warehouse 仓库
# =========================


class Warehouse(models.Model):
    id = models.BigAutoField(primary_key=True)
    name = models.CharField(max_length=100)

    def __str__(self):
        return self.name


# =========================
# 5. Location 库位
# =========================


class Location(models.Model):
    id = models.BigAutoField(primary_key=True)

    code = models.CharField(max_length=100)

    warehouse = models.ForeignKey(
        Warehouse, on_delete=models.PROTECT, related_name="locations"
    )

    priority = models.IntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["warehouse", "code"], name="unique_warehouse_location"
            )
        ]

    def __str__(self):
        return f"{self.warehouse.name} - {self.code}"


# =========================
# 6. Inventory 库存
# =========================


class InventoryStatus(models.IntegerChoices):
    AVAILABLE = 1, "可用"
    HOLD = 2, "冻结"
    DAMAGED = 3, "损坏"


# models.IntegerChoices：定义一组整数状态选项，不会创建独立数据库表。
class InboundOrderStatus(models.IntegerChoices):
    DRAFT = 1
    EXPECTED = 2
    RECEIVING = 3
    RECEIVED = 4
    CLOSED = 5
    CANCELLED = 6


# models.Model：定义数据库中的一张表
class Inventory(models.Model):
    id = models.BigAutoField(primary_key=True)

    location = models.ForeignKey(
        Location, on_delete=models.PROTECT, related_name="inventories"
    )

    customer_product = models.ForeignKey(
        CustomerProduct, on_delete=models.PROTECT, related_name="inventories"
    )

    quantity = models.PositiveIntegerField(default=0)

    status = models.SmallIntegerField(
        choices=InventoryStatus.choices, default=InventoryStatus.AVAILABLE
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["location", "customer_product", "status"],
                name="unique_inventory",
            )
        ]

    def __str__(self):
        return f"{self.customer_product.customer_sku} - {self.location.code}"


# =========================
# 7. InboundOrder 入库单
# =========================
# DRAFT
# 程序代码使用
# 含义清晰，方便编写业务逻辑

# 1
# 数据库存储
# 保存实际的状态值

# 草稿
# 页面展示
# 仓库员工能够直接看懂


class InboundStatus(models.IntegerChoices):
    DRAFT = 1, "草稿"
    EXPECTED = 2, "预计到货"
    RECEIVING = 3, "收货中"
    RECEIVED = 4, "已收货"
    CLOSED = 5, "已关闭"
    CANCELLED = 6, "已取消"


class InboundOrder(models.Model):
    id = models.BigAutoField(primary_key=True)

    code = models.CharField(max_length=100)

    warehouse = models.ForeignKey(
        Warehouse, on_delete=models.PROTECT, related_name="inbound_orders"
    )

    customer = models.ForeignKey(
        Customer, on_delete=models.PROTECT, related_name="inbound_orders"
    )

    status = models.SmallIntegerField(
        choices=InboundStatus.choices, default=InboundStatus.DRAFT
    )

    def __str__(self):
        return self.code


# =========================
# 8. InboundItem 入库明细
# =========================


class InboundItem(models.Model):
    id = models.BigAutoField(primary_key=True)

    inbound_order = models.ForeignKey(
        InboundOrder, on_delete=models.CASCADE, related_name="items"
    )

    customer_product = models.ForeignKey(
        CustomerProduct, on_delete=models.PROTECT, related_name="inbound_items"
    )

    quantity = models.PositiveIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["inbound_order", "customer_product"],
                name="unique_inbound_order_product",
            )
        ]

    def __str__(self):
        return f"{self.inbound_order.code} - {self.customer_product.customer_sku}"


# =========================
# 9. OutboundOrder 出库单
# =========================


class OutboundStatus(models.IntegerChoices):
    DRAFT = 1, "草稿"
    RELEASED = 2, "已释放"
    PICKING = 3, "拣货中"
    PICKED = 4, "已拣货"
    PACKING = 5, "打包中"
    SHIPPED = 6, "已发货"
    CANCELLED = 7, "已取消"


class OutboundOrder(models.Model):
    id = models.BigAutoField(primary_key=True)

    code = models.CharField(max_length=100)

    warehouse = models.ForeignKey(
        Warehouse, on_delete=models.PROTECT, related_name="outbound_orders"
    )

    customer = models.ForeignKey(
        Customer, on_delete=models.PROTECT, related_name="outbound_orders"
    )

    status = models.SmallIntegerField(
        choices=OutboundStatus.choices, default=OutboundStatus.DRAFT
    )

    def __str__(self):
        return self.code


# =========================
# 10. OutboundItem 出库明细
# =========================


class OutboundItem(models.Model):
    id = models.BigAutoField(primary_key=True)

    outbound_order = models.ForeignKey(
        OutboundOrder, on_delete=models.CASCADE, related_name="items"
    )

    customer_product = models.ForeignKey(
        CustomerProduct, on_delete=models.PROTECT, related_name="outbound_items"
    )

    quantity = models.PositiveIntegerField()

    def __str__(self):
        return f"{self.outbound_order.code} - {self.customer_product.customer_sku}"


# =========================
# 11. InventoryTransaction 库存流水
# =========================


class InventoryTransactionType(models.IntegerChoices):
    INBOUND = 1, "入库增加"
    OUTBOUND = 2, "出库减少"
    STOCK_LOSS = 3, "盘亏"
    STOCK_GAIN = 4, "盘盈"


class InventoryTransactionSource(models.IntegerChoices):
    INBOUND_ORDER = 1, "入库单"
    OUTBOUND_ORDER = 2, "出库单"
    STOCKTAKE = 3, "盘点"


class InventoryTransaction(models.Model):
    id = models.BigAutoField(primary_key=True)

    customer_product = models.ForeignKey(
        CustomerProduct, on_delete=models.PROTECT, related_name="inventory_transactions"
    )

    quantity = models.IntegerField(help_text="正数表示增加，负数表示减少")

    type = models.SmallIntegerField(choices=InventoryTransactionType.choices)

    source = models.SmallIntegerField(choices=InventoryTransactionSource.choices)

    source_foreign_id = models.BigIntegerField()

    location = models.ForeignKey(
        Location, on_delete=models.PROTECT, related_name="inventory_transactions"
    )

    def __str__(self):
        return f"{self.customer_product.customer_sku} - {self.quantity}"


# =========================
# 12. OperationLog 操作日志
# =========================


class OperationLog(models.Model):
    """记录用户对业务对象执行的操作，便于追踪和审计。"""

    id = models.BigAutoField(primary_key=True)

    # 执行操作的用户；用户被删除后保留日志记录。
    operator = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="operation_logs",
    )

    # 操作类型及其所属业务模块。
    operation_type = models.CharField(max_length=50)
    module = models.CharField(max_length=30)

    # 被操作对象的模型类型、数据库主键和业务编码。
    object_type = models.CharField(max_length=50)
    object_id = models.BigIntegerField()
    object_code = models.CharField(max_length=100)

    # 面向用户的操作摘要及额外结构化信息。
    description = models.CharField(max_length=255)
    details = models.JSONField(default=dict)

    # 日志创建时间，由数据库模型自动写入。
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.object_code} - {self.operation_type}"
