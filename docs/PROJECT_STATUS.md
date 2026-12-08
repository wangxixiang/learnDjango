# 项目状态盘点

> 盘点基准：分支 `main`，HEAD `2705112ee4bfdfc276f8e6450a03c23a82748e1d`（`feat(audit): add warehouse-scoped operation log isolation`），里程碑 M2.12。本文以该提交的代码和仓库内文档/测试为依据。本次没有运行测试、迁移或写入数据库。

## 1. 项目基本信息

项目定位为海外仓 WMS。当前代码已经覆盖账户与授权管理、仓库工作区、入库建单/收货、库存查询和审计；出库、库存调整/移动/盘点/冻结、PDA 尚未实现为可操作业务流程。

| 项目项 | 现状 |
|---|---|
| Git 分支 | `main`（盘点时相对 `origin/main` ahead 1） |
| 里程碑 | M2.12，已提交 |
| 最近提交 | `2705112ee4bfdfc276f8e6450a03c23a82748e1d` |
| Python | Python 3.12.10（Windows x64 当前环境及本次隔离验证） |
| Django | 6.1.2（settings 注释及当前虚拟环境可核对） |
| 数据库 | SQLite，默认 `db.sqlite3` |
| 前端 | Django Templates、AdminLTE 4 集成、django-components 0.152.1、HTML/CSS/JavaScript |
| 依赖声明 | [requirements.txt](../requirements.txt) 固定当前经隔离安装验证的运行依赖及传递依赖；coverage/mutmut 为可选开发工具 |

## 2. 系统架构

### 应用分层

- `web_project/`：Django settings、根 URL、ASGI/WSGI。Root URL 挂载 Django Admin、登录/退出/改密及 `hello.urls`。
- `hello/`：单一 WMS 业务 App。模型集中在 `models.py`；业务页面在 `views.py`；用户、角色、仓库、审计和历史查询在 `management_views.py`；登录/账户流程在 `account_views.py`。
- `hello/services/`：`wms_permissions.py` 计算 WMS 权限；`warehouse_access.py` 判定仓库授权和当前仓库；`account_security.py` 管理登录状态；`operation_log.py` 创建、分类并按范围查询操作日志；`management_audit.py` 管理审计事件和敏感字段过滤；`optimistic_lock.py` 提供并发版本保护。
- `hello/middleware.py`：请求审计操作者上下文、强制登录、账户锁定/过期密码/认证版本校验、工作仓库解析和 SQLite 短暂争用响应。
- `hello/admin.py`：定制 AdminSite；业务模型注册以只读诊断为主，测试覆盖 Super Admin 也不能通过 Admin 写业务数据。
- `hello/templates/`：`hello/base.html` 继承 `adminlte/page.html`，其余 WMS 页面继承共享基础模板；登录模板位于 `registration/`。`base.html` 提供多标签 iframe 工作区与仓库切换 UI。
- `hello/tests/`：Django `TestCase`、`TransactionTestCase`、`SimpleTestCase` 测试模块。

### 主要模型关系

```mermaid
erDiagram
  USER ||--|| USERPROFILE : profile
  USERPROFILE }o--o{ WAREHOUSE : authorized
  USERPROFILE }o--o| WAREHOUSE : last_warehouse
  GROUP ||--|| WMSROLE : role_metadata
  GROUP }o--o{ PERMISSION : grants
  CUSTOMER ||--o{ CUSTOMERPRODUCT : owns
  PRODUCT ||--o{ CUSTOMERPRODUCT : standard
  WAREHOUSE ||--o{ LOCATION : contains
  CUSTOMERPRODUCT ||--o{ INVENTORY : stocked
  LOCATION ||--o{ INVENTORY : located
  WAREHOUSE ||--o{ INBOUNDORDER : receives
  INBOUNDORDER ||--|{ INBOUNDITEM : contains
  INBOUNDITEM }o--|| CUSTOMERPRODUCT : item
  WAREHOUSE ||--o{ OUTBOUNDORDER : ships
  OUTBOUNDORDER ||--|{ OUTBOUNDITEM : contains
  CUSTOMERPRODUCT ||--o{ OUTBOUNDITEM : item
  LOCATION ||--o{ INVENTORYTRANSACTION : ledger
  CUSTOMERPRODUCT ||--o{ INVENTORYTRANSACTION : ledger
  OPERATIONLOGSCOPE ||--o| OPERATIONLOG : classifies
  OPERATIONLOGSCOPE ||--o{ OPERATIONLOGWAREHOUSE : scoped_to
  WAREHOUSE ||--o{ OPERATIONLOGWAREHOUSE : scope_link
```

图中包含已定义模型关系，不代表对应业务页面或流程已完成。`InventoryTransaction` 是库存变动记录模型；`OutboundOrder`/`OutboundItem` 目前没有出库工作流。

