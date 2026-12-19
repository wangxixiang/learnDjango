from django.db import models
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone

from hello.audit_context import get_current_audit_user, operation_log_write_allowed


class AuditQuerySet(models.QuerySet):
    """Keep actor and modification time consistent for bulk ORM writes."""

    def update(self, **kwargs):
        field_names = {field.name for field in self.model._meta.concrete_fields}
        actor = get_current_audit_user()
        if "updated_at" in field_names:
            kwargs.setdefault("updated_at", timezone.now())
        if actor is not None and "updated_by" in field_names:
            kwargs.setdefault("updated_by", actor)
        return super().update(**kwargs)

    def bulk_create(self, objs, *args, **kwargs):
        objs = list(objs)
        actor = get_current_audit_user()
        if actor is not None:
            field_names = {field.name for field in self.model._meta.concrete_fields}
            for obj in objs:
                if "created_by" in field_names and obj.created_by_id is None:
                    obj.created_by = actor
                if "updated_by" in field_names and obj.updated_by_id is None:
                    obj.updated_by = actor
        return super().bulk_create(objs, *args, **kwargs)

    def bulk_update(self, objs, fields, *args, **kwargs):
        field_names = {field.name for field in self.model._meta.concrete_fields}
        actor = get_current_audit_user()
        fields = list(fields)
        if "updated_at" in field_names:
            now = timezone.now()
            for obj in objs:
                obj.updated_at = now
            if "updated_at" not in fields:
                fields.append("updated_at")
        if actor is not None and "updated_by" in field_names:
            for obj in objs:
                obj.updated_by = actor
            if "updated_by" not in fields:
                fields.append("updated_by")
        return super().bulk_update(objs, fields, *args, **kwargs)


class AuditManager(models.Manager.from_queryset(AuditQuerySet)):
    pass


class AuditedModel(models.Model):
    """Mutable WMS records with standard creator/modifier metadata."""

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True)

    objects = AuditManager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        actor = get_current_audit_user()
        if actor is not None:
            if self._state.adding and self.created_by_id is None:
                self.created_by = actor
            self.updated_by = actor
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            update_fields = set(update_fields)
            update_fields.add("updated_at")
            if actor is not None:
                update_fields.add("updated_by")
            kwargs["update_fields"] = update_fields
        return super().save(*args, **kwargs)


class CreatedAuditedModel(models.Model):
    """Creation metadata for append-only records such as logs and stock ledger rows."""

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True)

    objects = AuditManager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if self._state.adding and self.created_by_id is None:
            actor = get_current_audit_user() or getattr(self, "operator", None)
            if actor is not None and getattr(actor, "is_authenticated", False):
                self.created_by = actor
        return super().save(*args, **kwargs)

# =========================
# 1. Customer 客户
# =========================


class Customer(AuditedModel):
    id = models.BigAutoField(primary_key=True)
    code = models.CharField(max_length=50, unique=True, null=True, blank=True, verbose_name="客户编码")
    name = models.CharField(max_length=100)

    def __str__(self):
        return f"{self.code} - {self.name}" if self.code else self.name


# =========================
# 2. Product 标准商品
# =========================


class Product(AuditedModel):
    id = models.BigAutoField(primary_key=True)
    barcode = models.CharField(max_length=50, blank=True)
    name = models.CharField(max_length=200)
    weight = models.BigIntegerField(help_text="单位：g")

    def __str__(self):
        return self.name


# =========================
# 3. CustomerProduct 客户商品
# =========================


