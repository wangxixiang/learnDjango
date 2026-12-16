# 海外仓数据分析可视化架构

沿用原文档路径和代码中的 WMS 标识，便于追溯权限、数据库迁移和历史链接。业务事实由领星提供，账号、授权与布局配置由本地维护。

## 数据流

```text
领星海外仓系统 → 人工导出 .xlsx → 上传、预检、确认 → Django / SQLite
  商品 → CustomerProduct、CustomerProductFNSKU → SKU 查询、体积估算
  入库 → InboundOrder、InboundItem             → 入库列表、日报
  库存 → InventorySnapshot、InventorySnapshotRow → 快照明细、仓库图
```

页面路由见 `hello/urls.py`，商品页面见 `hello/product_views.py`，入库、快照与仓库图见 `hello/views.py`。上传暂存逻辑见 `hello/snapshot_uploads.py`。库存另有管理命令 `import_inventory_snapshot`。

## 导入和关联

| 文件 | 代码依据 | 更新规则 |
| --- | --- | --- |
| 商品 | `hello/product_import.py` 的 ALIASES | 按客户和客户 SKU 新建或更新，文件内同键重复报错。FNSKU 按集合同步 |
| 入库 | `hello/inbound_import.py` 的 HEADER_KEYS、STATUS_MAP | 单头按单号更新，明细按单据、客户商品和库存属性匹配，更新 FNSKU 和数量。未出现的旧明细不会自动删除 |
| 库存 | `hello/snapshot_import.py` 的 EXPECTED_HEADERS | 文件名时间按 Asia/Shanghai 解析。相同 SHA-256 复用快照并尝试补关联，同来源同快照号的不同内容报冲突 |

库存原始列包括 fnSku、sku、productName、仓库、客户、库位、库区、库存属性、总库存、未装箱库存和锁定库存。保留原始值与本地关联，不能假设每一行都能唯一匹配。新模板应先对照解析器的完整表头、单位和样例测试。

## 入库日报怎么算

按当前仓库和柏林当地签收日期选单，默认当天。清点完成单数包括已清点、上架中和已上架，上架完成单数仅含已上架。日报反映这批单据当前的处理进度，不能用来表示当天实际完成的所有作业。

预期件数按每单明细的 `expected_return_qty` 最大值再跨单求和。实收、上架按明细分别累加 `received_qty`、`putaway_qty`。例如同一单两行预期都为 10、实收分别为 3 和 5，日报计预期 10、实收 8。需与领星确认预期字段是否为重复展示的整单值。

## 仓库图怎么算

1. 按当前仓库筛选可见快照，默认最近一次。未关联仓库的行还会尝试匹配原始仓库标签。
2. `hello/services/warehouse_visualization.py` 读取 `hello/config/warehouse_visualization/dedus001.json`。当前货架编码规则涉及 H101 至 H111 和 L01 至 L05，扩仓需同时检查编码规则与布局。
3. 对可用且匹配的库位，按正数未装箱件数计算。长、宽、高逐项优先使用 WMS 值，缺值时使用 OMS 值。有效尺寸按厘米相乘后除以 1,000,000 得到立方米，无法计算时采用配置的默认单件体积。
4. 库位占用体积为各商品单件体积乘件数后求和，颜色由配置阈值决定。图上数量与快照总库存口径不同。估算体积不能证明货物实际放得下，商品尺寸或布局变更也可能影响历史快照展示。

## 权限与旧功能

沿用 `permission_catalog.py`、`services/wms_permissions.py`、`services/warehouse_access.py` 和 `services/operation_log.py`（均在 hello 下）。商品管理权限与库存查看权限分开。新增分析页面和建议导出需在后端校验权限和仓库范围，并测试跨仓访问。

旧收货入口只跳转到详情，不写 Inventory 或 InventoryTransaction。手工建单仍可写入入库表，分析环境应避免混入手工单。快照分析不得把该库存再加到领星库存上。未来建议仅输出候选方案，执行与复核流程见[路线图](ROADMAP.md)。

### 导入权限与数据范围

| 页面 | 当前检查的权限 | 核对重点 |
| --- | --- | --- |
| 商品导入 | `manage_customer_products` | 客户和 SKU 联合匹配，不能只按 SKU 跨客户汇总 |
| 入库导入 | `create_inbound_orders` | 预检按用户可访问仓库匹配，检查已有单据所属仓库 |
| 库存快照导入、仓库图 | `view_inventory_wms` | 上传入口复用查看权限，分配只读角色前应核对导入权限及文件内仓库范围 |

用户可获多个仓库授权，当前工作仓库用于限定业务页面。原有客服规则允许查看所有客户，未按负责客户划分数据范围。同一客户 SKU 可分布于多个库位，汇总后应保留回查明细的能力。业务审计与运行日志分开保留，历史日志范围规则见 [M2 审计设计](requirements/M2_OPERATION_LOG_SCOPE_DESIGN.md)。
