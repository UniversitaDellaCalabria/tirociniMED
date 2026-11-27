from django.db import migrations, models


def copy_label_to_code(apps, schema_editor):
    """The old label held the code (e.g. MED/45): copy it to the new field.

    The label is kept: staff can then replace it with the full name.
    """
    Sector = apps.get_model("apprenticeship", "ScientificDisciplinarSector")
    for sector in Sector.objects.all():
        sector.code = sector.label[:20]
        sector.save(update_fields=["code"])


class Migration(migrations.Migration):

    dependencies = [
        ("apprenticeship", "0009_activitydepartment_created_by_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="scientificdisciplinarsector",
            name="code",
            field=models.CharField(default="", max_length=20, verbose_name="code"),
            preserve_default=False,
        ),
        migrations.RunPython(copy_label_to_code, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="scientificdisciplinarsector",
            name="code",
            field=models.CharField(help_text="E.g. MED/45.", max_length=20, unique=True, verbose_name="code"),
        ),
        migrations.AlterField(
            model_name="scientificdisciplinarsector",
            name="label",
            field=models.CharField(blank=True, max_length=255, verbose_name="name"),
        ),
        migrations.AlterModelOptions(
            name="scientificdisciplinarsector",
            options={
                "ordering": ["code"],
                "verbose_name": "scientific disciplinary sector",
                "verbose_name_plural": "scientific disciplinary sectors",
            },
        ),
        migrations.AlterModelOptions(
            name="apprenticeshipactivity",
            options={
                "ordering": ["apprenticeship", "sector__code"],
                "verbose_name": "apprenticeship activity",
                "verbose_name_plural": "apprenticeship activities",
            },
        ),
    ]
