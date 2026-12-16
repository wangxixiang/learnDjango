> M2 历史资料 · 保留原阶段的 WMS 术语和实施范围。分析平台继续沿用权限、仓库隔离与审计机制。当前进度见[项目状态](../PROJECT_STATUS.md)，后续方向见[路线图](../ROADMAP.md)。

# M2 系统管理模块实施规划

> - 规划版本：1.0
> - 编制日期：2026-12-05
> - 需求依据：[M2_SYSTEM_MANAGEMENT.md](M2_SYSTEM_MANAGEMENT.md)，版本 1.0
> - 代码审查基准：本地 main / origin/main，提交 171c6d9
> - 当前状态：仅规划，未开始 M2 实际开发

---

## 1. 规划原则与实施关卡

- 复用现有 Django 默认 User、Session、Group、Permission 和 AdminLTE 4；保留现有业务数据与外键关系。
- 用户功能权限与仓库数据范围分开校验。所有安全判断在后端执行，模板隐藏只用于改善界面。
- User.groups 和 User.user_permissions 都不直接决定 WMS 最终权限；业务 View/Service 通过统一 WMS 授权服务检查固定权限目录、角色状态、功能权限和仓库范围。
- 关键管理变更在同一数据库事务中更新业务数据并写操作审计。密码和临时密码永不进入日志、异常消息或前端非一次性存储。
- 分阶段实施，每阶段只提交该阶段所需范围，保留并回归当前入库、库存功能。
- **生产发布门槛：**M2.6 到 M2.9 期间，功能权限虽然逐步接入，但仓库授权和当前工作仓库尚未在所有现有业务路径完整覆盖；这些中间版本只允许在开发/测试环境验证，禁止部署到生产。至少待 M2.9 所有相关 View/Service 完成范围校验且安全测试通过；完整 M2 仍须满足 M2.10/M2.11 审计和回归验收后才可发布。
- **M2.1 完成后必须暂停。** 展示该阶段 Diff、迁移摘要、测试命令与结果、剩余风险；等待用户审查确认后才能开始 M2.2。该关卡也适用于后续阶段：每个阶段完成后先汇报再等待确认。
- 本文规定的是实施计划。未列入阶段的功能（出库、完整盘点/移库业务、日志查询页、批量导入等）不在 M2 实施范围。

## 2. 当前项目代码基线

### 2.1 已确认实现

| 范围 | 代码现状 | 依据 |
| --- | --- | --- |
| 用户认证 | 使用 Django 默认 User、认证和 Session；挂载内置认证 URL | web_project/settings.py、web_project/urls.py、hello/templates/registration/login.html |
| 登录保护 | 自定义 LoginRequiredMiddleware 对 /accounts/ 外请求要求登录 | hello/middleware.py；测试 hello/tests/test_login_required_middleware.py |
| 功能权限 | 库存列表使用 permission_required("hello.view_inventory") | hello/views.py |
| 数据模型 | 有 Warehouse(name)、库位、库存、入库/出库模型及 OperationLog | hello/models.py |
| AdminLTE | 有公共 base.html 和 AdminLTE 菜单配置 | hello/templates/hello/base.html、web_project/settings.py |
| 审计服务 | create_operation_log() 创建日志；入库收货使用该服务 | hello/services/operation_log.py、hello/views.py、hello/tests/test_operation_log.py、hello/tests/test_inbound_receive.py |
| 数据迁移 | 现有迁移为 0001 初始模型、0002 入库明细唯一约束、0003 操作日志 | hello/migrations/ |
| 测试 | 覆盖入库、库存分页、登录中间件、日志服务、测试数据命令等 | hello/tests/ |

### 2.2 与 M2 的主要差距

- 无 WMS User Profile、角色、仓库授权、仓库启停、工作仓库或用户/角色/仓库版本字段。
- 无用户、角色、仓库管理 View/URL/页面；无 M2 密码策略、临时密码、强制改密、锁定和会话版本机制。
- 除库存列表权限外，入库业务未做功能权限和仓库范围校验；请求中的 warehouse_id 或单据 ID 不能作为授权依据。
- Django Admin 当前挂载；hello.admin 注册了 Customer、Product、CustomerProduct、Warehouse、Location、Inventory、InboundOrder、InboundItem、OutboundOrder、OutboundItem 和 InventoryTransaction。必须逐类审查直接写入口，避免绕开 WMS Service、权限、仓库范围、版本控制和审计。
- 当前 Warehouse 仅有名称；增加必填字段前必须由管理员人工补齐已有记录，不能在迁移中伪造类型、地址或编号。
- 当前操作日志没有标准前后快照、敏感字段过滤或不可修改保护；仅入库收货写入。

## 3. 已确认业务规则

以下规则已经确认，实施时必须遵守：

1. 用户与仓库为多对多；员工可管理多个仓库。需实现仓库数据范围控制。
2. 当前客服可查看所有客户；M2 不实施按客服负责客户的数据隔离。未来确有需要时再扩展。
3. 一个 SKU 可在多个库位。库存按仓库、库位、客户商品、状态等维度识别；当前 (location, customer_product, status) 唯一约束符合方向。M2 不实现完整移库、盘点业务。
4. 业务审计长期保留，普通用户不得修改或删除；重要操作记录操作者、时间、对象、类型及详情。需要数据库备份和日志保护。技术运行日志与业务审计日志分开管理。
5. 首次部署允许走受限初始化流程创建第一个仓库，以解除无仓库时无法进入仓库管理的死锁。
6. 停用仓库仍允许获授权用户只读查看历史库存和历史单据；不可选为当前工作仓库，不可进行业务写操作。
7. 当前工作仓库按用户账号保存，多设备共享最后使用的仓库。
8. Django Admin 普通管理员禁止访问；超级管理员暂时保留访问权限。关键管理操作原则上通过 WMS 页面并记录审计。
9. 超级管理员最多一个。初始化前允许不存在；初始化完成后正常运行期间必须保持一个。
10. 使用固定、可审查的 WMS 权限编码目录。可预定义未来模块权限，但未实现的业务功能不得因此可访问。
11. 既有 Warehouse 新增必填字段由管理员人工补录，不得编造业务数据。
12. 当前模型没有托盘维度。M2 只统计 AVAILABLE 库存 SKU 数和件数；只有系统确实已有托盘数据时才展示托盘数。
13. 同名历史 Django Group 冲突时必须安全停止；管理员检查用途、成员和权限后，人工决定改名或显式映射，再重新运行迁移。不得自动包装、继承成员/权限、删除、覆盖或修改历史 Group。
14. 旧用户迁移为 PENDING；仍允许 Django 身份认证，但登录后只允许访问“账号待确认”页和退出。全部其他 WMS URL/请求由后端拦截；PENDING 不获得 WMS 角色、功能权限或仓库授权，管理员人工确认类型并完成授权后才可访问对应功能。
15. Super Admin 首次初始化必须由部署人员通过受控命令行管理命令完成，不得依赖尚未初始化的 WMS Super Admin 登录系统操作。

## 4. 推荐技术设计

### 4.1 Middleware、权限服务、仓库服务与业务层职责

建议按下列边界实现，避免 Middleware 变成包含所有业务规则的“大门禁”：

