from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("hello", "0031_outbound_loading_remark")]
    operations = [
        migrations.AddField(
            model_name="outboundloadingline", name="is_full_load",
            field=models.BooleanField(editable=False, null=True),
        ),
    ]
