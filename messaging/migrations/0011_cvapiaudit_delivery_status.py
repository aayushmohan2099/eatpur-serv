from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("messaging", "0010_cvapiaudit_cvotptemplate_cvsms_cvotpblacklisted_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="cvapiaudit",
            name="delivery_status",
            field=models.CharField(
                blank=True,
                db_index=True,
                max_length=20,
                null=True,
                verbose_name="Delivery Status",
            ),
        ),
    ]