| 组件 | 职责 | 不负责 |
| --- | --- | --- |
| Django AuthenticationMiddleware | 根据 Django Session 解析当前用户 | WMS 角色、权限或仓库授权 |
| AccountSecurityMiddleware（建议新增） | 每请求检查 User 是否有效、Profile 是否锁定、Session 认证版本是否匹配、是否必须改密；PENDING 用户通过 Django 身份认证后仅允许精确的“账号待确认”页面和退出路由，拦截其他 GET/POST 路径 | 判定某个业务动作是否允许、替 View 查询单据 |
| CurrentWarehouseMiddleware（建议新增） | 对需要工作仓库的页面解析 Profile 中最后使用的仓库；确认仓库存在、启用、且用户有访问范围；将验证后的对象挂到 request.current_warehouse | 把 Session/POST 中的仓库 ID 当作凭证；替代对象级检查 |
| WMSPermissionService（建议新增） | 从固定权限目录计算有效权限；合并用户所有启用角色；检查动作权限及其查看权限依赖；识别唯一 WMS 超级管理员 | 仓库对象归属或库存写入事务 |
| WarehouseAccessService（建议新增） | 提供用户可访问仓库 queryset、当前/历史访问判断、按仓库过滤的业务 queryset、对象归属校验 | 功能权限计算 |
| WMS View/Form | 验证请求参数、调用权限和仓库服务、从受限 queryset 取对象、渲染错误/确认 | 只靠菜单隐藏做授权 |
| 业务 Service | 在写事务中重新验证权限、当前仓库、仓库状态、单据状态和业务约束；更新模型并同步写审计 | 信任 View 传入而未重新检查的仓库 ID |

中间件顺序需确保 SessionMiddleware → AuthenticationMiddleware → 账号状态检查 → 当前工作仓库解析。豁免必须按明确 URL name/视图 allowlist 实现，不能将整个 /accounts/ 路径作为已登录用户的宽泛豁免。PENDING 用户登录成功后，即使 next 参数、直接 URL 或构造 HTTP 请求指向其他路径，也不得进入 WMS 页面或触发业务 View；只允许账号待确认页和退出。登录页对匿名用户开放。

### 4.2 WMSRole 与 Django Group/Permission

**建议方案：在 Django Group 上增加 WMS Role 元数据包装模型，复用 Group 的多对多用户关系和 Permission 关联。**

- 新增 WMSRole，以 OneToOne 关联 Django Group；元数据包括 role_type、描述、启停状态、version 和创建时间。角色名称使用关联 Group 的当前名称；角色停用不删除 Group，不清除用户关联。
- User.groups 只作为用户与候选 WMSRole 的关联存储；必须确认 Group 有对应 WMSRole 元数据、角色启用且角色类型允许，才纳入 WMS 权限并集。User.groups 本身不能直接作为最终授权判断；未包装的 Django Group 永不授予 WMS 权限。
- User.user_permissions 不作为 WMS 最终权限来源。WMS 功能权限只从固定目录中由有效 WMSRole 关联的权限计算；不允许普通管理流程通过 UserAdmin 或直接赋予 user_permissions 绕过角色管理。
- 复用 Group.permissions 与 Django auth.Permission 保存角色权限，但由固定 WMS 权限编码目录控制可选项。目录维护模块、动作、系统管理属性、查看依赖和实现状态，未知编码默认拒绝。
- 新增 RoleNameReservation（或等价名称注册表），对所有当前名称和历史名称使用同一全局唯一约束；Group.name 保存当前显示名称，名称注册表保留该角色用过的每个名称。
- 角色禁止删除。角色改名时保留 Group/WMSRole 主键并将旧名称留在名称注册表；当前名和所有历史名全局唯一，任何角色（包括停用角色）都不能重用历史名称。停用角色不释放任何名称。改名、名称注册和版本递增必须同一事务。
- 固定编码目录记录模块、动作、是否系统管理权限、依赖的查看权限、是否已有业务实现。未知编码默认拒绝；未实现功能即使已有权限条目也不能访问，因为对应 View/Service 仍必须未开放或始终拒绝。
- 用户直接 user_permissions 不作为 WMS 业务授权来源；系统管理权限只能由受控角色管理流程配置。若保留直授，需明确审计和普通管理员不可绕过角色边界。
- 为 Super Admin 与 System Admin 保留系统预置角色，禁止普通管理员修改；Super Admin 的权限由服务端特殊身份授权，不能依赖给某 Group 勾选“全部权限”。
- UserProfile.user_type 的条件唯一约束只能保证最多一个 SUPER_ADMIN Profile，并不能保证至少存在一个。服务层还必须验证该 Profile 关联的 Django User 满足 is_superuser=True；仅 canonical Super Admin 可以有 is_staff=True。初始化后普通管理流程禁止修改、清空、降级、替换、禁用、锁定或删除该身份。WMS 安装状态记录在 M2.1 初始化为 initialized=False；只有 M2.2 init_superadmin 完成人工确认和一致性检查后才能改为 True。initialized=True 时若唯一身份缺失或不一致，系统管理操作应失败关闭；仅按需求通过服务器/数据库人工恢复。
- 初始化命令和 AdminSite 必须确认唯一 Profile 与其 User 的 is_superuser/is_staff 状态一致。额外的 is_superuser 或 is_staff 账户不能因此获得 WMS 超级管理员身份或 Django Admin 访问权；常规创建流程一律 is_superuser=False、is_staff=False。
- **WMS 授权不得调用 User.has_perm() / permission_required 作为最终依据。** 活跃 is_superuser 的 Django has_perm() 会直接返回 True，且 ModelBackend 缓存权限到 User 实例。WMS 服务应从 DB 查询 WMSRole 状态、角色关联和固定权限编码；超级管理员仅在 canonical Profile 与关联 User 标志校验通过后才特殊授权。
- Django Admin 使用自己的权限流程。需通过自定义 AdminSite 或等价入口限制仅 canonical WMS Super Admin 进入；普通 System Admin 必须拒绝，即使误设 is_staff 也应拒绝。

### 4.3 账号状态、密码与认证版本

- PENDING 是迁移期间的待确认 user_type，不是普通员工。该用户仍可通过 Django 身份认证；认证成功后仅可访问“账号待确认”页和退出，任何 WMS 首页、业务页、系统管理页及对应 POST/HTTP 请求均由后端拦截。不得给 PENDING 用户分配 WMSRole、功能权限或仓库授权；人工确认类型并完成必要角色/仓库授权后才解除此限制。
- 保留 Django User.is_active 表示禁用；单独的 Profile 锁定状态区分自动锁定（locked_until）和手动锁定（无自动到期且有原因）。禁用、锁定不删除 User、角色、仓库授权或历史关联。
- Profile 保存强制改密标记、临时密码到期时间、失败次数、认证版本及必要的版本字段。last_login 沿用 Django User；created_at 放在 WMS Profile。
- 使用 Django 密码哈希；所有密码输入页面调用 Django 密码验证器。将最小长度改为 12，并新增大写、小写、数字、用户名不相同校验，同时保留常见弱密码校验。调用 set_password() 本身不会替代表单验证。
- 临时密码使用安全随机数生成，仅在创建/重置成功响应展示一次；数据库只存哈希。过期在登录验证和每次受保护请求都检查，过期后用户不能绕过强制改密页面，只能联系管理员重置。
- 登录失败计数按账号持久化；用户名不存在和密码错误使用同一对外提示。达到五次后 locked_until = now + 15 minutes；成功登录或管理员解锁时清零。手动锁定有独立状态和原因，不随 15 分钟自动解除。
- 禁用/锁定、密码重置时在同一事务递增 Profile auth_version。登录成功时把当前版本放入 Session；后续每请求重查数据库，版本不匹配即清 Session。管理员重置密码不保留目标用户任何 Session；超级管理员自助改密在验证旧密码后更新当前 Session 版本，其他 Session 版本失效。
- 角色权限变更和仓库授权变更不必强制登出用户；授权服务每请求读取最新状态。若以后缓存，使用权限/授权版本键，并在更新同一事务中递增。
- “立即失效”验收定义为管理变更提交后用户的下一请求被拒绝；正在执行中的 HTTP 请求不能被反向中断。