主要模型：客户/商品 `Customer`、`Product`、`CustomerProduct`；仓储 `Warehouse`、`Location`、`Inventory`、`InventoryTransaction`；入库 `InboundOrder`、`InboundItem`；预留出库 `OutboundOrder`、`OutboundItem`；账户授权 `UserProfile`、`WMSRole`、`WMSPermissionAnchor`、`WMSInstallationState`、`RoleNameReservation`、`WarehouseCodeReservation`；审计 `OperationLog`、`OperationLogScope`、`OperationLogWarehouse`。大部分可变业务资料继承 `AuditedModel`，日志和库存流水使用 creation-only 审计元数据。

### 权限与仓库隔离

```mermaid
flowchart TD
  A[请求到达] --> B[Django AuthenticationMiddleware 解析会话]
  B --> C[LoginRequiredMiddleware]
  C --> D[AccountSecurityMiddleware 校验 Profile、auth_version、锁定和改密状态]
  D --> E[CurrentWarehouseMiddleware 解析 last_warehouse 与当前授权]
  E --> F{页面是否需要当前仓库}
  F -- 是 --> G[无有效工作仓库则跳转选择页]
  F -- 否或已有 --> H[View 调用权限与仓库范围服务]
  H --> I[WMSRole/固定权限目录 + 对象仓库授权检查]
  I --> J[执行请求或拒绝]
```

WMS 权限从启用的、带 `WMSRole` 元数据的 Django Group 及固定 `permission_catalog.CATALOG` 计算；直接 Django `User.has_perm()`、`is_staff` 或未包装 Group 不作为 WMS 最终授权。`implemented=False` 的权限默认拒绝。超级管理员特权要求 canonical Profile 与 Django 用户标志一致。对象访问仍需在 View/Service 检查仓库授权；当前仓库只提供工作上下文，不替代对象级检查。PENDING 用户登录后仅能访问待确认页和退出。

### 模板与审计

`hello/base.html` 继承 AdminLTE 页面模板；业务页面继承它并提供内容区块。登录页采用 Django registration 路径。模板菜单和隐藏控件用于呈现，不是访问控制边界。

请求中间件使用 request-local `ContextVar` 提供操作者；模型审计字段记录创建/更新人和时间。管理写操作通过 `create_management_audit` 注册事件，过滤密码类敏感字段，再调用统一 `create_operation_log` 服务。入库收货在业务事务内更新库存及流水并写审计日志，任一步失败应回滚。日志创建时必须有明确 scope：系统事件为 `SYSTEM`，仓库事件为 `WAREHOUSE` 并绑定仓库；无法可靠归类的历史行由迁移标成 `UNRESOLVED`。scope 封存后不可修改，日志只追加。

## 3. 功能完成情况

状态以代码及对应测试存在性综合判断。“已实现并有测试”只表示仓库中有对应测试，不表示本次运行通过。

| 功能 | 状态 | 依据与边界 |
|---|---|---|
| 用户管理 | 已实现并有测试 | 创建、编辑、启停、锁定/解锁、重置密码、角色与仓库分配；`test_management_features.py`、`test_account_security.py` 等覆盖部分安全边界。 |
| 角色管理 | 已实现并有测试 | Group 包装角色、权限目录、启停、版本冲突；管理功能测试覆盖依赖和权限拒绝。 |
| 权限管理 | 已实现并有测试 | 固定 WMS 权限目录、按有效角色并集、未实现权限拒绝；测试覆盖正反向用例，但完整功能与全部 endpoint 覆盖待评估。 |
| 仓库管理 | 已实现并有测试 | 仓库创建/编辑/启停、编码预留和并发版本校验；完整资料校验命令只读。 |
| 仓库授权 | 已实现并有测试 | `UserProfile.warehouses` 多对多；服务层做授权校验，授权变更审计范围为变更前后仓库并集。 |
| 工作仓库 | 已实现并有测试 | `last_warehouse`、选择页面、中间件检查其仍有效且已授权；需当前仓库页面缺失时重定向。 |
| 审计日志 | 已实现并有测试 | 统一服务写入、仓库范围隔离、system allowlist、UNRESOLVED 隔离和 append-only SQLite guards；迁移测试为内存数据库场景。 |
| 基础资料 | 部分实现 | Customer/Product/CustomerProduct/Warehouse/Location 模型与部分管理入口存在；无完整专用主数据生命周期和验收证据。 |
| 入库管理 | 已实现并有测试 | 入库单/明细创建、列表筛选分页、详情和收货；收货创建/选择收货库位、库存及流水写入并审计，事务回滚有测试。业务规则仍需产品确认。 |
| 库存管理 | 部分实现 | 库存列表、筛选分页、历史只读查询，以及入库收货带来的库存增加；调整、移库、盘点、冻结权限标记未实现。 |
| 出库管理 | 尚未实现 | 有出库模型和未实现权限编码；未发现出库 URL/View/template、拣货/发运或库存扣减流程。 |
| PDA | 尚未实现 | 未发现 PDA 路由、接口、专用页面或设备作业实现。 |

