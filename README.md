this is a new project for me to learn django

# 启动应用
.\.venv\Scripts\python.exe manage.py runserver

# backup db
Copy-Item .\db.sqlite3 ..\learnDjangoDBback\db_backup_20261012.sqlite3
python manage.py dumpdata --indent 2 --output ..\learnDjangoDBback\db_backup_20261012.json

# Django 的系统检查
python manage.py check

# 比较你现在的 models.py 和 Django 已记录的模型结构，生成一份数据库结构变更方案。
python manage.py makemigrations

# 执行迁移文件，真正调整数据库结构
python manage.py migrate

# 查看 hello 应用的迁移状态
.\.venv\Scripts\python.exe manage.py showmigrations hello

# 查看将要执行的迁移计划
.\.venv\Scripts\python.exe manage.py migrate --plan

# 应用 hello 的最新迁移（包括刚生成的 0016）
.\.venv\Scripts\python.exe manage.py migrate hello

# 应用所有应用的迁移
.\.venv\Scripts\python.exe manage.py migrate

# 查看某个迁移会执行的 SQL，不会执行迁移
.\.venv\Scripts\python.exe manage.py sqlmigrate hello 0016

# 运行测试用例
python manage.py test hello
python manage.py test hello.tests.test_inbound_receive
python manage.py test hello.tests.test_inbound_item

# 运行批量生成数据
python manage.py seed_test_data
python manage.py seed_test_data --module inbound --count 120 --prefix TEST-PAGE
python manage.py seed_test_data --module inbound --count 120 --prefix TEST-PAGE --dry-run

# 测试覆盖率
python -m coverage run --branch manage.py test hello.tests.test_seed_test_data
python -m coverage report -m hello/test_data/common.py

---

# 海外仓 WMS

这是一个使用 Django 开发的海外仓仓储管理系统（WMS）学习与迭代项目。当前实现集中在系统管理、用户/角色/仓库授权、入库收货、库存查询和操作审计；出库和 PDA 作业尚未形成可用流程。

## 当前状态

- 当前分支：`main`
- 最近里程碑：M2.12（已提交）
- 最近提交：`2705112ee4bfdfc276f8e6450a03c23a82748e1d`
- 下一阶段尚未确认为 M3 需求；先进行现状盘点和需求梳理。详见 [项目状态](docs/PROJECT_STATUS.md) 与 [路线图](docs/ROADMAP.md)。

## 技术栈

- Python 3.12.10（Windows 11 x64，使用隔离虚拟环境验证）。
- Django 6.1.2。
- SQLite，默认数据库文件为项目根目录 `db.sqlite3`。
- `django-components` 0.152.1、`adminlte-django` 0.3.3（Django AdminLTE 4 集成）。
- Django Templates、HTML/CSS/JavaScript；模板以 AdminLTE 页面为基础。

## 目录结构

```text
web_project/                 Django 配置、根 URL、ASGI/WSGI
hello/                       WMS 主应用
  models.py                  业务、账户、仓库、库存与审计模型
  views.py                   首页、入库、库存页面
  management_views.py        系统管理、审计和历史查询页面
  services/                  权限、仓库范围、审计、并发与账户安全
  middleware.py              登录、账户安全、当前仓库和数据库争用处理
  migrations/                0001–0012 数据库迁移
  templates/                 登录及 WMS 页面模板
  tests/                     Django 自动化测试
docs/                        架构、操作、需求和里程碑报告
manage.py                    Django 管理入口
db.sqlite3                   本地开发数据库（不要提交或覆盖用户数据）
logs/                        本地运行日志
```

## Windows 11：从零搭建开发环境

### 前置条件

安装 64 位 Python 3.12.10，并确认 `python` 命令可用：

```powershell
python --version
```

预期显示 `Python 3.12.10`。在项目根目录执行以下命令：

```powershell
cd D:\0Coding\learnDjango
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python --version
python -m pip install -r requirements.txt
```