### 4.4 当前工作仓库、停用仓库与对象范围

- 在 Profile 保存用户最后使用的仓库外键。保存的是偏好，不是授权凭证；多设备读取同一值，因此切换会影响该用户其他设备。
- 仓库选择 POST 只接受用户可访问且启用的仓库。每次业务请求都重新查询 Profile、授权关系和 Warehouse 状态，不信任 Session/URL 中的 ID。
- 无当前工作仓库时仅允许欢迎/个人资料、退出、仓库选择以及已确认的初始化例外；其余管理和业务页显示“请先选择当前工作仓库”。
- 第一个仓库不存在时，为唯一 WMS Super Admin 提供受限的 bootstrap 创建路径，仅创建仓库资料，不允许由此写入库存/单据；创建完成后仍按需求手动选择工作仓库，不自动选择第一个。
- 区分两个互斥上下文：CurrentWarehouseContext 仅指启用且已授权、可作为工作仓库的仓库；HistoricalWarehouseReadContext 仅指已停用仓库的只读历史查询上下文。历史上下文不能写入 Profile.last_warehouse，不能显示为当前工作仓库，也不能调用任何写 Service。
- 停用仓库继续保留用户授权和历史记录。一般工作仓库选择器只列启用仓库；历史只读入口要求用户仍有保留的仓库授权（Super Admin 可访问全部），显式标记为历史上下文。仅允许需求范围内的历史库存/历史单据读取；所有 POST/写方法、收货、库存变化和其他业务处理在 View 与 Service 双重拒绝。
- 业务列表使用 warehouse_id=current_warehouse.pk 限制 queryset；单据详情使用“当前仓库 queryset + 对象 ID”取对象。非当前仓库/未授权 ID 建议返回 404，避免确认资源存在。
- 每个仓库范围 View 和业务 Service 都必须验证功能权限、用户仓库授权、目标对象属于请求上下文中的仓库、对象/仓库业务状态；写入还要验证目标仓库启用且为当前工作仓库。用户/角色等全局管理操作虽无单一业务仓库对象，仍须验证相应系统管理权限、当前工作仓库前置要求、目标对象管理边界和状态。
- 普通业务用户的读权限还需满足角色功能权限；停用仓库只开放需求认可的历史只读页面，不开放当前业务操作。

### 4.5 SQLite 乐观锁与事务

- 用户、WMSRole、Warehouse 均有整数 version，编辑表单返回读取时版本。
- UserProfile、WMSRole 和现有 Warehouse 的 version 字段在 M2.1 模型基础迁移中建立；Warehouse 其他新业务字段可在 M2.7 分阶段补充。
- 写入使用条件更新实现 compare-and-swap：只对 pk=目标 AND version=表单版本 AND 必需状态仍匹配的行执行更新，并在同一 SQL 中 version = F("version") + 1。更新行数为 0 表示版本过期或状态已变化，返回冲突提示，不覆盖他人修改。
- M2.3 开始新增公共乐观锁服务并应用于用户更新；M2.4 角色更新和 M2.7 仓库更新必须复用同一实现，不得复制出不同版本逻辑。
- 对象更新、Group/Permission/User-Warehouse M2M 变更、版本递增和 OperationLog 在一个 transaction.atomic() 块内提交；任何一步失败全部回滚。
- SQLite 不提供可依赖的行级 SELECT FOR UPDATE。不可将其作为并发控制方案。优先使用带版本条件的 SQL UPDATE；发生 database is locked 时回滚并给出可重试提示，不能吞异常或声称保存成功。
- 所有管理路径（包括 Admin 中如获准保留的写操作）必须经过版本检查；不允许有绕开版本的第二写入入口。M2.10 将版本条件更新与统一审计事务合并并完成跨模型并发回归。
- 测试至少覆盖确定性的过期版本冲突、版本递增、对象状态改变后旧表单被拒绝；必要时另加多连接 SQLite 并发测试，并记录 SQLite 锁竞争的限制。

### 4.6 Warehouse 旧数据人工补录

1. 部署迁移前导出 Warehouse 主键、名称以及关联数量，用于人工盘点；不输出或改写数据库文件作为本次规划操作。
2. 第一条 schema 迁移先增加新字段为可空或只对可安全推导字段提供默认值，不伪造 code、warehouse type、country、city、postal code 或 address。
3. 管理员通过受控管理页面/部署前一次性人工维护清单为每个既有仓库补齐必填资料；校验 code 全局唯一和格式，确认名称与真实地址。
4. 用数据核对清单验证原 Warehouse 主键不变、Location/Inventory/InboundOrder 等外键仍指向原仓库。
5. 补录完成且核验通过后，再通过后续迁移把必填字段设为 NOT NULL 并增加约束。若未补齐，不继续收紧约束或部署后续依赖功能。
6. 新增的首个仓库在受限 bootstrap 页面填写完整真实资料；不得用默认/虚构业务值绕过必填校验。

现有 User 同样先通过 Profile 扩展和数据迁移回填。M2.1 将旧账号 user_type 暂置为 PENDING/待确认，绝不统一默认 NORMAL_USER，也不根据 Django is_superuser/is_staff 自动推断 WMS 身份；未完成人工确认的 PENDING 账号不具备任何 WMS 角色/权限。姓名若无法从已有 first_name/last_name 得到，不在迁移中编造；M2.1 full_name 允许为空，待受控用户管理流程补齐后再设为必填。

迁移前须人工核对既有账号的 is_superuser/is_staff 与业务身份。不得仅因某账号当前是 Django superuser/staff 就自动认定为 WMS Super Admin；若现有账号多于一个或身份不明，先停止启用唯一管理员策略，按部署人员确认的账号清单处理。Profile.user_type 的条件唯一索引不会解决跨表 User 标志不一致，也不会阻止初始化后身份缺失，后两项由初始化状态、服务层检查和受控恢复流程保障。

### 4.7 Django Admin 边界

- /admin/ 暂保留，但仅 canonical WMS Super Admin 可进入。普通 System Admin、普通员工、PENDING 账号和任何未完成 WMS 初始化的 Django staff/superuser 均拒绝。
- 审查 hello/admin.py 当前注册的全部模型：Customer、Product、CustomerProduct、Warehouse、Location、Inventory、InboundOrder、InboundItem、OutboundOrder、OutboundItem、InventoryTransaction。另检查 Django Auth 自动注册的 User 和 Group。对每个 ModelAdmin 明确 add/change/delete/action/import 权限，不能只检查菜单。
- Inventory 和 InventoryTransaction 必须禁止通过 Admin 新增、修改或删除；库存只能由受控库存 Service 写入，流水只追加。
- InboundOrder、InboundItem、OutboundOrder、OutboundItem 等关键单据，在没有通过 WMS Service 的 Admin 集成前必须只读或移除直接编辑入口；单据状态和库存副作用不能由 Admin 表单直接改。
- Warehouse、User、Group/WMSRole、认证状态、权限关联等由 WMS 页面/Service 管理。Customer、Product、CustomerProduct、Location 等现有 Admin CRUD 也要逐项检查；若没有相同的授权、仓库范围（适用时）、对象状态、版本和审计保护，M2 期间改为只读或关闭写权限。若现有业务依赖这些 Admin 写入口，先确认并提供受控替代流程，不能默默造成业务中断。
- Super Admin 访问 Django Admin 不代表可绕过保护。默认 UserAdmin/GroupAdmin 的用户类型、is_superuser、is_staff、密码、组/权限修改入口必须受限；不得保留直接改身份、库存、库存流水、单据状态或仓库状态的旁路。
- 不注册 OperationLog 为可编辑对象；若超级管理员需要浏览，仅考虑只读视图。若允许 Admin 变更，必须证明其审计与 WMS UI 等价。