class CustomerProduct(AuditedModel):
    class DangerousGoodsType(models.TextChoices):
        GENERAL = "GENERAL", "普货(非危险品)"
        BUILT_IN_BATTERY = "BUILT_IN_BATTERY", "内置电池(电池不可拆)"
        ACCOMPANYING_BATTERY = "ACCOMPANYING_BATTERY", "配套电池(电池可拆卸)"
        BATTERY_ONLY = "BATTERY_ONLY", "纯电池"
        LIQUID = "LIQUID", "液体"
        PASTE = "PASTE", "膏体"
        POWDER = "POWDER", "粉末"
        MAGNETIC = "MAGNETIC", "带磁"

    id = models.BigAutoField(primary_key=True)

    customer = models.ForeignKey(
        Customer, on_delete=models.PROTECT, related_name="products"
    )

    product = models.ForeignKey(
        Product, on_delete=models.PROTECT, related_name="customer_products"
    )

    customer_sku = models.CharField(max_length=100)
    name = models.CharField(max_length=200)
    product_barcode = models.CharField(max_length=100, blank=True, default="")
    oms_length = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    oms_width = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    oms_height = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    oms_weight = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    wms_length = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    wms_width = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    wms_height = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    wms_weight = models.DecimalField(max_digits=12, decimal_places=3, null=True, blank=True)
    declared_name_zh = models.CharField(max_length=255, blank=True, default="")
    declared_name_en = models.CharField(max_length=255, blank=True, default="")
    hscode = models.CharField(max_length=32, blank=True, default="")
    declared_price = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)
    currency = models.CharField(max_length=3, blank=True, default="")
    country_code_of_origin = models.CharField(max_length=3, blank=True, default="")
    dangerous_goods_type = models.CharField(
        max_length=32, choices=DangerousGoodsType.choices, blank=True, default=""
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["customer", "customer_sku"], name="unique_customer_sku"
            )
        ]

    def __str__(self):
        return f"{self.customer.name} - {self.customer_sku}"


class CustomerProductFNSKU(AuditedModel):
    customer_product = models.ForeignKey(
        CustomerProduct, on_delete=models.CASCADE, related_name="fnskus"
    )
    fnsku = models.CharField(max_length=100)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["customer_product", "fnsku"], name="unique_customer_product_fnsku"
            )
        ]
        verbose_name = "FNSKU"
        verbose_name_plural = "FNSKU"

    def __str__(self):
        return self.fnsku


# =========================
# 4. Warehouse 仓库
# =========================


class Warehouse(AuditedModel):
    id = models.BigAutoField(primary_key=True)
    name = models.CharField(max_length=100)
    version = models.PositiveIntegerField(default=1)
    code = models.CharField(max_length=30, unique=True)
    warehouse_type = models.CharField(max_length=20, choices=[("OWNED", "自营仓"), ("THIRD_PARTY", "第三方仓"), ("FBA", "FBA 中转仓"), ("RETURNS", "退货仓")])
    country = models.CharField(max_length=100)
    postal_code = models.CharField(max_length=30)
    city = models.CharField(max_length=100)
    street_address = models.CharField(max_length=255)
    contact_name = models.CharField(max_length=150, blank=True, default="")
    contact_phone = models.CharField(max_length=30, blank=True, default="")
    area = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    notes = models.TextField(blank=True, default="")
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class UserProfile(AuditedModel):
    class UserType(models.TextChoices):
        PENDING = "PENDING", "待确认"
        SUPER_ADMIN = "SUPER_ADMIN", "超级管理员"
        SYSTEM_ADMIN = "SYSTEM_ADMIN", "系统管理员"
        NORMAL_USER = "NORMAL_USER", "普通员工"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="wms_profile"
    )
    user_type = models.CharField(
        max_length=20, choices=UserType.choices, default=UserType.PENDING
    )
    full_name = models.CharField(max_length=150, blank=True, null=True)
    phone = models.CharField(max_length=30, blank=True, default="")
    version = models.PositiveIntegerField(default=1)
    auth_version = models.PositiveIntegerField(default=1)
    failed_login_count = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(blank=True, null=True)
    is_manually_locked = models.BooleanField(default=False)
    manual_lock_reason = models.TextField(blank=True, default="")
    temporary_password_expires_at = models.DateTimeField(blank=True, null=True)
    must_change_password = models.BooleanField(default=False)
    warehouses = models.ManyToManyField(Warehouse, blank=True, related_name="authorized_profiles")
    last_warehouse = models.ForeignKey(
        Warehouse, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="current_profiles",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user_type"],
                condition=models.Q(user_type="SUPER_ADMIN"),
                name="unique_wms_super_admin_profile",
            )
        ]

    def __str__(self):
        return self.full_name or self.user.get_username()


