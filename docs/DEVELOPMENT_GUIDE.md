# 海外仓数据分析可视化项目多人开发协作指南

本文面向项目负责人和新加入的开发者，约定本仓库的分支、评审、测试和高风险变更协作方式。

**规则性质说明：**“项目现状”依据当前代码和文档；“协作约定”是本指南规定的团队工作方式，不代表仓库已经配置了 GitHub branch protection、PR 模板、CI 或自动合并检查。项目负责人负责确认业务规则并审查高风险变更。

## 1. 项目现状与协作边界

本项目分析从领星人工导出的商品、入库和库存数据。开发重点是导入质量、指标口径、仓库可视化和可解释的入库、上架库位及移库建议。保留现有 WMS 权限标识与历史迁移。

项目技术环境为 Python 3.12.10、Django 6.1.2 和 SQLite。运行依赖由根目录 `requirements.txt` 固定。SQLite 文件默认在项目根目录 `db.sqlite3`，该文件被 `.gitignore` 忽略。每位开发者必须在自己的工作区维护自己的本地数据库；数据库不是团队共享数据交换方式。

开始工作前先读 [README.md](../README.md)、[PROJECT_STATUS.md](PROJECT_STATUS.md) 和 [ROADMAP.md](ROADMAP.md)。按[架构说明](WMS_ARCHITECTURE.md)核对指标。变更需说明来源字段、时间范围、单位和重复导入行为。使用脱敏样例测试跨仓隔离、缺失映射和异常值，不提交领星原始文件。

## 2. Windows 开发环境

以下命令使用 PowerShell，在项目根目录执行。GitHub 仓库地址来自当前 `origin` remote：

```powershell
git clone https://github.com/wangxixiang/learnDjango.git
Set-Location .\learnDjango
python --version
```

安装 64 位 Python 3.12.10 后，`python --version` 应显示 `Python 3.12.10`。创建并启用隔离环境，安装项目依赖：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -c "import django; print(django.get_version())"
```

Django 版本应为 `6.1.2`。如果本地 PowerShell 策略不允许激活脚本，可直接调用虚拟环境解释器，例如：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe manage.py check
```

### 本地数据库与首次启动

每位开发者各自使用项目根目录的 `db.sqlite3`。不要复制同事的开发数据库，不要把数据库、密码、密钥或真实客户数据提交到 Git。真实客户数据不得用于未经批准的本地测试。

新克隆没有被 Git 跟踪的 SQLite 文件。确认 settings 指向本机项目路径、数据库文件确为个人本地开发库且没有需要保留的数据后，初始化本地 schema：

```powershell
python manage.py migrate
```

该命令会修改当前 settings 指向的数据库。任何共享 migration 的设计、合并、发布顺序都必须先在团队内沟通；涉及已有业务数据或生产数据库时，依照“数据库迁移协作规范”，不得把首次本地初始化命令套用于生产库。

安装完成后执行检查和全量测试：

```powershell
python manage.py check
python manage.py test hello
```

Django 测试运行器会创建隔离的测试数据库。启动本地服务：

```powershell
python manage.py runserver
```

访问 `http://127.0.0.1:8000/`，停止服务按 `Ctrl+C`。使用结束后退出虚拟环境：

```powershell
deactivate
```

若要进入平台管理功能，本地数据库还需要依照 [M2 操作说明](M2_OPERATIONS.md) 初始化唯一 Super Admin；普通 `createsuperuser` 已被项目禁用。不要在不了解现有本地库状态时执行初始化命令。

## 3. Git 分支管理

### 分支用途

| 分支 | 用途 |
|---|---|
| `main` | 稳定主分支。所有开发者原则上不直接在 `main` 上开发或提交。 |
| `feature/*` | 新功能开发，例如 `feature/inbound-partial-receive`。 |
| `fix/*` | 缺陷修复，例如 `fix/inventory-pagination`。 |
| `refactor/*` | 经过确认的结构重构，例如 `refactor/audit-service-boundary`。 |
| `docs/*` | 文档修改，例如 `docs/development-guide`。 |