Super Admin 的 AdminSite 访问条件必须同时验证唯一 Profile、其关联 User.is_superuser=True、User.is_staff=True、User.is_active=True 且未锁定。只有该 canonical 用户可拥有 is_staff=True；AdminSite 不能只用 is_staff 或 is_superuser 判断。

### 4.8 OperationLog 扩展与保护

- 保留当前 OperationLog 表及历史记录，扩展标准 before_data、after_data JSON 快照，保留 details 兼容字段；对象业务编号/名称作为当时快照保存，操作者和时间不可缺失。
- 为用户、角色、权限、Warehouse 状态/编号、用户仓库授权、密码重置/变更、锁定/解锁等要求中的行为统一定义 operation code、模块、对象和允许记录的字段。
- 审计服务接收明确的字段白名单，不自动序列化 Model、Form.cleaned_data、request.POST 或密码对象；对键名和嵌套结构应用敏感字段过滤（password、temporary password、token、session 等），并有测试证明明文/哈希密码均不入日志。
- 操作变更与审计写入同库同事务；失败则整体回滚。不得捕获后忽略审计失败。
- 普通用户不能访问审计管理入口。应用层不提供 UPDATE/DELETE；SQLite 评估使用数据库触发器拒绝改写和删除，并通过备份、文件权限和恢复流程保护数据库文件。
- SQLite 数据库所有者仍可以直接操作数据库文件或删除触发器，因此“不可篡改”的边界应表述为防止应用普通路径修改；更高保证需受控主机访问、只读备份/外部副本及审计监控。
- 触发器会影响使用 flush 的测试清理方式。实现阶段需制定独立测试数据库生命周期策略，并验证全量测试可执行，不可为方便测试而在生产路径关闭保护。
- 永久保留不等于无需备份。运维交付须定义定期备份、异地/离线副本、恢复演练和访问审计；不配置自动清理或过期删除。

## 5. M2 分阶段实施计划

每阶段按“目标、文件、模型/迁移、后端、前端、测试、验收、影响”列明。实际文件名可在阶段开始前根据现有结构细化，但不得扩展到无关重构。

### M2.1 用户与角色基础模型

- **目标：** 安全地为现有 User 增加 WMS Profile 和角色元数据，为后续权限与管理页建立数据基础。
- **文件：** 修改 hello/models.py、hello/admin.py；新增 hello/migrations/0004_...py；新增 hello/tests/test_system_models.py 和迁移测试（建议 hello/tests/test_system_migrations.py）。
- **模型/迁移：** UserProfile OneToOne 关联现有 AUTH_USER_MODEL，M2.1 字段严格限定为：user、user_type、full_name、phone、created_at、version。full_name 初始允许 NULL/blank；旧用户 user_type 初始为 PENDING/待确认，或在数据迁移中暂时允许为空，不能统一设为 NORMAL_USER。M2.1 不加入 last_warehouse（留到 M2.9），也不加入 auth_version、锁定、失败计数、临时密码和强制改密字段（留到 M2.2）。新增 WMSRole OneToOne 关联 Django Group，含 role_type、description、is_active、version、created_at；用户角色底层关系可复用 User.groups，但由 WMSRole 元数据限定。增加 RoleNameReservation 名称注册表。增加 WMSInstallationState 单例状态记录，initialized 默认 False；迁移不得推断或写成 True。UserProfile.user_type 对 SUPER_ADMIN 建条件唯一约束，只能保证最多一个 Profile，不能保证初始化后至少一个。UserProfile、WMSRole 和现有 Warehouse 都在本阶段加入 version 字段。
- **后端：** 旧 User Profile 回填为 PENDING/待确认；迁移不得根据 User.is_superuser 或 User.is_staff 自动映射 user_type，不得自动赋予 WMSRole、WMS 权限或仓库授权。预置 Super Admin/System Admin Group 前，必须先执行冲突预检。若发现同名 Group，迁移命令在任何预置/包装写入前安全停止，并明确报告冲突 Group 的名称和 ID；不得自动包装为 WMSRole、不得自动继承其成员或权限，也不得自动删除、覆盖、重命名或修改该 Group。管理员须人工检查历史 Group 用途、成员和权限，明确决定改名，或在确认安全后显式映射；若选择映射，用户成员关系和权限仍须人工逐项确认，不得自动继承。人工处理完成并留有明确映射/处理结果后，重新运行迁移命令。仅无冲突或已完成显式人工处理后才建立预置 WMSRole。M2.1 不自动认定超级管理员已初始化，不开放用户管理 UI。普通管理流程不能修改、清空、降级、替换、禁用、锁定或删除 Super Admin 身份。
- **前端：** 无新页面；不改变现有菜单和业务流程。
- **测试：** 模型关系与完整 Profile 字段/空值规则、SUPER_ADMIN 条件唯一约束（最多一个）、WMSInstallationState 默认 False 且迁移不置 True、既有 User 的 user_type 为 PENDING/空而非 NORMAL_USER、迁移不根据 is_superuser/is_staff 推断身份、迁移不为旧用户添加 WMS 授权 Group/WMSRole、未确认历史 Group 不包装、不继承成员/权限、预置 Group 同名冲突时在写入前安全停止并精确报告名称/ID且不修改原 Group、不产生部分预置数据、人工改名/显式映射后可重新执行、多个普通角色关系、inactive role 保留用户关联、既有 User.groups/User.user_permissions 保持、OperationLog.operator 及历史日志关联保持、旧用户不自动加入 WMS 预置 Group 或 WMSRole（M2.6 再验证旧 Group/直接权限不能授权）、迁移回填、三类 version 字段。
- **验收：** 迁移保留现有 User、Group、User.groups、User.user_permissions、Warehouse、OperationLog 和业务数据关联；旧账号不自动获得 WMS 身份、角色或权限；同名历史 Group 冲突时在写入前安全停止并报告冲突名称和 ID，不改动/删除/覆盖/包装该 Group，且无部分写入；管理员人工检查并改名或显式映射后可重新运行迁移；UserProfile 字段和延后字段边界符合本阶段定义；数据库保证最多一个 Super Admin Profile，初始化状态仍为 False。M2.1 不把任何账号确认为超级管理员，也不改变 WMSInstallationState.initialized。
- **现有功能影响：** 不修改入库/库存业务逻辑；部署迁移不得重建默认 User。
- **暂停关卡：** M2.1 完成后汇报 Diff、迁移内容、测试结果、数据兼容风险，等待用户审查确认；**未获确认不得开始 M2.2**。

### M2.2 超级管理员初始化与账号安全

