> M2 历史资料 · 保留原阶段的 WMS 术语和实施范围。分析平台继续沿用权限、仓库隔离与审计机制。当前进度见[项目状态](../PROJECT_STATUS.md)，后续方向见[路线图](../ROADMAP.md)。

# M2.12 OperationLog 仓库范围隔离实施报告

## SQLite 外部触发器迁移要求

0012 在重建 `hello_operationlog` 之前检查绑定该表的所有触发器。无法识别或定义不匹配的触发器会令迁移失败关闭，原表及该触发器保留；迁移不会静默删除或替换它。升级前应审阅迁移错误列出的触发器并确认来源，备份数据库后由数据库负责人决定如何处理，再重试。其他表上的触发器不受该表重建影响。

## 基线与工作区保护

- 实施前分支：`main`
- 实施前 HEAD：`a7e978baa70325cc0999755ba6496d73c45b8666`
- 实施前已有改动：`hello/tests/test_management_features.py` 已修改；`hello/migrations/0011_restore_operationlog_guards.py` 和 `logs/django.log.2026-12-05` 未跟踪。
- 上述已有测试改动已保留并在其上扩展。未编辑、删除、移动或暂存 0011 迁移与日志文件。
- 未执行 commit、push、reset、clean、checkout、stash。

## 实施内容

1. 在 `hello.models` 增加 `OperationLogScope`、`OperationLogWarehouse`，并给 `OperationLog` 增加非空唯一 Scope 外键。范围类别有数据库检查约束；Model 层阻止无效封存和直接日志写入。
2. 新增 `hello/migrations/0012_operationlog_warehouse_scope.py`，依赖本地已有的 `0011_restore_operationlog_guards`。迁移对历史日志进行保守分类，无法证明归属的日志标为 `UNRESOLVED`。SQLite 迁移完成后安装父日志、Scope、仓库关联保护触发器；同名定义不匹配时失败关闭。由于反向迁移会删除范围安全元数据，0012 不可逆。
3. `hello.services.operation_log.create_operation_log` 作为统一日志创建路径，在原子事务内创建 Scope、关联、封存和日志。SQLite 服务写入门禁拒绝直接 ORM 或原生 SQL 插入父日志。
4. `create_management_audit` 转用统一日志服务。用户仓库授权变更保存前后稳定 ID，Scope 关联为两集合并集；创建和编辑账号的仓库授权日志与账号事件分开。角色基本信息和权限变化分别使用 `ROLE_UPDATE` 与 `ROLE_PERMISSIONS`；个人资料使用 `USER_PROFILE_UPDATE`。
5. 新增独立 `SYSTEM_LOG_VISIBILITY_ALLOWLIST`。普通 System Admin 的日志 QuerySet 在日期/关键词筛选、筛选选项和分页前进行范围过滤；多仓事件要求当前授权覆盖全部关联仓库。停用仓库仍可用于历史授权查询。canonical Super Admin 可查询全部范围。
6. 入库收货日志按订单仓库 ID 记录为 WAREHOUSE 范围。
7. 新增测试覆盖原生 SQL 触发器、封存与关联、统一服务写入、事务回滚、多仓授权并集、授权变化、停用仓库历史、白名单、Super Admin 和列表端分页范围；扩展已有审计日志测试。
8. 新增 `M2_OPERATION_LOG_SCOPE_DESIGN.md` 记录模型、权限、迁移和测试设计。

## SYSTEM 白名单

普通 System Admin 可见的 SYSTEM 事件限定为：

- USER：`USER_CREATE`、`USER_ACCOUNT_UPDATE`、`USER_STATUS`、`USER_LOCK`、`USER_UNLOCK`、`USER_PASSWORD_RESET`、`USER_ROLES`。
- ROLE：`ROLE_CREATE`、`ROLE_UPDATE`、`ROLE_STATUS`、`ROLE_PERMISSIONS`。

个人资料、遗留混合 `USER_UPDATE`、Super Admin 密码变更、UNRESOLVED 和其他 SYSTEM 事件均不对普通 System Admin 开放。

## 验证结果

所有命令均通过进程内设置把 `DATABASES['default']['NAME']` 和测试数据库 NAME 设为 `:memory:`；测试数据库标识为 SQLite `file:memorydb_default?mode=memory&cache=shared`。没有打开或修改项目开发库 `db.sqlite3`，没有运行开发/生产迁移。

- `manage.py check`：通过，无系统检查问题。
- `manage.py makemigrations --check --dry-run`：通过，`No changes detected`。
- M2.12 专项及管理功能测试：34 项通过。
- 全量测试：128 项通过，运行时间约 116 秒。
- 全新内存数据库从迁移 0001 到 0012：通过；迁移创建了全部预期 SQLite 保护触发器。

测试中的两条 `hello.views` ERROR 日志来自现有测试主动注入的异常（库存流水写入失败、日志服务失败），对应回滚测试通过，不是测试失败。

## 未执行事项与部署风险

- 没有读取或迁移开发/生产数据库，因此报告不提供真实历史日志数量、WarehouseCodeReservation 覆盖率或实际 UNRESOLVED 数量。
- 全新空库迁移路径已由测试覆盖；历史数据分类逻辑由单元测试验证，但没有在真实历史数据副本上完成迁移演练。部署前应在数据库副本上核对分类数量、仓库代码映射和 UNRESOLVED 清单，并备份数据库。
- 0012 依赖工作区已有的 `0011_restore_operationlog_guards.py`。该文件仍是未跟踪文件，部署时必须确保 0011 作为正式迁移随 0012 一同交付；本次没有替用户暂存或提交它。
- SQLite 的服务插入触发器依赖 Django `connection_created` 注册的 SQLite 函数。Django 应用连接已由测试覆盖；其他程序直接打开 SQLite 文件时，函数不可用会导致写入失败关闭。外部 ETL/人工 SQL 写日志必须改为调用服务或设计专用受控导入流程。
- 0012 不可逆。若将来需要回退应用版本，应保留该迁移后的数据库结构和代码兼容层，不得通过反向迁移删除范围元数据。

## 实施后工作区

除实施文件外，原先的 0011 迁移和 `logs/django.log.2026-12-05` 仍保持未跟踪。没有执行 Git 写操作。
