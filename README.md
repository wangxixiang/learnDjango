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