class WMSRole(AuditedModel):
    class RoleType(models.TextChoices):
        SYSTEM_PRESET = "SYSTEM_PRESET", "系统预置角色"
        ADMINISTRATOR = "ADMINISTRATOR", "管理员角色"
        BUSINESS = "BUSINESS", "普通业务角色"

    group = models.OneToOneField(
        "auth.Group", on_delete=models.PROTECT, related_name="wms_role"
    )
    role_type = models.CharField(max_length=20, choices=RoleType.choices)
    description = models.CharField(max_length=255, blank=True, default="")
    is_active = models.BooleanField(default=True)
    version = models.PositiveIntegerField(default=1)

    def __str__(self):
        return self.group.name


class WMSPermissionAnchor(AuditedModel):
    """Permission holder for the fixed, reviewable WMS permission catalog."""

    class Meta:
        default_permissions = ()
        permissions = [
            ("manage_users", "Can manage WMS users"),
            ("manage_roles", "Can manage WMS roles"),
            ("manage_warehouses", "Can manage WMS warehouses"),
            ("view_operation_logs", "Can view WMS operation logs"),
            ("view_inbound_orders", "Can view inbound orders"),
            ("create_inbound_orders", "Can create inbound orders"),
            ("edit_inbound_orders", "Can edit inbound orders"),
            ("receive_inbound_orders", "Can receive inbound orders"),
            ("view_inventory_wms", "Can view WMS inventory"),
            ("manage_location_locks", "Can manage warehouse location locks"),
            ("manage_overage_stock", "Can manage overage stock"),
            ("adjust_inventory", "Can adjust inventory"),
            ("move_inventory", "Can move inventory"),
            ("stocktake_inventory", "Can stocktake inventory"),
            ("freeze_inventory", "Can freeze inventory"),
            ("unfreeze_inventory", "Can unfreeze inventory"),
            ("view_outbound_orders", "Can view outbound orders"),
            ("edit_outbound_orders", "Can edit outbound orders"),
            ("manage_outbound_carton_labels", "Can confirm and undo outbound carton labeling"),
            ("ship_outbound_orders", "Can ship outbound orders"),
            ("manage_outbound_loading", "Can manage outbound loading"),
            ("view_customer_products", "Can view customer products"),
            ("manage_customer_products", "Can manage customer products"),
        ]

    def __str__(self):
        return "WMS Permission Catalog"


class WarehouseCodeReservation(AuditedModel):
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="code_reservations")
    code = models.CharField(max_length=30, unique=True)
    is_current = models.BooleanField(default=True)


class RoleNameReservation(AuditedModel):
    role = models.ForeignKey(
        WMSRole, on_delete=models.PROTECT, related_name="name_reservations"
    )
    name = models.CharField(max_length=150, unique=True)
    is_current = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class WMSInstallationState(AuditedModel):
    singleton = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    initialized = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(singleton=1), name="wms_installation_singleton_only"
            )
        ]

    def save(self, *args, **kwargs):
        self.singleton = 1
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("WMS installation state cannot be deleted")


# =========================
# 5. WarehouseZone 库区
# =========================


class WarehouseZone(AuditedModel):
    class ZoneType(models.TextChoices):
        PICKING = "PICKING", "拣选区"
        STORAGE = "STORAGE", "存储区"
        STAGING = "STAGING", "暂存区"
        OTHER = "OTHER", "其他区"
        DEFECTIVE = "DEFECTIVE", "残次品区"
        OVERAGE = "OVERAGE", "盘盈区"

    warehouse = models.ForeignKey(
        Warehouse, on_delete=models.PROTECT, related_name="zones", verbose_name="仓库"
    )
    code = models.CharField(max_length=50, verbose_name="库区编码")
    name = models.CharField(max_length=100, verbose_name="库区名称")
    zone_type = models.CharField(
        max_length=20, choices=ZoneType.choices, verbose_name="库区类型"
    )
    notes = models.TextField(blank=True, default="", verbose_name="备注")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["warehouse", "code"], name="unique_warehouse_zone_code"
            )
        ]
        verbose_name = "库区"
        verbose_name_plural = "库区"

    def __str__(self):
        return f"{self.warehouse.code} - {self.code} {self.name}"


# =========================
# 6. Location 库位
# =========================


