from django.db import migrations, models


def ensure_template_foreign_key_index(apps, schema_editor):
    CVSms = apps.get_model("messaging", "CVSms")
    expected_columns = {"mobile_number", "bulk_sms_date"}
    with schema_editor.connection.cursor() as cursor:
        constraints = schema_editor.connection.introspection.get_constraints(
            cursor,
            CVSms._meta.db_table,
        )

    for details in constraints.values():
        columns = details.get("columns") or []
        is_replaced_unique = (
            details.get("unique")
            and expected_columns.issubset(columns)
            and "bulk_sms_slot" not in columns
        )
        if (
            not is_replaced_unique
            and columns
            and columns[0] == "template_id"
            and (details.get("index") or details.get("unique"))
        ):
            return

    schema_editor.add_index(
        CVSms,
        models.Index(fields=["template"], name="cv_sms_template_fk_idx"),
    )


def remove_existing_bulk_sms_daily_uniques(apps, schema_editor):
    CVSms = apps.get_model("messaging", "CVSms")
    expected_columns = {"mobile_number", "bulk_sms_date"}
    with schema_editor.connection.cursor() as cursor:
        constraints = schema_editor.connection.introspection.get_constraints(
            cursor,
            CVSms._meta.db_table,
        )

    for name, details in constraints.items():
        columns = details.get("columns") or []
        if (
            details.get("unique")
            and expected_columns.issubset(columns)
            and "bulk_sms_slot" not in columns
        ):
            field_names = [
                field.name
                for field in CVSms._meta.local_fields
                for column in columns
                if field.column == column
            ]
            if len(field_names) != len(columns):
                continue
            constraint = models.UniqueConstraint(fields=field_names, name=name)
            schema_editor.remove_constraint(CVSms, constraint)


def assign_existing_bulk_slots(apps, schema_editor):
    CVSms = apps.get_model("messaging", "CVSms")
    CVSms.objects.using(schema_editor.connection.alias).filter(
        bulk_sms_date__isnull=False,
        bulk_sms_slot__isnull=True,
    ).update(bulk_sms_slot=1)


def clear_existing_bulk_slots(apps, schema_editor):
    CVSms = apps.get_model("messaging", "CVSms")
    CVSms.objects.using(schema_editor.connection.alias).filter(
        bulk_sms_date__isnull=False
    ).update(bulk_sms_slot=None)


class Migration(migrations.Migration):

    dependencies = [
        ("messaging", "0017_cvsms_bulk_sms_date_cvsms_uniq_cvsms_bulk_number_day"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunPython(
                    ensure_template_foreign_key_index,
                    migrations.RunPython.noop,
                ),
                migrations.RunPython(
                    remove_existing_bulk_sms_daily_uniques,
                    migrations.RunPython.noop,
                ),
            ],
            state_operations=[
                migrations.RemoveConstraint(
                    model_name="cvsms",
                    name="uniq_cvsms_bulk_number_day",
                ),
            ],
        ),
        migrations.AddField(
            model_name="cvsms",
            name="bulk_sms_slot",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.RunPython(
            assign_existing_bulk_slots,
            clear_existing_bulk_slots,
        ),
        migrations.AddConstraint(
            model_name="cvsms",
            constraint=models.UniqueConstraint(
                fields=("mobile_number", "bulk_sms_date", "bulk_sms_slot"),
                name="uniq_cvsms_bulk_number_day_slot",
            ),
        ),
        migrations.AddConstraint(
            model_name="cvsms",
            constraint=models.CheckConstraint(
                check=models.Q(bulk_sms_slot__gt=0)
                | models.Q(bulk_sms_slot__isnull=True),
                name="cv_sms_bulk_slot_valid",
            ),
        ),
    ]