- **目标：** 建立幂等初始化、密码策略、临时密码、锁定、强制改密和 Session 撤销机制。
- **文件：** 修改 hello/models.py、web_project/settings.py、web_project/urls.py、hello/middleware.py；新增 hello/management/commands/init_superadmin.py、账号安全 Service/Form、认证/改密模板和 hello/tests/test_account_security.py。
- **模型/迁移：** Profile 增加 auth_version、失败计数、锁定模式/到期、临时密码到期、must-change 标记；如果 M2.1 已预留，避免重复迁移。
- **后端：** 安全随机临时密码；密码复杂度验证；账户失败锁定；认证版本写入和每请求校验；禁用/锁定/重置密码使旧 Session 下次请求失效。init_superadmin 是部署人员在服务器上运行的受控命令行管理命令，不依赖尚未初始化的 WMS Super Admin 登录或任何 WMS 管理页面；仅在 initialized=False 时执行，要求部署人员人工选择/确认唯一 Super Admin 身份，并完成影响 Super Admin/System Admin 预置 Group 创建的历史同名冲突处理；不要求所有历史用户完成身份确认，无法确认者可继续保持 PENDING，且不得因此阻止初始化。命令不得根据 is_superuser/is_staff 自动挑选身份；必须确保只有经人工确认的目标账号成为 canonical Super Admin。命令先校验没有多个 SUPER_ADMIN Profile，并仅将已人工确认的目标 Profile 设为 SUPER_ADMIN、关联 User 可被明确指定为 is_superuser=True/is_staff=True，并检查目标账号以外的所有 User 是否存在 is_staff=True 或 is_superuser=True；如发现此类历史 Django 管理员账号，必须列出账号信息并安全停止初始化，命令不得自动修改、降级或禁用。部署人员须人工检查；对确认不应保留 Django 管理权限的非目标账号，由部署人员手动将 is_staff 和 is_superuser 均设为 False，然后重新运行命令并重新执行全部一致性检查。这些账号可继续保持 PENDING，无需完成 WMS 身份确认。初始化完成后，只有经人工确认的目标 Super Admin 可保留 is_staff=True 和 is_superuser=True；仅全部一致性检查通过后，在同一事务设置 canonical Profile、用户标志和 WMSInstallationState.initialized=True。重复执行不得创建第二个或自动替换/重置现有身份；若 initialized=True 但身份状态不一致则失败关闭，不能普通重置。普通用户创建固定 is_superuser=False/is_staff=False。部署流程禁用或拦截会创建额外 staff/superuser 的普通入口。初始密码由部署人员交互提供，避免命令行参数或日志泄露。
- **后端：** PENDING 用户仍可通过 Django 身份认证；登录后 AccountSecurityMiddleware 只放行精确的账号待确认页面和退出功能，其他请求在调用 View 前被拦截，包括首页、业务页面、系统管理页面以及 POST/构造请求。不得把未登录认证页的通配豁免误用于已登录 PENDING 用户。init_superadmin 是部署人员在服务器上运行的受控命令行管理命令，不依赖尚未初始化的 WMS Super Admin 登录或任何 WMS 管理页面；仅在 initialized=False 时执行，要求部署人员人工选择/确认唯一 Super Admin 身份，并完成影响 Super Admin/System Admin 预置 Group 创建的历史同名冲突处理；不要求所有历史用户完成身份确认，无法确认者可继续保持 PENDING，且不得因此阻止初始化。命令不得根据 is_superuser/is_staff 自动挑选身份；必须确保只有经人工确认的目标账号成为 canonical Super Admin。命令先校验没有多个 SUPER_ADMIN Profile，并仅将已人工确认的目标 Profile 设为 SUPER_ADMIN、关联 User 可被明确指定为 is_superuser=True/is_staff=True，并检查目标账号以外的所有 User 是否存在 is_staff=True 或 is_superuser=True；如发现此类历史 Django 管理员账号，必须列出账号信息并安全停止初始化，命令不得自动修改、降级或禁用。部署人员须人工检查；对确认不应保留 Django 管理权限的非目标账号，由部署人员手动将 is_staff 和 is_superuser 均设为 False，然后重新运行命令并重新执行全部一致性检查。这些账号可继续保持 PENDING，无需完成 WMS 身份确认。初始化完成后，只有经人工确认的目标 Super Admin 可保留 is_staff=True 和 is_superuser=True；仅全部一致性检查通过后，在同一事务设置 canonical Profile、用户标志和 WMSInstallationState.initialized=True。重复执行不得创建第二个或自动替换/重置现有身份；若 initialized=True 但身份状态不一致则失败关闭，不能普通重置。普通用户创建固定 is_superuser=False/is_staff=False。部署流程禁用或拦截会创建额外 staff/superuser 的普通入口。初始密码由部署人员交互提供，避免命令行参数或日志泄露。
- **前端：** 登录错误统一提示；锁定剩余时间；强制改密页只允许改密/退出；管理员创建/重置后一次展示临时密码。
- **测试：** 初始化幂等、第二个管理员拒绝、initialized=False 时普通登录不能进入管理界面、初始化命令无需 WMS 登录；测试必须证明命令要求人工指定并确认唯一目标账号、只有该账号成为 canonical Super Admin；测试存在其他未确认 PENDING 账号时初始化仍可成功，且这些账号不获得 WMS 角色/功能权限/仓库授权并继续被后端限制；测试预置 Group 同名冲突未处理时安全停止；测试目标以外存在 is_staff=True 或 is_superuser=True 的历史账号时，命令列出账号信息并安全停止且不改动账号；部署人员手动将确认不应保留 Django 管理权限的账号两项标志设为 False 后，重跑命令会重新执行完整检查并成功；这些账号可保持 PENDING；最终只有目标 Super Admin 保留两项 True；失败 5 次锁定 15 分钟、成功/解锁清零、临时密码过期、强制改密、普通改密边界、禁用/锁定/重置后旧 Session；PENDING 用户可认证但仅可访问账号待确认页与退出，首页/入库/库存/系统管理及所有直接 URL、GET/POST 请求均被后端拦截，未触发被保护 View；管理员确认身份并完成角色/仓库授权后才可按授权访问。
- **验收：** 未通过密码策略的密码在服务端拒绝；所有受保护请求重新验证状态；PENDING 用户仅能查看账号待确认页面和退出，任何 WMS 路由与构造请求不能绕过拦截；初始化只要求人工确认唯一目标 Super Admin 账号并完成预置 Group 名称冲突处理，不要求确认全部历史用户；其他未确认账号可保持 PENDING，不能阻止初始化，且无任何 WMS 角色、功能权限或仓库授权并持续受后端访问限制；只有人工确认的目标账号成为 canonical Super Admin 并保留 is_staff=True、is_superuser=True；其他历史账号若存在任一标志为 True，命令列出账号信息并停止且不自动修改，须部署人员人工审查并处理、重跑后通过全部检查；其他未确认账号可继续 PENDING，无需完成 WMS 身份确认；Super Admin 首次初始化仅由受控命令完成；密码内容不进入技术日志和业务审计。
- **现有功能影响：** 登录及 /accounts/ 豁免行为会收紧；需保留正常登录、退出和现有测试。

### M2.3 用户管理页面与个人资料