class Location(AuditedModel):
    class LocationType(models.TextChoices):
        FLOOR = "FLOOR", "地堆"
        RACK = "RACK", "货架"

    id = models.BigAutoField(primary_key=True)
    code = models.CharField(max_length=100, verbose_name="库位编码")
    warehouse = models.ForeignKey(
        Warehouse, on_delete=models.PROTECT, related_name="locations", verbose_name="仓库"
    )
    warehouse_zone = models.ForeignKey(
        WarehouseZone, null=True, blank=True, on_delete=models.PROTECT,
        related_name="locations", verbose_name="库区",
    )
    location_type = models.CharField(
        max_length=10, choices=LocationType.choices, default=LocationType.FLOOR,
        verbose_name="库位类型",
    )
    priority = models.IntegerField(default=0)
    picking_priority = models.PositiveIntegerField(null=True, blank=True, default=None, verbose_name="拣货推荐优先级")

    @property
    def effective_picking_priority(self):
        return self.priority if self.picking_priority is None else self.picking_priority

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["warehouse", "code"], name="unique_warehouse_location"
            )
        ]
        verbose_name = "库位"
        verbose_name_plural = "库位"

    def clean(self):
        super().clean()
        if (
            self.warehouse_zone_id
            and self.warehouse_id
            and self.warehouse_zone.warehouse_id != self.warehouse_id
        ):
            raise ValidationError({"warehouse_zone": "所选库区必须属于同一仓库。"})

    def __str__(self):
        return f"{self.warehouse.name} - {self.code}"


# =========================
# 6. Inventory 库存
# =========================


class LocationLock(models.Model):
    """Manual reservation independent of inventory snapshots."""
    location = models.OneToOneField(Location, on_delete=models.PROTECT, related_name="manual_lock")
    locked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True)
    locked_at = models.DateTimeField(auto_now_add=True)


class OverageBalance(models.Model):
    """Overage stock tracked solely by XI WMS, separate from normal Inventory."""

    location = models.ForeignKey(Location, on_delete=models.PROTECT, related_name="overage_balances")
    customer_product = models.ForeignKey(CustomerProduct, on_delete=models.PROTECT, related_name="overage_balances")
    fnsku = models.CharField(max_length=100, blank=True, default="")
    good_qty = models.PositiveIntegerField(default=0)
    defective_qty = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        default_permissions = ()
        constraints = [
            models.UniqueConstraint(fields=("location", "customer_product", "fnsku"), name="overage_balance_slot_product_fnsku_uniq"),
            models.CheckConstraint(
                condition=models.Q(good_qty__gte=0, defective_qty__gte=0), name="overage_balance_nonnegative"
            ),
        ]


class OverageMovementQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise ValueError("Overage movements cannot be edited.")

    def delete(self):
        raise ValueError("Overage movements cannot be deleted.")


class OverageMovement(models.Model):
    """An immutable stock movement; a correction is a new reversing movement."""

    class Action(models.TextChoices):
        IN = "IN", "上架"
        OUT = "OUT", "下架"
        REVERSE = "REVERSE", "撤销"

    balance = models.ForeignKey(OverageBalance, on_delete=models.PROTECT, related_name="movements")
    action = models.CharField(max_length=8, choices=Action.choices)
    good_delta = models.IntegerField(default=0)
    defective_delta = models.IntegerField(default=0)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    request_id = models.UUIDField(unique=True, editable=False)
    reason = models.CharField(max_length=300, blank=True, default="")
    reverses = models.OneToOneField("self", on_delete=models.PROTECT, null=True, blank=True, related_name="reversal")

    objects = OverageMovementQuerySet.as_manager()

    class Meta:
        default_permissions = ()
        ordering = ["-pk"]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(good_delta=0, defective_delta=0), name="overage_movement_nonzero"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(action="IN", reverses__isnull=True, good_delta__gte=0, defective_delta__gte=0)
                    | models.Q(action="OUT", reverses__isnull=True, good_delta__lte=0, defective_delta__lte=0)
                    | models.Q(action="REVERSE", reverses__isnull=False)
                ),
                name="overage_movement_valid_action",
            ),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding or kwargs.get("force_update") or kwargs.get("update_fields") is not None:
            raise ValueError("Overage movements cannot be edited.")
        # An explicitly supplied primary key must never turn an insert into an update.
        kwargs["force_insert"] = True
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Overage movements cannot be deleted.")


