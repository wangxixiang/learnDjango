from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies=[("hello","0007_wmspermissionanchor_operationlog_after_state_and_more")]
    operations=[
        migrations.AlterField(model_name="warehouse",name="code",field=models.CharField(max_length=30,unique=True)),
        migrations.AlterField(model_name="warehouse",name="warehouse_type",field=models.CharField(max_length=20,choices=[("OWNED","自营仓"),("THIRD_PARTY","第三方仓"),("FBA","FBA 中转仓"),("RETURNS","退货仓")])),
        migrations.AlterField(model_name="warehouse",name="country",field=models.CharField(max_length=100)),
        migrations.AlterField(model_name="warehouse",name="postal_code",field=models.CharField(max_length=30)),
        migrations.AlterField(model_name="warehouse",name="city",field=models.CharField(max_length=100)),
        migrations.AlterField(model_name="warehouse",name="street_address",field=models.CharField(max_length=255)),
    ]