## 4. 已实现的关键业务规则

- **身份与初始化：** 旧账号迁移为 `PENDING`，不根据 Django `is_staff`/`is_superuser` 推断 WMS 身份。唯一 canonical Super Admin 通过 `init_superadmin --username ... --confirm-username ...` 明确指定，命令交互读取初始密码并检查其他 Django 管理员账号与预置角色；成功后临时密码 24 小时内必须更换。普通 `createsuperuser` 命令被项目覆写为禁用。
- **角色与权限：** WMSRole 是 Django Group 的一对一元数据。只有有效 WMSRole 赋予权限；权限由固定目录控制，未知或 `implemented=False` 一律拒绝。权限管理不能替代 URL/View 的服务端授权调用。
- **仓库范围：** UserProfile 授权仓库集合是数据范围来源。查询/写入目标对象时需要验证用户拥有目标仓库授权；跨仓库对象应隐藏或拒绝。停用仓库保留授权用户的历史只读访问语义，写操作不应允许。
- **工作仓库：** `last_warehouse` 是用户偏好，只有仓库仍启用且当前授权时才有效。中间件解析当前仓库并对指定范围页面要求已选择。切仓不能成为越权手段。
- **入库收货：** 入库单和明细按仓库范围限制；收货需权限、当前仓库与目标仓库校验，并以事务更新库存、建立 `InventoryTransaction` 和操作日志。并发版本及库存/审计失败回滚有测试。具体部分收货、重复收货和状态转换完整业务约定仍需负责人确认。
- **库存：** 现有可操作库存能力主要是查询及入库收货增加；没有已实现的手工调整、移动、盘点或冻结业务。
- **OperationLog：** 仅由 `hello.services.operation_log.create_operation_log` 创建。事件 tuple 与 scope 映射必须注册；WAREHOUSE scope 要求明确且匹配仓库证据，管理日志脱敏密码字段。查询先应用范围，再筛选和分页。
- **不可变保护：** 模型禁止日志更新/删除，scope 封存后不可变；迁移在 SQLite 创建触发器防止 ORM 之外的 UPDATE/DELETE 和未通过服务的插入。Python 模型限制不是对可直接访问数据库文件人员的绝对安全边界；生产需保护 DB 文件及备份。

## 5. 数据库与迁移

迁移文件位于 `hello/migrations/`，从 `0001_initial` 至 `0012_operationlog_warehouse_scope`。重要节点：`0003_operationlog`（操作日志基础模型）、`0004`–`0009`（M2 管理/账户/审计及基础字段演进）、`0010_add_operation_log_browsing`、`0011_restore_operationlog_guards`、`0012_operationlog_warehouse_scope`。

- `0011_restore_operationlog_guards` 依赖 `0010_add_operation_log_browsing`。在 SQLite 上检查并恢复 `hello_operationlog_no_update` / `hello_operationlog_no_delete` 两个保护触发器；对同名但定义不匹配的触发器拒绝继续。
- `0012_operationlog_warehouse_scope` 依赖 `0011_restore_operationlog_guards` 和可替换用户模型。它在原子迁移中暂停已知旧日志触发器、创建 scope/link 表、根据历史证据分类并回填每条日志、恢复新的保护触发器。遇到未知/异常触发器会失败关闭；无法证明范围的记录标记为 `UNRESOLVED`。反向迁移会因 scope 分类属于安全数据而拒绝执行。
- `WarehouseCodeReservation` 为仓库编码历史/当前占用登记，历史日志中用户仓库编码的归类依赖可靠的一对一 reservation 映射。生产迁移前需核对覆盖和映射。
- 迁移报告的内存 SQLite 迁移测试不能代替生产数据库演练。**真实历史数据库副本演练尚未完成，不得据此视为可直接上线。**
- 不要对未知数据库运行 `migrate`、伪造/删除触发器或尝试反向 0012。先做可恢复备份，在隔离副本按 `0011→0012` 演练并核对日志分类数量、WarehouseCodeReservation 覆盖、SQLite triggers、失败回滚和恢复流程。

## 6. 测试情况