class InventoryStatus(models.IntegerChoices):
    AVAILABLE = 1, "可用"
    HOLD = 2, "冻结"
    DAMAGED = 3, "损坏"


# models.IntegerChoices：定义一组整数状态选项，不会创建独立数据库表。
# models.Model：定义数据库中的一张表
class Inventory(AuditedModel):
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


class InventorySnapshot(models.Model):
    """Immutable imported stock export metadata, separate from live inventory."""

    id = models.BigAutoField(primary_key=True)
    source_system = models.CharField(max_length=32, default="LINGXING")
    snapshot_no = models.CharField(max_length=32)
    snapshot_at = models.DateTimeField(help_text="Export time parsed from the source filename.")
    imported_at = models.DateTimeField(auto_now_add=True)
    source_file = models.CharField(max_length=255)
    source_sha256 = models.CharField(max_length=64, unique=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["source_system", "snapshot_no"],
                name="unique_inventory_snapshot_source_no",
            )
        ]
        ordering = ["-snapshot_at", "-id"]

    def __str__(self):
        return f"{self.source_system} {self.snapshot_no}"


class InventorySnapshotRow(models.Model):
    """One flat source workbook row; local links are optional mapping targets."""

    id = models.BigAutoField(primary_key=True)
    snapshot = models.ForeignKey(
        InventorySnapshot, on_delete=models.CASCADE, related_name="rows"
    )
    warehouse = models.ForeignKey(
        Warehouse, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="inventory_snapshot_rows",
    )
    location = models.ForeignKey(
        Location, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="inventory_snapshot_rows",
    )
    customer = models.ForeignKey(
        Customer, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="inventory_snapshot_rows",
    )
    customer_product = models.ForeignKey(
        CustomerProduct, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="inventory_snapshot_rows",
    )
    product = models.ForeignKey(
        Product, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="inventory_snapshot_rows",
    )

    source_fn_sku = models.TextField()
    source_sku = models.TextField(db_index=True)
    source_product_name = models.TextField()
    source_warehouse = models.TextField()
    source_customer = models.TextField()
    source_location = models.TextField(db_index=True)
    source_area = models.TextField()
    source_stock_property = models.TextField()
    source_total_stock = models.PositiveBigIntegerField()
    source_unboxed_inventory = models.PositiveBigIntegerField()
    source_locked_inventory = models.PositiveBigIntegerField()

    class Meta:
        indexes = [
            models.Index(fields=["snapshot", "source_sku"], name="snaprow_snap_sku_idx"),
            models.Index(fields=["snapshot", "source_location"], name="snaprow_snap_loc_idx"),
        ]
        ordering = ["id"]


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
    SIGNED = 4, "已签收"
    COUNTING = 5, "清点中"
    COUNTED = 6, "已清点"
    PUTAWAYING = 7, "上架中"
    PUTAWAYED = 8, "已上架"
    CANCELLED = 9, "已取消"


class InboundOrder(AuditedModel):
    id = models.BigAutoField(primary_key=True)

    code = models.CharField(max_length=100, unique=True)

    warehouse = models.ForeignKey(
        Warehouse, on_delete=models.PROTECT, related_name="inbound_orders"
    )

    customer = models.ForeignKey(
        Customer, on_delete=models.PROTECT, related_name="inbound_orders"
    )

    status = models.SmallIntegerField(
        choices=InboundStatus.choices, default=InboundStatus.DRAFT
    )

    fba_order_id = models.CharField(max_length=100, blank=True, default="")
    remark = models.TextField(blank=True, default="")
    receiving_remark = models.TextField(blank=True, default="")
    tracking_no = models.TextField(blank=True, default="")
    shipping_carrier = models.CharField(max_length=150, blank=True, default="")
    signed_at = models.DateTimeField(null=True, blank=True)
    counting_at = models.DateTimeField(null=True, blank=True)
    putaway_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return self.code


# =========================
# 8. InboundItem 入库明细
# =========================


