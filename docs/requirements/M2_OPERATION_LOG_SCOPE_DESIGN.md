> M2 历史资料 · 保留原阶段的 WMS 术语和实施范围。分析平台继续沿用权限、仓库隔离与审计机制。当前进度见[项目状态](../PROJECT_STATUS.md)，后续方向见[路线图](../ROADMAP.md)。

# M2.12 OperationLog 仓库范围隔离设计

## SQLite 迁移触发器预检

迁移 `0012_operationlog_warehouse_scope` 在重建 `hello_operationlog` 前会枚举该表上的全部 SQLite 触发器。仅接受迁移明确识别且定义匹配的项目触发器；任何未知名称或定义都会使迁移在重建前失败，不会静默删除或覆盖。升级前应检查失败报告中的触发器名称和 SQL，确认其来源并备份数据库；迁移不会自动保留外部自定义触发器。确认后应由数据库负责人处理该触发器，再重新执行升级。其他表上的外部触发器不随 `hello_operationlog` 表重建而改变。

## 范围和授权规则

日志范围分为 `WAREHOUSE`、`SYSTEM`、`UNRESOLVED`。Super Admin（必须通过 canonical Super Admin 检查）可查看全部范围。普通 System Admin 只能查看 SYSTEM 白名单中的精确事件，或其当前授权覆盖全部关联仓库的 WAREHOUSE 日志。UNRESOLVED 永不向普通管理员开放。查询授权读取请求时的用户仓库授权，不使用当前工作仓库作为日志可见凭证；停用仓库不影响授权用户读取历史日志。

## 数据模型

- `OperationLogScope` 保存范围类别和封存状态。
- `OperationLog.scope` 是非空一对一关系，数据库唯一约束保证每个 Scope 至多对应一条日志；日志不能缺少 Scope。
- `OperationLogWarehouse` 保存 Scope 与 Warehouse 的多对多关联，且 `(scope, warehouse)` 唯一。
- Warehouse 外键使用保护删除策略，保留历史关联。

范围服务在单个事务中依次创建未封存 Scope、创建仓库关联、封存 Scope、插入 OperationLog。WAREHOUSE 至少关联一个仓库；SYSTEM 和 UNRESOLVED 不允许关联仓库。任一环节失败都回滚。SQLite 触发器通过连接注册的服务写入标记拒绝绕过服务插入日志，并拒绝未封存 Scope 被日志引用、封存后修改/删除 Scope、封存后变更关联、无效范围封存及日志更新/删除。SQLite 不提供通用提交时触发器；应用创建路径以事务保证父日志和 Scope 一起提交。孤立 Scope 应通过健康检查发现。

## SYSTEM 可见性白名单

白名单定义在 `hello.services.operation_log.SYSTEM_LOG_VISIBILITY_ALLOWLIST`，与 `ALLOWED_EVENTS`（允许创建的管理事件）分离。当前精确允许普通 System Admin 查看：

- USER：`USER_CREATE`、`USER_ACCOUNT_UPDATE`、`USER_STATUS`、`USER_LOCK`、`USER_UNLOCK`、`USER_PASSWORD_RESET`、`USER_ROLES`，对象类型 `User`。
- ROLE：`ROLE_CREATE`、`ROLE_UPDATE`、`ROLE_STATUS`、`ROLE_PERMISSIONS`，对象类型 `WMSRole`。

个人资料 `USER_PROFILE_UPDATE`、遗留混合事件 `USER_UPDATE`、Super Admin 密码变更和未知事件不在白名单。未知 SYSTEM 事件仍可保留供 Super Admin 查询，但普通管理员不可见。任何新增事件必须同时审查快照敏感度和受众后才能加入白名单。

## 用户授权事件

账号状态、账号资料、角色分配和密码操作作为 SYSTEM 类候选；个人资料事件使用独立事件码。仓库授权使用 `USER_WAREHOUSES` WAREHOUSE 日志，关联仓库 ID 集合严格等于变更前后集合并集。用户创建同时记录账号事件；初始仓库授权非空时另记授权事件。编辑用户时账号/角色快照不再复制仓库代码，仓库变化单独记录稳定 ID。

## 历史分类迁移

迁移 `0012_operationlog_warehouse_scope` 将可证实的历史日志归类，其余标为 UNRESOLVED：

- 仓库管理日志：模块和对象类型匹配且 `object_id` 指向现存 Warehouse。
- 收货日志：前后快照均有相同 `warehouse_id`，且 Warehouse 存在。
- 旧用户授权/混合用户日志：前后仓库代码均能通过 `WarehouseCodeReservation` 唯一还原时关联其 ID 并取并集；缺映射或含义不确定时保留 UNRESOLVED。
- 已知账号/角色审计事件可以归为 SYSTEM；是否向普通管理员开放仍由运行时白名单决定。
- 其他事件为 UNRESOLVED。

迁移会在事务中验证并暂时移除已知 OperationLog append-only 触发器，以便回填新的一对一外键；完成所有 SQLite 表结构变更后重新安装并核验父日志、Scope、关联表的触发器。遇到占用同名但定义不同的触发器时失败关闭。迁移被标为不可逆，因为反向删除范围分类会损失安全元数据。

部署前应对生产副本先跑迁移预演，统计三类数量、关联数量、无法映射的代码及 UNRESOLVED ID 清单；本迁移不猜测无法还原的仓库归属。迁移后核对日志总数不变、每条日志恰有一个已封存 Scope、分类计数之和等于总数，且 WAREHOUSE 关联非空、其他分类无关联。

## 查询实现要求

`visible_operation_logs(user)` 先计算授权范围，再由视图应用日期、模块、类型、操作者和文本筛选。分页总数、筛选选项和模板数据均须从同一可见 QuerySet 派生。多仓日志通过关联仓库总数与用户已授权匹配数相等判断；授权变化即时影响下一请求。

## 测试重点

覆盖模型和原生 SQL 写入、Scope 封存、关系不可变、日志父记录 append-only、失败回滚、多仓授权并集、授权撤销、停用仓库历史、SYSTEM 白名单、UNRESOLVED 隔离、canonical Super Admin 全局查询及 SQLite 表重建后的触发器完整性。测试数据库必须使用内存 SQLite，不连接开发库。