测试文件包括：`test_account_security.py`、`test_inbound_create.py`、`test_inbound_item.py`、`test_inbound_list.py`、`test_inbound_receive.py`、`test_inventory_pagination.py`、`test_login_required_middleware.py`、`test_management_features.py`、`test_operation_log.py`、`test_operation_log_scope.py`、`test_operation_log_scope_migrations.py`、`test_seed_test_data.py`、`test_system_migrations.py`、`test_system_models.py` 及测试辅助数据。主要覆盖账户锁定/改密、用户/角色管理、仓库范围、入库 CRUD/收货/回滚、库存列表分页、日志不可变和范围、迁移分类/保护触发器、测试数据命令。

`docs/requirements/M2_12_IMPLEMENTATION_REPORT.md` 记录的最近历史结果为：M2.12 专项及管理功能 34 项通过；全量 128 项通过（约 116 秒）；全新内存 SQLite 从 0001 迁移到 0012 通过；`manage.py check` 通过；`makemigrations --check --dry-run` 显示无变更。**以上来自历史报告，本次没有重新执行，不能视为当前环境刚验证的结果。**

风险/覆盖空白：未在本次重跑；生产级真实历史数据库迁移演练、非 SQLite 数据库行为、部署配置、并发/故障恢复、端到端业务验收、出库/PDA 无功能测试均未证实。SQLite 原生触发器和 connection-created 注册函数的运行边界应纳入部署验证。

## 7. 已知风险与待解决事项

### 已确认的项目缺口

- 可选开发工具 coverage/mutmut 目前仅记录在 README 和 setup.cfg；核心 Django 运行及测试依赖已固定，完整开发工具链尚未单独锁定。
- README 原有内容简略且存在编码显示异常；本文件完成后作为现状说明入口，原 README 文本已保留在新增说明之前。
- 开发 settings 中 `DEBUG=True`、硬编码开发型 `SECRET_KEY`、空 `ALLOWED_HOSTS`；不适用于生产。本文不复述密钥值。需在生产配置中安全外置并按 Django deployment checklist 配置。
- 默认只配置 SQLite；并发写争用以 503 提示处理，不等同于生产级并发数据库方案。
- 出库、PDA、库存调整/移动/盘点/冻结没有业务实现。

### 测试覆盖不足

- 历史报告通过的是代码测试和空内存迁移路径；并不证明真实历史数据分类正确或部署安全。
- 基础资料生命周期、完整权限矩阵、浏览器端多标签交互、生产级数据备份恢复及非 SQLite 后端待补验。

### 生产迁移前必须完成

1. 在隔离的真实历史数据库副本上完成 0011→0012 演练并留存备份/恢复证据。
2. 核对迁移前后 OperationLog 总数及 WAREHOUSE/SYSTEM/UNRESOLVED 分类，逐项检查无法分类原因。
3. 核验 WarehouseCodeReservation 对现有仓库编码的覆盖、唯一映射和历史审计所需映射。
4. 检查 SQLite 迁移前现存触发器定义；演练迁移后所有预期触发器、拒绝违规写入和连接重开行为。
5. 验证迁移失败时 schema/data 回滚与备份恢复；0012 不可逆，不以 reverse 作为回滚方案。
6. 完成正式环境密钥、DEBUG、ALLOWED_HOSTS、备份、日志保护和恢复责任人配置。

### 需产品/项目负责人确认

- M3 的范围与顺序，出库、PDA、库存操作和基础资料的业务优先级。
- 入库部分收货、重复收货、关闭/取消和库存状态规则；库存负数、批次/效期/库位策略。
- 出库订单来源、分配/拣货/复核/发运/取消与库存扣减时点。
- 角色权限矩阵、仓库管理员边界、停用仓库历史数据和审计可见性验收标准。
- 生产数据库/部署环境、备份频率、日志保留时长及恢复演练责任。

## 8. 新开发者上手

建议按 `README.md` → 本文 → `docs/ROADMAP.md` → `docs/WMS_ARCHITECTURE.md` → `docs/M2_OPERATIONS.md` → M2 需求/报告 → `models.py`、URL、View、Service 和相关测试阅读。实现新功能时先确认状态和业务验收规则，沿 URL→View→Service→Model/事务→审计→模板/测试追踪；权限必须由服务端执行，仓库隔离与审计必须覆盖正向和拒绝路径。迁移与审计保护改动需额外设计副本演练。开发从 `main` 切出功能分支，不在 `main` 直接提交。


## 环境复现验证（2026-12-08）

在系统 Python 3.12.10 创建的全新临时虚拟环境中安装根目录 `requirements.txt`；确认 `sys.prefix != sys.base_prefix`、Django 6.1.2。`manage.py check` 通过（0 issues）；`manage.py test hello` 通过，137 tests（134.685 秒）。Django 使用并销毁测试数据库；本次未对 `db.sqlite3` 执行 migrate。测试中预期故障回滚用例输出两段 ERROR 日志，但整套测试结果为 OK。