如果 PowerShell 阻止激活脚本，可以不激活虚拟环境，改用 `.\.venv\Scripts\python.exe -m pip install -r requirements.txt` 安装，并将后续的 `python` 替换为 `.\.venv\Scripts\python.exe`。不要删除或覆盖已有虚拟环境；如 `.venv` 已存在，先使用它或自行选择新的环境目录。

确认 Django 版本并检查配置：

```powershell
python -c "import django; print(django.get_version())"
python manage.py check
```

第一条预期输出 `6.1.2`。运行自动化测试：

```powershell
python manage.py test hello
```

Django 测试运行器会创建隔离的测试数据库。测试结束后启动开发服务器：

```powershell
python manage.py runserver
```

浏览器访问 `http://127.0.0.1:8000/`。退出服务器按 `Ctrl+C`；完成开发后退出虚拟环境：

```powershell
deactivate
```

### SQLite 与首次初始化

默认数据库配置位于 `web_project/settings.py`，文件路径为项目根目录下的 `db.sqlite3`。该数据库文件被 Git 忽略，不会随干净克隆提供。Django 启动不会自动创建/迁移 schema；首次在本地开发时，确认当前 settings 指向本地开发库后执行：

```powershell
python manage.py migrate
```

这条命令会修改当前配置的数据库，只能用于确认过的本地开发库。不要对生产库或含有用户数据的数据库照抄执行。隔离验证和单元测试不需要对开发数据库执行迁移。

需要登录 WMS 管理页面时，新数据库通常还需要初始化唯一 Super Admin；项目禁用了普通 Django `createsuperuser`。阅读 `docs/M2_OPERATIONS.md` 后，使用明确选择且二次确认的用户名执行：

```powershell
python manage.py init_superadmin --username <明确选择的账号> --confirm-username <再次输入同一账号>
```

命令会交互读取初始密码并要求首次改密；不要将密码写入命令行、文档或 Git。系统初始化不是运行 `check` 或查看公开登录页的前置条件。WMS 首次使用还需按真实业务资料创建/核实仓库并完成用户授权。

### 配置与安全边界

当前 settings 没有读取 `.env` 或环境变量：SQLite 路径在代码中固定为项目根目录 `db.sqlite3`。开发配置存在硬编码开发型 `SECRET_KEY`、`DEBUG=True` 和空 `ALLOWED_HOSTS`，仅适合本地开发，不适合部署。不要把当前密钥复制到其他环境；生产化配置需单独设计安全的密钥注入、Debug 和 Host 设置。本项目目前不需要 `.env` 文件。若要运行可选的覆盖率或变异测试示例，可额外安装当前开发环境使用的 `coverage==7.18.0` 和 `mutmut==3.9.0`；它们不属于应用运行依赖，`python manage.py test hello` 不需要它们。

### 依赖说明

`requirements.txt` 固定当前 Python 3.12.10 环境实际使用的 Django、AdminLTE 集成及相关运行依赖，并固定已解析的传递依赖。代码导入的第三方顶层模块为 Django、`django_components` 和 `django_adminlte4`；后两者在 PyPI 的发行包名称分别是 `django-components` 和 `adminlte-django`。Django 自带模块、Python 标准库和测试框架无需另行安装。仓库使用 `coverage`/`mutmut` 的开发辅助配置和示例命令，但日常 Django 测试不依赖它们，因此不纳入运行时依赖。

## 开发建议

1. 先阅读 `docs/PROJECT_STATUS.md`、`docs/ROADMAP.md`、`docs/WMS_ARCHITECTURE.md` 和 `docs/M2_OPERATIONS.md`，区分已实现功能和计划候选项。
2. 新业务先检查固定权限目录、仓库范围服务及审计事件注册；写操作应由后端服务/事务执行，模板隐藏按钮不构成权限控制。
3. 不要直接在 `main` 上开发；从最新 `main` 创建独立功能分支，完成对应测试和代码审查后再合并。
4. 数据迁移、审计触发器和历史数据分类属于高风险变更；开发环境验证不能代替真实历史数据库副本演练。
5. 提交前检查 `git status`，避免纳入 `db.sqlite3`、`logs/`、密钥和个人环境文件。