- **目标：** 提供用户列表、创建、编辑、个人资料和账号状态管理。
- **文件：** 新增 hello/forms.py、用户管理 Service/Views、用户 URL、用户列表/创建/编辑/个人资料模板和 hello/tests/test_user_management.py；修改 hello/urls.py、hello/templates/hello/base.html、hello/admin.py。
- **模型/迁移：** 复用 User/Profile/Role 关系和 M2.1 建立的 version 字段；不重复建角色/仓库关系。
- **后端：** 新增公共乐观锁 Service，使用带 expected_version 的条件更新和版本递增，先应用于用户编辑/状态变更；零行更新视为冲突。明确 Super Admin/System Admin/Normal User 操作边界；禁用代替删除；用户管理流程不能写 is_superuser/is_staff/user_type 的 Super Admin 特权字段；自助资料字段白名单；重置密码接入安全服务。只有具备相应管理权限的管理员可将 PENDING 改为人工确认后的正式 user_type，并分配必要角色和仓库；确认前不授予任何 WMS 角色、功能权限或仓库授权。
- **前端：** 按需求实现组合筛选、20/50/100 分页、状态标签、角色与仓库显示、确认和一次性临时密码。
- **测试：** 创建/编辑、筛选分页、个人资料允许/禁止字段、用户禁用/启用、管理员不能管理同级或 Super Admin、不可删除、密码仅一次展示、用户版本过期冲突及并发状态改变、PENDING 只能由授权管理员人工确认转换且转换前没有任何 WMS 授权。
- **验收：** 伪造 POST 字段不能提升类型、is_superuser、is_staff、角色或状态；用户编辑已应用公共乐观锁。所有管理操作记录审计（审计写入在 M2.10 统一事务收口，但不得因阶段先后留下未审计生产版本）。
- **现有功能影响：** Django Auth User Admin 入口须封锁修改旁路；不改变入库业务数据。

### M2.4 角色管理页面

- **目标：** 管理普通业务角色及两个不可修改的预置角色。
- **文件：** 新增/修改角色 Views、Forms、URL、列表/编辑模板、hello/tests/test_role_management.py；修改导航和 Admin 限制。
- **模型/迁移：** WMSRole 元数据、RoleNameReservation 名称全局唯一约束及 version 字段在 M2.1 已建；若需调整只能新增迁移。
- **后端：** 角色不删除；停用保留 Group 和用户关系，不参与权限计算且不释放名称；改名时旧名称仍由 RoleNameReservation 占用，新名称未被任何当前或历史角色用过才可保存；Group/WMSRole ID 保持不变。System Admin 仅能操作普通业务角色；预置角色不可编辑。
- **前端：** 列表筛选、分页、关联用户、权限数量、启停确认、停用角色从已有用户移除但不允许新分配。
- **测试：** 当前名称唯一、改名前名称被保留、任何角色不能复用历史名称、停用不释放名称、角色不允许删除、角色 ID 改名不变、停用/启用恢复关联、权限边界、普通管理员不能操作系统角色、旧版本提交拒绝。
- **验收：** 角色删除入口不存在；停用角色不可分配且名称持续占用；改名后 ID 不变、旧名称不可复用；角色编辑不能通过 Admin/POST 伪造更高 role_type。
- **现有功能影响：** 未变更的 Django Groups 不自动变成 WMS 角色，避免历史 Group 权限意外开放。

### M2.5 固定权限目录与权限依赖配置

- **目标：** 建立可审查的权限编码目录、模块分组及依赖关系。
- **文件：** 新增权限目录/常量/校验服务和 hello/tests/test_permission_catalog.py、test_permission_dependencies.py；修改角色编辑模板及权限配置视图。
- **模型/迁移：** 建立固定 codename 与 Django Permission 记录的映射；初始权限由迁移或可靠的 post-migrate/seed 命令创建并可重复运行。Future code 可登记但标记 implemented=False。
- **后端：** 普通管理员不能授予用户/角色/仓库等系统管理权限；保存权限时服务端验证 view-action 依赖及实现状态。
- **前端：** 按模块展开/收起、全选、依赖自动勾选、选择计数、保存前预览清单。
- **测试：** 编码稳定性、依赖联动、伪造无效 codename、未实现权限不能获得实际路由访问。
- **验收：** 未在固定目录中的权限一律拒绝；系统权限限制同时有后端测试。
- **现有功能影响：** 现有 hello.view_inventory 需映射为固定 WMS codename；迁移前确认历史 Django Permission/Group 是否需保留，但不能自动给所有人授权。

### M2.6 多角色权限并集与即时生效

- **目标：** 为所有 WMS 视图和服务提供一致的权限校验，且权限变更无需重登录。
- **文件：** 新增 hello/services/wms_permissions.py、必要的装饰器/context processor；修改 hello/views.py、web_project/settings.py、AdminLTE 菜单和权限测试。
- **模型/迁移：** 首选每请求数据库读取，无需额外缓存字段；若性能评估后引入缓存，需加权限 generation 字段并迁移。
- **后端：** 合并所有启用 WMSRole 的 Group.permissions；User.groups 和 User.user_permissions 不直接作为最终 WMS 权限；忽略直接 User 权限和未包装的 Group；Super Admin 通过唯一身份检查得到目录中的全部已定义权限；每个操作校验 action 与 view 权限。
- **前端：** 菜单只调用同一授权服务做展示；不把菜单可见当成授权成功。
- **测试：** 两角色权限并集、禁用角色立即移除权限、同 User 实例缓存测试、撤权后下一请求和 POST 立即拒绝、Super Admin 唯一性。
- **验收：** 未登录、无权限和权限过期的直接 URL/POST 均被拒绝；未实现功能仍不可访问。权限校验先完成不代表仓库范围完整。
- **现有功能影响：** 现有 permission_required 逐步替换为 WMS 服务检查；入库/库存仓库范围要到 M2.9 完整接入前都不得将该中间版本发布到生产。

### M2.7 仓库管理与仓库数据补录

- **目标：** 提供仓库资料、编号、启停、统计与历史数据维护。
- **文件：** 修改 hello/models.py、Warehouse 迁移、仓库 Forms/Views/URLs/模板、AdminSite；新增 hello/tests/test_warehouse_management.py 和迁移兼容测试。
- **模型/迁移：** 添加 code、类型、地址、联系人、面积 Decimal、is_active、created_at；复用 M2.1 version；增加编号历史/保留模型；不删除仓库。
- **后端：** 部署前管理员人工补全既有 Warehouse 必填字段；补录完成再设置 NOT NULL；所有状态和编号变更复用 M2.3 公共乐观锁服务，采用 version 条件更新并写审计；停用允许有库存/未完成单据，但暂停写操作。
- **前端：** 仓库列表、筛选、分页、创建/编辑、编号修改确认、启停确认；统计仅计 AVAILABLE SKU 数和件数；无真实托盘数据则不显示托盘数。
- **测试：** code 唯一、旧编号不能复用、面积精度、人工补录门槛、关联主键保留、有库存/未完成单据停用、停用后历史可读/新写入拒绝、重新启用继续处理、Warehouse 旧 version 提交冲突。
- **验收：** Warehouse 原主键和库存/库位/单据关系保持；未补全必填信息不能收紧约束或上线后续阶段；并发旧版本不能覆盖新数据。
- **现有功能影响：** Warehouse 的创建入口从裸 Admin 转到 WMS 页面；bootstrap 创建作为第一个仓库的受限例外。
- **发布限制：** 仓库资料和状态能力完成仍不代表全站仓库授权已接通；M2.9 完成前不发布任何 M2.6–M2.9 中间版本到生产。

### M2.8 用户仓库授权