### 新任务流程

先同步 `main`，再从它创建个人分支：

```powershell
git switch main
git pull --ff-only origin main
git switch -c feature/short-task-name
```

分支名中的 `feature/short-task-name` 应替换为简洁、唯一的任务名称。完成修改后，先检查工作区和差异，再提交并推送：

```powershell
git status --short
git diff --check
git diff
git add <明确列出的文件>
git commit -m "feat(inbound): add receive validation"
git push -u origin feature/short-task-name
```

只暂存本任务需要的文件；不要使用 `git add .` 代替检查。推送后在 GitHub 创建 Pull Request，目标分支为 `main`。PR 完成审查和测试后再合并。

不要在 `main` 直接开发。若当前分支已有本地修改，切换分支或同步前先检查并保留这些修改；不要覆盖他人或自己的未提交工作。

## 4. Commit 信息

提交标题采用：

```text
<type>(<scope>): <description>
```

建议 `type`：

- `feat`：新功能
- `fix`：问题修复
- `refactor`：重构
- `test`：测试
- `docs`：文档
- `chore`：工程维护

`scope` 使用简短业务或技术范围，例如 `inbound`、`inventory`、`auth`、`audit`、`warehouse`、`deps`。示例：

```text
feat(inbound): validate receive quantity
fix(inventory): preserve filters across pages
test(audit): cover multi-warehouse visibility
docs(collaboration): add pull request workflow
chore(deps): pin runtime requirements
```

描述应清楚表达这次提交的变化。不要把互不相关的功能、迁移和文档变更混成一个难以审查的提交。

## 5. Pull Request 规范

每个 PR 的说明必须包含：

1. **修改目的**：要解决什么问题。
2. **业务需求**：关联的需求或负责人确认结论；没有已批准需求时明确标注。
3. **修改内容**：主要实现和刻意未涉及的范围。
4. **影响面**：是否改动 Models、Views、Services、Middleware、Templates、URL 或配置。
5. **数据库迁移**：是否新增 migration、涉及哪些模型、依赖关系和本地验证方式。
6. **权限与审计**：是否改动授权、对象仓库范围、审计事件或日志可见性。
7. **测试**：运行了哪些命令和专项测试。
8. **结果**：通过/失败数量、失败原因；未运行的测试明确说明。
9. **协作事项**：是否需要负责人确认、数据准备或其他开发者配合。

以下重大修改未经审查不得直接合并：权限和账户边界、库存一致性或库存写入、OperationLog/审计保护、数据库 schema/migration，以及与这些机制交互的跨模块改动。涉及这些范围时，应由项目负责人重点审查；若 PR 的业务规则未确认，先暂停合并并取得明确结论。

## 6. 代码开发约定

### 按当前项目分层

- **Models**：定义数据结构、关系、约束和有限的模型级不变量。不要把完整用例流程堆进模型回调。
- **Views**：处理 HTTP 请求、调用授权与业务服务、选择响应/页面。复杂业务流程应放在 Services，而不是全部写在 View 中。
- **Services**：承载权限计算、仓库范围、业务写操作、并发控制和审计等可复用逻辑。新服务应有明确输入、边界及异常语义。
- **Middleware**：处理全局请求上下文与账户/工作仓库前置条件。Middleware 的通用上下文检查不代替 View/Service 对具体对象和动作的授权。
- **Templates**：负责展示和交互。隐藏按钮、下拉项或前端校验不能作为业务权限或数据正确性的安全边界。

### 变更要求

1. 重要业务操作必须有自动化测试，包括允许路径、拒绝路径及关键失败回滚路径。
2. 业务规则必须由后端校验，不能只依赖前端或模板。
3. 避免硬编码数据库主键；使用稳定业务键或由关系查询解析对象，并验证对象属于当前业务范围。
4. 可能同时修改多个相关记录的业务操作应评估 `transaction.atomic()`，确保业务数据、库存流水和审计记录一致提交或一起回滚。
5. 库存写入必须考虑并发、版本冲突、数量约束及流水一致性；不要只改 `Inventory` 而遗漏对应流水和审计。
6. 重要管理和业务写操作应使用项目已有审计服务，不能自行绕开事件注册、脱敏和 scope 分类。
7. 新增权限必须加入固定权限目录，并在后端验证动作权限和目标对象的仓库授权；只加菜单控制不够。
8. 新需求、范围外的重构和权限扩张需先得到负责人确认，不因实现方便而改变既有业务规则。