class InboundItem(AuditedModel):
    class InventoryProperty(models.TextChoices):
        GOOD = "正品", "正品"
        DEFECTIVE = "次品", "次品"

    id = models.BigAutoField(primary_key=True)

    inbound_order = models.ForeignKey(
        InboundOrder, on_delete=models.CASCADE, related_name="items"
    )

    customer_product = models.ForeignKey(
        CustomerProduct, on_delete=models.PROTECT, related_name="inbound_items"
    )

    quantity = models.PositiveIntegerField()
    fnsku = models.CharField(max_length=100, blank=True, default="")
    inventory_properties = models.CharField(
        max_length=8,
        choices=InventoryProperty.choices,
        default=InventoryProperty.GOOD,
    )
    expected_return_qty = models.PositiveIntegerField(null=True, blank=True)
    received_qty = models.PositiveIntegerField(null=True, blank=True)
    putaway_qty = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["inbound_order", "customer_product", "inventory_properties"],
                name="unique_inbound_order_product_property",
            ),
            models.CheckConstraint(
                condition=models.Q(inventory_properties__in=["正品", "次品"]),
                name="valid_inbound_inventory_properties",
            ),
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


class OutboundOrder(AuditedModel):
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


class OutboundItem(AuditedModel):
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


class InventoryTransaction(CreatedAuditedModel):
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


class OperationLogScope(models.Model):
    class ScopeType(models.TextChoices):
        WAREHOUSE = "WAREHOUSE", "仓库范围"
        SYSTEM = "SYSTEM", "系统范围"
        UNRESOLVED = "UNRESOLVED", "未确定范围"

    scope_type = models.CharField(max_length=16, choices=ScopeType.choices)
    sealed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(scope_type__in=["WAREHOUSE", "SYSTEM", "UNRESOLVED"]),
                name="valid_operationlog_scope_type",
            )
        ]

    def save(self, *args, **kwargs):
        if self.scope_type not in self.ScopeType.values:
            raise ValidationError("Unknown operation log scope type")
        if self.pk:
            old = type(self).objects.filter(pk=self.pk).first()
            if old and old.sealed:
                raise ValueError("Sealed operation log scopes are immutable")
            if old and not old.sealed and self.sealed:
                has_warehouses = self.warehouse_links.exists()
                if self.scope_type == self.ScopeType.WAREHOUSE and not has_warehouses:
                    raise ValidationError("WAREHOUSE scopes require at least one warehouse")
                if self.scope_type != self.ScopeType.WAREHOUSE and has_warehouses:
                    raise ValidationError("Only WAREHOUSE scopes may have warehouse links")
        elif self.sealed:
            raise ValidationError("Operation log scopes must be created unsealed")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.sealed:
            raise ValueError("Sealed operation log scopes cannot be deleted")
        return super().delete(*args, **kwargs)


class OperationLogWarehouse(models.Model):
    scope = models.ForeignKey(
        OperationLogScope, on_delete=models.PROTECT, related_name="warehouse_links"
    )
    warehouse = models.ForeignKey(
        Warehouse, on_delete=models.PROTECT, related_name="operation_log_links"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["scope", "warehouse"], name="unique_operationlog_scope_warehouse"
            )
        ]

    def save(self, *args, **kwargs):
        scope = OperationLogScope.objects.filter(pk=self.scope_id).first()
        if scope is None or scope.scope_type != OperationLogScope.ScopeType.WAREHOUSE:
            raise ValidationError("Warehouse links require a WAREHOUSE scope")
        if self.scope_id and OperationLogScope.objects.filter(pk=self.scope_id, sealed=True).exists():
            raise ValueError("Cannot add or change a warehouse on a sealed scope")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if self.scope_id and OperationLogScope.objects.filter(pk=self.scope_id, sealed=True).exists():
            raise ValueError("Cannot remove a warehouse from a sealed scope")
        return super().delete(*args, **kwargs)