- **目标：** 实现用户多仓授权、撤销及权限即时生效。
- **文件：** 新增授权 Service/测试；修改用户 Forms/Views/模板、仓库选择器数据来源及 hello/tests/test_warehouse_authorization.py。
- **模型/迁移：** User/Profile 与 Warehouse M2M 及约束；授权记录可用 through model 增加操作者/时间，是否需要单独字段由审计方案决定。
- **后端：** 仅可分配启用仓库；普通管理员被限制在自己授权的仓库集合；每次用户管理 View/Service 校验管理功能权限、目标用户管理边界、角色/状态，并在授权变更时检查所分配仓库属于管理员可分配范围；每次仓库业务请求实时校验仓库授权；撤销不删除历史业务关系。
- **前端：** 多选、已授权预选、撤销二次确认、停用仓库保留但不能新授权。
- **测试：** 多对多、管理员范围、撤销后旧 Session 下一请求拒绝、停用仓库授权保留、其他仓库不受影响。
- **验收：** 伪造 POST 授权 ID、直接 URL 和旧页面提交均不能越权。仓库范围尚未覆盖现有业务的状态不得发布到生产。
- **现有功能影响：** 入库和库存页将基于授权仓库列表，不再因用户输入任意 warehouse_id 返回数据。

### M2.9 当前工作仓库与旧业务范围接入

- **目标：** 每用户保存最后仓库，多设备共享；所有相关 View/Service 检查当前仓库和单据归属。
- **文件：** 修改 Profile 迁移、Middleware、hello/views.py、hello/urls.py、hello/templates/hello/base.html；新增仓库切换页/测试 hello/tests/test_current_warehouse.py、test_warehouse_scope_security.py。
- **模型/迁移：** Profile.last_warehouse FK；初始为空，不自动设置第一个仓库。
- **后端：** 区分 CurrentWarehouseContext（启用、获授权、可作为当前工作仓库）与 HistoricalWarehouseReadContext（停用仓库、授权用户只读、不能写入 last_warehouse）。每个仓库业务 View 和业务 Service 对每次请求/写入都校验功能权限、仓库授权、对象归属和业务状态；写入额外要求仓库启用且匹配当前工作仓库。不能只依赖 Middleware，因为 Service 可能被其他 View/Admin/命令调用。用户/角色/仓库管理 View/Service 也要校验功能权限、操作者可管理范围、目标对象归属边界和对象当前状态；适用仓库范围时必须同时检查管理员本人的仓库授权。
- **后端：** 选择仓库 POST 校验启用与授权；bootstrap 仅 canonical Super Admin 且只创建首仓；历史上下文仅允许授权用户读取历史库存/历史单据，不允许任何写方法。URL/表单中传入的 warehouse_id 不能作为授权凭证。
- **前端：** Navbar 工作仓库选择器；无仓库提示；停用仓库不出现在当前工作仓库选择器；另为有权限历史查询提供只读入口。
- **测试：** 多设备共享最后值的模型行为、未选仓库阻断、首仓 bootstrap 边界、历史上下文不能成为当前仓库、停用仓库只读且所有写方法拒绝、URL/POST 换单、伪造 current warehouse ID、未授权仓库、跨仓单据 ID、角色撤销后提交及错误业务状态拒绝。
- **验收：** 入库列表/创建/明细/详情/收货和库存列表都严格限制到当前工作仓库或获准的 HistoricalWarehouseReadContext；每个 View 与 Service 均重新校验适用的功能权限、授权、对象归属和业务状态；没有绕开路径。M2.9 全部安全测试通过前，不得部署 M2.6–M2.9 的中间版本到生产。
- **现有功能影响：** 会收紧当前未隔离的入库和库存访问范围；保持合法单仓流程不变并增加回归测试。M2.6–M2.9 中间状态限开发/测试环境，生产发布需等待范围校验覆盖完成和 M2.11 放行。

### M2.10 管理审计与并发控制

- **目标：** 所有关键管理行为留下长期、可追溯、不能通过普通应用接口改写的记录；过期编辑安全失败。
- **文件：** 修改 OperationLog、迁移、hello/services/operation_log.py、管理 Services/Views、AdminSite；新增 hello/tests/test_management_audit.py、test_optimistic_lock.py。
- **模型/迁移：** before/after JSON、对象编码/名称快照；复用 UserProfile/WMSRole/Warehouse 的 version；SQLite 审计 UPDATE/DELETE 防护触发器（需验证测试 DB 生命周期）。角色名称注册表覆盖当前名与历史名。
- **后端：** 事件白名单和敏感键过滤；审计写入与对象变更同一 transaction.atomic 事务；版本条件更新、相关 M2M 更新和审计作为一个原子操作；M2.10 完成所有管理模型统一审计事务收口及并发回归。Admin 中关键变更只读或调用同一 Service。
- **前端：** 无独立日志查询页；展示版本冲突提示和重要动作二次确认。
- **测试：** 每种关键动作前后快照、密码和临时密码不入日志、日志修改/删除被拒、审计失败时业务事务回滚、名称历史保留、同版本成功/旧版本失败、状态变更后旧表单拒绝、User/Role/Warehouse 并发冲突回归。
- **验收：** 覆盖需求第 8 节所有审计事件；角色改名/停用不释放名称；User/Role/Warehouse 均走同一乐观锁服务；长期保留无自动清理；数据库备份/恢复演练由部署验收证明。
- **现有功能影响：** 兼容现有收货日志和历史记录；不删除或改写历史日志。

### M2.11 完整回归与安全验收

- **目标：** 完成 M2 整体功能、权限边界、部署迁移和既有业务保护验收。
- **文件：** 补齐 hello/tests/ 系统管理和跨模块测试；审查所有改动文件、URL、迁移、配置与模板；更新必要的部署/补录操作说明。
- **模型/迁移：** 在测试数据库执行完整迁移链和旧数据升级用例；确认开发数据库不被测试破坏。
- **后端：** 审核所有敏感 GET/POST、Session 状态、User/Group/Admin 入口、全部 Admin 注册模型写权限、仓库筛选和旧单据访问；每个 View 和业务 Service 对适用请求验证功能权限、授权范围、对象归属和业务状态。
- **前端：** 验证 AdminLTE 4 布局、权限菜单、确认交互、分页和仓库选择器。
- **测试：** 全量 Django 测试通过；权限测试均有正向/反向；多设备 Session、停用/锁定、仓库访问、角色变更、并发冲突、审计和现有入库库存回归齐备。
- **验收：** 对照需求第 14 节十项原则逐项提供测试证据；M2.6–M2.9 的仓库范围安全门槛和 M2.10 审计/并发回归通过后方可部署生产；不删除旧测试，不无理由跳过测试。
- **现有功能影响：** 只有在完整回归通过、迁移备份与恢复计划审查后才可提出交付；本阶段仍需按流程汇报并等待确认。

## 6. 跨阶段文件清单（规划）

### 预计修改的现有文件

- hello/models.py
- hello/middleware.py
- hello/views.py
- hello/urls.py
- hello/admin.py
- hello/services/operation_log.py
- web_project/settings.py
- web_project/urls.py
- hello/templates/hello/base.html
- hello/templates/registration/login.html
- hello/migrations/ 中新增迁移
- hello/tests/ 中新增及必要的回归测试

### 预计新增的模块/页面（实际命名可在阶段开始时确认）

- WMS 用户/角色/仓库/权限/Session 服务模块
- 用户管理、角色管理、仓库管理的 Forms/Views/URLs
- 用户列表/编辑、角色列表/权限配置、仓库列表/编辑、个人资料、强制改密、仓库选择器模板
- init_superadmin 管理命令
- 必要的迁移数据核对/人工补录说明

本计划没有创建上述任何代码文件。

## 7. 需进一步确认的问题

以下问题不改变已确认业务规则，仅需确认实现边界：