## 7. 数据库迁移协作规范

Django migration 文件是项目代码，必须与对应模型改动一起提交和审查。它们会影响所有开发者及部署数据库，协作时遵守以下规则：

1. **迁移前沟通。** 新增或修改 Model、字段、约束及 migration 前，在团队内说明影响。两名开发者若并行修改同一个 Model，先协调字段、约束和迁移负责人，再分别实现。
2. **共享迁移不可改写。** 不允许两名开发者随意修改同一个已提交 migration；不删除、不重写已经共享或部署过的历史 migration。修正通过新的向前 migration 完成。
3. **合并前看依赖。** 检查 migration graph、依赖目标和并行分支是否出现分叉。冲突时讨论生成新的合并迁移或重排尚未共享的本地工作，不要自行删除 migration 解决问题。
4. **检查模型状态。** 有模型改动的分支至少运行：

   ```powershell
   python manage.py makemigrations --check --dry-run
   ```

   该命令用于发现模型与 migration 状态不一致；它不会代替迁移测试，也不会证明生产数据安全。

5. **按范围测迁移。** 新增数据迁移、约束或 SQLite trigger 时，增加对应迁移测试。可在项目测试数据库中用 Django MigrationExecutor 验证依赖、数据转换和失败回滚；不要用个人含数据的开发库代替隔离测试库。
6. **迁移执行要审批。** 不在没有备份、演练和负责人批准的情况下操作真实业务数据库。生产迁移前必须在真实历史数据库的隔离副本演练，并验证备份恢复。

### OperationLog 特殊迁移

当前审计迁移链中：

- `0011_restore_operationlog_guards` 依赖 `0010_add_operation_log_browsing`，恢复并验证 SQLite OperationLog append-only 触发器。
- `0012_operationlog_warehouse_scope` 明确依赖 `0011_restore_operationlog_guards`，随后创建并回填审计 scope 和仓库关联，再安装范围保护触发器。