class OperationLog(CreatedAuditedModel):
    """记录用户对业务对象执行的操作，便于追踪和审计。"""

    id = models.BigAutoField(primary_key=True)

    scope = models.OneToOneField(
        OperationLogScope, on_delete=models.PROTECT, related_name="operation_log"
    )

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
    before_state = models.JSONField(default=dict, blank=True)
    after_state = models.JSONField(default=dict, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["-created_at"], name="oplog_created_desc_idx"),
            models.Index(
                fields=["module", "operation_type", "created_at"],
                name="oplog_module_action_time_idx",
            ),
            models.Index(
                fields=["operator", "created_at"],
                name="oplog_operator_time_idx",
            ),
        ]

    def save(self, *args, **kwargs):
        if not operation_log_write_allowed():
            raise ValueError("Create operation logs through hello.services.operation_log")
        if self.pk and OperationLog.objects.filter(pk=self.pk).exists():
            raise ValueError("Operation logs are append-only")
        if not self.scope_id or not OperationLogScope.objects.filter(pk=self.scope_id, sealed=True).exists():
            raise ValueError("Operation logs require a sealed scope")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Operation logs cannot be deleted")

    def __str__(self):
        return f"{self.object_code} - {self.operation_type}"


class FBAImportBatch(CreatedAuditedModel):
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT)
    kind = models.CharField(max_length=8)
    filename = models.CharField(max_length=255)
    sha256 = models.CharField(max_length=64)
    created_count = models.PositiveIntegerField(default=0)
    updated_count = models.PositiveIntegerField(default=0)
    unchanged_count = models.PositiveIntegerField(default=0)


class FBAReturnDocument(AuditedModel):
    class Kind(models.TextChoices):
        OUTBOUND = "OUT", "出库单"
        RELABEL = "LABEL", "换标单"

    class Method(models.TextChoices):
        FNSKU = "FNSKU", "按 FNSKU 出库"
        BOX = "BOX", "按换标装箱出库"
        RELABEL = "RELABEL", "换标装箱"

    kind = models.CharField(max_length=8, choices=Kind.choices)
    method = models.CharField(max_length=8, choices=Method.choices)
    source_system = models.CharField(max_length=16, default="LINGXING", editable=False)
    code = models.CharField(max_length=100)
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="fba_return_documents")
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="fba_return_documents")
    source_customer = models.CharField(max_length=200)
    source_status = models.CharField(max_length=30)
    source_created_at = models.DateTimeField()
    submitted_at = models.DateTimeField(null=True, blank=True)
    processing_started_at = models.DateTimeField(null=True, blank=True)
    picked_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    shipped_at = models.DateTimeField(null=True, blank=True)
    carton_labeled_at = models.DateTimeField(null=True, blank=True, db_index=True)
    carton_labeled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    item_count = models.PositiveBigIntegerField(default=0)
    box_count = models.PositiveBigIntegerField(null=True, blank=True)
    forecast_count = models.PositiveBigIntegerField(null=True, blank=True)
    shipment_id = models.CharField(max_length=100, blank=True)
    reference_no = models.CharField(max_length=150, blank=True)
    shipping_service = models.CharField(max_length=150, blank=True)
    tracking_no = models.CharField(max_length=180, blank=True)
    remark = models.TextField(blank=True)
    # Carrier parcel summaries are separate from physical box dimensions.
    parcels = models.JSONField(default=list, blank=True)
    recipient_info = models.JSONField(default=dict, blank=True)
    payload_sha256 = models.CharField(max_length=64)
    last_batch = models.ForeignKey(FBAImportBatch, on_delete=models.PROTECT, related_name="documents")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["source_system", "warehouse", "kind", "code"], name="fba_unique_source_doc")
        ]
        indexes = [models.Index(fields=["warehouse", "kind", "-source_created_at"], name="fba_doc_wh_kind_created")]


    @property
    def display_status(self):
        if self.kind == self.Kind.OUTBOUND and self.source_status == "待出库" and self.carton_labeled_at is None:
            return "待贴箱标"
        return self.source_status

    @classmethod
    def outbound_status_filter(cls, status):
        if status == "待贴箱标":
            return models.Q(source_status="待出库", carton_labeled_at__isnull=True)
        if status == "待出库":
            return models.Q(source_status=status, carton_labeled_at__isnull=False)
        return models.Q(source_status=status)


