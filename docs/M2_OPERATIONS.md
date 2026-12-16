# 分析平台运维 · M2 管理功能与旧库升级

## 实施边界

以下步骤面向仍需跨越 0007/0008 的旧库。先查看已应用迁移，不要将新库降级到 0007。升级经过 0012 前须完成[历史库演练](ROADMAP.md#生产迁移前置条件)。日常领星导入见[项目状态](PROJECT_STATUS.md)。`0007` 先以可空形式增加仓库资料字段，保护无法从旧数据库推断的业务数据；在人工补录并通过预检后，`0008` 才收紧必填字段并建立仓库编号唯一约束。托盘数不展示，因为现有模型没有托盘维度。

旧账号由迁移标记为 PENDING。迁移绝不通过 Django `is_staff` 或 `is_superuser` 推断 WMS 身份。只有部署人员人工核对后，才能通过用户管理页面确认普通员工或系统管理员并分配 WMS 角色/仓库。PENDING 账号即使可以完成 Django 认证，也只能访问待确认提示和退出。

## 上线前人工步骤

1. 备份数据库，并由部署负责人确认可恢复后再执行任何 schema migration。
2. 部署 `0007` 的可空字段阶段（例如 `python manage.py migrate hello 0007_wmspermissionanchor_operationlog_after_state_and_more`），此时先不要应用 `0008`。
3. 在部署服务器上按 `python manage.py init_superadmin --username ... --confirm-username ...` 初始化唯一 Super Admin；命令交互读取初始密码。不要把密码放在命令参数、工单或日志。
4. Super Admin 登录后，在维护窗口逐个选择既有仓库并按真实资料补齐编号、类型、国家、邮政编码、城市和街道地址；不要用推测值填充。若没有任何仓库，使用首仓初始化入口创建完整资料。
5. 运行只读命令 `python manage.py check_m2_warehouse_data`。报告的每条缺失或冲突都应先人工解决；该命令不修改数据。全部通过后再应用 `python manage.py migrate hello`，由 `0008` 将必填字段收紧为 NOT NULL 并建立编号唯一约束。
6. 通过平台管理页面核实旧用户身份、确认普通员工或系统管理员，配置角色与仓库授权；为账号设置当前工作仓库后验证入库和库存范围。
7. 验证 PENDING 账号确认、角色撤权、停用/锁定后 Session 失效、停用仓库历史只读、审计触发器拒绝修改/删除。
8. 执行全量 Django 测试、`manage.py check` 与 `makemigrations --check --dry-run`。M2.6–M2.9 中间状态不可部署生产；完整 M2 通过 M2.11 验收后仍须完成备份恢复演练及应用环境安全配置检查。

## SQLite 审计保护

迁移会创建 `hello_operationlog_no_update` 和 `hello_operationlog_no_delete` 触发器。OperationLog 仅允许追加；业务审计没有自动清理或保留期缩短逻辑。数据库文件备份及恢复必须保留已迁移的保护触发器。

## 运维责任待定

业务规则要求长期保留审计日志、备份和日志保护，但没有确定备份频率、存放地点、保留期限或恢复演练责任人。部署负责人需要在生产上线审批记录中填写这些值；代码不臆定组织策略。
