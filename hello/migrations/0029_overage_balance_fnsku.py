from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('hello', '0028_overage_stock'),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name='overagebalance',
            name='overage_balance_slot_product_uniq',
        ),
        migrations.AddField(
            model_name='overagebalance',
            name='fnsku',
            field=models.CharField(blank=True, default='', max_length=100),
        ),
        migrations.AddConstraint(
            model_name='overagebalance',
            constraint=models.UniqueConstraint(fields=('location', 'customer_product', 'fnsku'), name='overage_balance_slot_product_fnsku_uniq'),
        ),
    ]
