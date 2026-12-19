from dataclasses import dataclass

@dataclass(frozen=True)
class PermissionSpec:
    codename: str
    module: str
    label: str
    view: str | None = None
    system: bool = False
    implemented: bool = True

CATALOG = (
    PermissionSpec("manage_users", "用户管理", "管理用户", system=True),
    PermissionSpec("manage_roles", "角色管理", "管理角色", system=True),
    PermissionSpec("manage_warehouses", "仓库管理", "管理仓库", system=True),
    PermissionSpec("view_operation_logs", "系统管理", "查看操作日志", system=True),
    PermissionSpec("view_inbound_orders", "入库管理", "查看入库单"),
    PermissionSpec("create_inbound_orders", "入库管理", "创建入库单", "view_inbound_orders"),
    PermissionSpec("edit_inbound_orders", "入库管理", "编辑入库单", "view_inbound_orders"),
    PermissionSpec("receive_inbound_orders", "入库管理", "入库收货", "view_inbound_orders"),
    PermissionSpec("view_inventory_wms", "库存管理", "查看库存"),
    PermissionSpec("manage_location_locks", "库存管理", "锁定及解锁库位", "view_inventory_wms"),
    PermissionSpec("manage_overage_stock", "库存管理", "管理盘盈库存", "view_inventory_wms"),
    PermissionSpec("view_customer_products", "商品管理", "查看商品"),
    PermissionSpec("manage_customer_products", "商品管理", "管理商品", "view_customer_products"),
    PermissionSpec("adjust_inventory", "库存管理", "调整库存", "view_inventory_wms", implemented=False),
    PermissionSpec("move_inventory", "库存管理", "移库", "view_inventory_wms", implemented=False),
    PermissionSpec("stocktake_inventory", "库存管理", "盘点", "view_inventory_wms", implemented=False),
    PermissionSpec("freeze_inventory", "库存管理", "冻结库存", "view_inventory_wms", implemented=False),
    PermissionSpec("unfreeze_inventory", "库存管理", "解冻库存", "view_inventory_wms", implemented=False),
    PermissionSpec("view_outbound_orders", "出库管理", "查看出库单及换标单"),
    PermissionSpec("edit_outbound_orders", "出库管理", "导入出库单及换标单", "view_outbound_orders"),
    PermissionSpec("manage_outbound_loading", "出库单管理", "操作出库装车", "view_outbound_orders"),
    PermissionSpec("manage_outbound_carton_labels", "出库管理", "操作贴箱标", "view_outbound_orders"),
    PermissionSpec("ship_outbound_orders", "出库管理", "发货", "view_outbound_orders", implemented=False),
)
BY_CODE = {item.codename: item for item in CATALOG}