class FBAReturnItem(models.Model):
    document = models.ForeignKey(FBAReturnDocument, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(CustomerProduct, null=True, blank=True, on_delete=models.SET_NULL)
    sku = models.CharField(max_length=100)
    fnsku = models.CharField(max_length=100, blank=True)
    new_fnsku = models.CharField(max_length=100, blank=True)
    name = models.CharField(max_length=200, blank=True)
    quantity = models.PositiveBigIntegerField()
    relabel = models.BooleanField(null=True, blank=True)


class FBABoxGroup(models.Model):
    document = models.ForeignKey(FBAReturnDocument, on_delete=models.CASCADE, related_name="boxes")
    code = models.CharField(max_length=120)
    count = models.PositiveBigIntegerField()
    size = models.CharField(max_length=100, blank=True)
    weight = models.CharField(max_length=80, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["document", "code"], name="fba_unique_box_group")]


class FBABoxContent(models.Model):
    box = models.ForeignKey(FBABoxGroup, on_delete=models.CASCADE, related_name="items")
    sku = models.CharField(max_length=100)
    fnsku = models.CharField(max_length=100, blank=True)
    new_fnsku = models.CharField(max_length=100, blank=True)
    name = models.CharField(max_length=200, blank=True)
    per_box = models.PositiveBigIntegerField()
    relabel = models.BooleanField(null=True, blank=True)


class OutboundLoadingSequence(models.Model):
    """The next loading number is allocated against the chosen shipping date."""

    ship_date = models.DateField(primary_key=True)
    last_number = models.PositiveSmallIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(last_number__lte=999), name="loading_sequence_max_999",
            ),
        ]


class OutboundLoading(CreatedAuditedModel):
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="outbound_loadings")
    ship_date = models.DateField(db_index=True)
    number = models.CharField(max_length=21, unique=True)
    carrier = models.CharField(max_length=150)
    plate = models.CharField(max_length=40)
    driver = models.CharField(max_length=100)
    remark = models.TextField(max_length=1000, blank=True)
    request_id = models.UUIDField(unique=True, null=True, editable=False)
    request_signature = models.CharField(max_length=64, blank=True, editable=False)
    order_count = models.PositiveIntegerField()
    box_count = models.PositiveBigIntegerField()
    pieces = models.PositiveBigIntegerField()

    class Meta:
        indexes = [models.Index(fields=["warehouse", "-ship_date", "-id"], name="loading_wh_date_idx")]


class OutboundLoadingLine(models.Model):
    loading = models.ForeignKey(OutboundLoading, on_delete=models.PROTECT, related_name="lines")
    order = models.ForeignKey(FBAReturnDocument, on_delete=models.PROTECT, related_name="loading_lines")
    order_number = models.CharField(max_length=100)
    source_signature = models.CharField(max_length=64, editable=False)
    is_full_load = models.BooleanField(null=True, editable=False)
    box_count = models.PositiveBigIntegerField()
    pieces = models.PositiveBigIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["loading", "order"], name="loading_one_order_per_truck"),
            models.CheckConstraint(
                condition=models.Q(box_count__gt=0, pieces__gt=0), name="loading_line_qty_positive",
            ),
        ]


class OutboundLoadingCarton(models.Model):
    line = models.ForeignKey(OutboundLoadingLine, on_delete=models.PROTECT, related_name="cartons")
    # Imports replace box rows, so keep the original group code rather than an FK.
    carton_number = models.CharField(max_length=120)
    dimensions = models.CharField(max_length=100, blank=True)
    count = models.PositiveBigIntegerField()
    pieces = models.PositiveBigIntegerField()
    contents = models.JSONField(default=list, blank=True)

    @property
    def pieces_per_carton(self):
        if not self.count or self.pieces % self.count:
            return None
        return self.pieces // self.count

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["line", "carton_number"], name="loading_one_group_per_line"),
            models.CheckConstraint(
                condition=models.Q(count__gt=0, pieces__gt=0), name="loading_carton_qty_positive",
            ),
        ]


class OutboundLoadingPhoto(models.Model):
    class Category(models.TextChoices):
        EMPTY = "empty", "空车厢"
        LOADED = "loaded", "装满后"
        SEAL = "seal", "铅封"

    loading = models.ForeignKey(OutboundLoading, on_delete=models.PROTECT, related_name="photos")
    category = models.CharField(max_length=12, choices=Category.choices)
    object_key = models.CharField(max_length=200, unique=True)
    content_type = models.CharField(max_length=100)
    size_bytes = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(null=True, blank=True)
