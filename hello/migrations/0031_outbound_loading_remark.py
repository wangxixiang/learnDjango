from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("hello", "0030_outbound_loading")]
    operations = [
        migrations.AddField(
            model_name="outboundloading", name="remark",
            field=models.TextField(blank=True, max_length=1000),
        ),
    ]
