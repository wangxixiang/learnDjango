from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('hello', '0019_remove_inbounditem_unique_inbound_order_product_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='inbounditem',
            name='fnsku',
            field=models.CharField(blank=True, default='', max_length=100),
        ),
    ]