1. **系统管理权限清单：**用户、角色、仓库的查看/创建/编辑/启停/授权 codename 尚未逐项列明，建议 M2.5 开始前确认固定权限目录及 System Admin 预置权限。
2. **角色名称比较规则：**需求规定名称全局唯一且历史名称不可复用，但没有规定大小写/首尾空格是否归一化。建议确认采用大小写不敏感、trim 后唯一，避免 A/a 或尾随空格形成重复角色。
3. **Super Admin 的 Django Admin 写范围：**确认 Super Admin 仅访问 Admin 页面用于诊断/只读；如确需直接写某些模型，必须逐项列出并接入同样的 Service、版本和审计。普通管理员始终禁止访问。
4. **现有 Admin 操作依赖：**当前 hello.admin.py 对基础资料、入库/出库单、库存和流水提供默认 ModelAdmin 入口。请确认哪些模型的直接 Admin 写操作目前被实际业务使用；对 Inventory/InventoryTransaction 将禁止 Admin 写入，对订单等关键模型将只读/移除入口，其他模型需有受控替代或审计方案。
5. **旧账号确认责任人：**PENDING 账号在人工确认前的访问限制已明确；仍需明确由哪类管理员/部署人员负责核实历史账号身份、姓名和目标 WMS 用户类型。
6. **旧用户姓名补录：**现有 User 无 full_name 字段；无法从 first_name/last_name 得到姓名时，需管理员补录后再设为必填。
7. **审计不可修改测试：**SQLite 触发器会影响测试数据库的 flush/清理策略。需确定独立测试 DB 生命周期或专用维护清理流程，同时保留触发器保护测试的真实性。
8. **备份交付边界：**数据库备份和日志保护属于 M2 上线验收；需确定备份频率、存放位置、保留期限、恢复演练责任人。业务日志长期保留规则不变。

## 8. 需求内部冲突与处理状态

用户本轮确认的首仓 bootstrap、停用仓库只读历史、账号级共享工作仓库、Admin 访问、Super Admin 数量、权限目录、人工补录和托盘统计规则已纳入本计划。与原始需求逐项对照如下：

| 对照项 | 原始需求 | 本轮修订 | 冲突判断 |
| --- | --- | --- | --- |
| Super Admin 数量与初始化状态 | 最多一个；设置 Django is_superuser=True；初始化创建 | 条件唯一约束仅保证最多一个；M2.1 initialized=False，M2.2 人工确认/校验通过后才置 True | 无冲突，是对初始化生命周期的技术细化；普通管理操作不得替换身份 |
| 旧 User 身份迁移 | user_type 必填且三类用户类型 | M2.1 迁移阶段暂用 PENDING/待确认（或 nullable）；不根据 Django flags 推断，未确认账号无 WMS 权限 | 无冲突；PENDING/nullable 仅为安全迁移阶段，最终业务类型仍由人工确认 |
| PENDING 用户访问 | 普通员工无角色时可访问欢迎首页和个人账号信息 | PENDING 是迁移期间未确认状态；即使认证成功也仅可进入账号待确认页和退出，其他所有 WMS 请求后端拒绝 | 无冲突；PENDING 不是已确认的 Normal User，属于更严格的过渡状态；转为正式身份并授权后适用对应规则 |
| 预置 Group | 复用 Django Group/Permission | 预置前检查同名历史 Group；冲突即停止并报告，管理员检查后改名或显式映射并重跑；不自动包装/继承/删除/覆盖/修改 | 无冲突；保护现有 Group 及其用户/权限关联 |
| is_staff | 原文未单独规定 | 仅 canonical Super Admin 可 is_staff=True | 与“普通管理员不能访问 Admin”相容，是收紧的安全不变量，不改变角色能力 |
| WMSRole 与 Group | 原文要求复用 Django 认证体系、角色权限多对多 | Group 仅作为 WMSRole 的关联与权限存储；User.groups/User.user_permissions 不直接作为 WMS 最终判断 | 无冲突；仍复用原生 Group/Permission，但由 WMS 服务裁决有效权限 |
| 角色名称 | 名称可修改、ID 不变；不允许删除；历史名称不能复用 | 新增全名注册表，当前和历史名称共同唯一；停用不释放名称 | 与原文一致，属于实现保障 |
| 首仓初始化 | 原文 7.3 禁止无当前仓库进入仓库管理；本轮明确允许受限创建首仓 | 唯一 Super Admin 有 bootstrap 例外；其他管理/业务路径仍要求当前仓库 | 原文与本轮补充之间存在一般规则/例外关系；按本轮明确补充处理，不扩大例外 |
| 停用仓库访问 | 原文 6.6 写“暂时不能访问”，6.4 又要求停用后仍可看历史库存/单据 | 明确分 CurrentWarehouseContext 与 HistoricalWarehouseReadContext；后者只读且授权 | 原始文档内部存在表述冲突；本轮补充已明确只读历史访问，按该规则收敛，不再视为待决业务问题 |
| 多设备工作仓库 | 原文称每个用户独立保存最后仓库 | Profile 保存账号级选择，多设备共享 | 无冲突，是对保存范围的明确化 |
| Django Admin | 原文普通管理员不能访问；本轮确认 Super Admin 暂时可访问且关键操作走 WMS 页面审计 | 仅 canonical Super Admin 进入；库存/流水不可写，关键模型只读或写操作必须调用受控 Service | 无明确需求冲突；Admin 可访问不等于所有模型可直接写。若限制写入会中断现有 Admin 工作流，须盘点并提供替代，见待确认第 4 项 |
| 权限目录 | 原文允许预定义未来权限但未开发功能不能访问 | 固定可审查目录；未实现权限不连通实际业务入口 | 无冲突 |
| 乐观锁 | 原文规定 User/Role/Warehouse version 及并发检测 | M2.1 建立字段，M2.3 实现公共逻辑，M2.4/M2.7 复用，M2.10 回归 | 无冲突，是阶段分解 |
| Admin 业务模型写入口 | 原文要求审计和保护现有功能；本轮要求检查库存/流水/单据 Admin 写路径 | 库存/流水禁止 Admin 写；关键单据只读或移除直写，除非接入授权、范围、状态、版本、审计 Service | 可能影响目前通过 Admin 操作数据的现有工作方式；需先确认实际依赖，不可静默移除 |

迁移相关补充：M2.1 将旧用户暂置为 PENDING/待确认且不授予 WMS 权限；这不是把旧用户永久定义为新业务类型。PENDING 登录后只允许账号待确认页和退出，其余请求由后端拦截。现有同名 Group 的冲突会阻断预置步骤而不改动历史数据；管理员人工检查、改名或明确映射后再重跑。M2.1 的初始化状态明确为 False，Super Admin 的人工确认、关联 User 标志校验和 initialized=True 写入属于 M2.2 的受控命令行 init_superadmin。

技术限制补充：SQLite 条件更新可以检测旧版本并避免静默覆盖，但文件级写锁仍可能造成暂时锁冲突；服务应回滚并提示重试，不能承诺无锁并发。M2.6–M2.9 的仓库范围尚未完整接入期间，只允许开发/测试环境，不得部署生产；生产发布还须通过 M2.10/M2.11 审计、并发与回归门槛。

## 9. 本次审查与文件状态

- 本计划依据当前 main 的 171c6d9 和需求文档编写；没有运行测试、数据库迁移、数据库查询或依赖安装。
- 规划阶段不修改 Python、HTML、CSS、JavaScript、Settings、数据库或其他项目文件。
- **实施必须从 M2.1 开始；M2.1 完成后暂停等待用户审查 Diff 和测试结果。**