这两个 migration 有前后依赖，不能只携带或遗漏其中一个。`0012` 的历史日志分类属于安全数据，反向迁移不可用作回滚方案。**生产迁移前必须完成真实历史数据库副本演练**：核对迁移前后日志总数与 `WAREHOUSE`/`SYSTEM`/`UNRESOLVED` 分类、`WarehouseCodeReservation` 覆盖、SQLite 触发器、迁移失败事务回滚和备份恢复。内存数据库测试不替代该演练；详情见 [项目状态](PROJECT_STATUS.md#数据库与迁移) 和 [路线图](ROADMAP.md#生产迁移前置条件)。

## 8. 权限与审计约定

以下是当前项目已有安全边界和在此基础上的开发要求。改动相关机制必须新增覆盖正向、拒绝和边界情况的自动化测试，并由负责人重点审查。

- Super Admin 必须是唯一 canonical WMS 身份；普通 System Admin 与 Super Admin 的 Django Admin/WMS 权限边界不能随意改变。不得仅凭 `is_staff`、`is_superuser` 或 Django `has_perm()` 推断 WMS 身份或普通 WMS 授权。
- 普通用户的功能权限来自有效 WMS 角色与固定权限目录，并须同时通过对象级授权。用户仓库授权集合是数据范围来源。
- `last_warehouse`/当前工作仓库只是用户选定的工作上下文，不能替代仓库授权。每次请求都要基于当前数据库授权和仓库状态验证；具体对象的读写仍需 View/Service 检查，不能仅依赖 Middleware。
- 对停用仓库，遵守现有历史访问边界：经授权的历史只读查询与写操作分开处理；不得因用户曾选择该仓库就允许写入。
- 多仓库审计事件必须将事件实际涉及的全部仓库纳入 scope，并按现有规则检查调用者对全部关联仓库的授权范围；不能只检查当前工作仓库或关联集合中的任意一个仓库。
- 普通业务代码不得创建 `UNRESOLVED` scope。它保留给迁移中确实无法可靠归类的历史记录；新事件必须先登记事件 tuple、scope 规则和仓库证据。
- `OperationLog` 只能通过 `hello.services.operation_log.create_operation_log` 写入；sealed scope 和其仓库关联不可修改，日志只追加。不要通过 ORM bulk update、SQL、Admin 或新的旁路绕开保护。
- 管理写操作通过 `create_management_audit` 和统一日志服务创建审计记录，并在事务边界上保证业务变更与审计记录一致；审计写失败时不得留下缺少审计的部分管理变更。

## 9. 提交前测试

每次提交前至少执行：

```powershell
python manage.py check
python manage.py test hello
```

如果修改 Model、约束或 migration 状态，再执行：

```powershell
python manage.py makemigrations --check --dry-run
```

按改动范围增加专项测试，例如入库使用 `hello.tests.test_inbound_receive`，权限/审计使用 `hello.tests.test_management_features` 或 `hello.tests.test_operation_log_scope`。只运行专项测试不能替代本指南要求的全量 `python manage.py test hello`；若受时间或环境限制未执行，PR 必须注明。

不要通过删除测试、降低断言、跳过授权或弱化业务校验来让 CI/测试通过。失败时先分析真实原因，并在 PR 报告失败结果。

## 10. Codex 协作流程

建议将 Codex 用作协作助手，开发者对需求、代码和提交负责：

1. 先让 Codex 阅读相关代码、需求文档和现有测试。
2. 先要求只读分析，给出发现、影响范围、风险和建议，不立即修改。
3. 明确要改的文件/行为、禁止触及范围和验收条件。
4. 确认范围后小步实施，不请求其顺手重构整个项目。
5. 检查完整 diff、工作区状态及是否混入数据库、日志、密钥或他人修改。
6. 运行相关检查和测试，记录真实结果；未执行的检查不得写成通过。
7. 由开发者审查实现和测试，再按团队流程提交、推送并开 PR。

涉及权限、库存、审计和数据库迁移时，要求 Codex 先做只读分析；在负责人确认方案和验收规则前，不进入相关写操作。不要授权 Codex 自动提交、push 或绕过 PR 审查。

## 11. 冲突处理与责任

- 修改同一文件、Model 或 migration 前先在团队沟通渠道说明范围和负责者。
- 先检查 `git status` 和 `git diff`；不覆盖、丢弃或格式化他人的未提交修改。
- 不使用 `git reset --hard`、`git clean` 等破坏性命令来解决冲突，也不删除未跟踪文件“清理现场”。
- 出现冲突时先保留双方修改，逐块理解语义，和原作者/负责人确认后再整合；涉及业务、安全或 migration 含义不清时暂停合并。
- 项目负责人负责确认业务规则、确定优先级、协调共享 Model/migration 修改并完成最终 PR 审核。

## 12. 新成员上手顺序

先阅读：

1. `README.md`
2. `docs/PROJECT_STATUS.md`
3. `docs/ROADMAP.md`
4. `docs/DEVELOPMENT_GUIDE.md`

然后按顺序建立自己的本地环境并初始化个人 SQLite；运行 `python manage.py check` 和 `python manage.py test hello`；阅读 `hello/models.py`；再读 `hello/services/` 和 Views；重点理解 WMS 权限、仓库授权、OperationLog 与 migration 链；最后向负责人领取一个范围明确的独立任务，并从 `main` 创建自己的分支。

### 重量和尺寸的显示

所有重量和长宽高的页面显示去掉小数末尾的零（14.450 → 14.45，40.000 → 40）。不四舍五入、不换算单位、不改存储值。Django 模板可用 `trim_decimal` 处理数值，或用 `trim_measurement` 处理带单位或多个尺寸的文本。
