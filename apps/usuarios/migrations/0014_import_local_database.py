from django.conf import settings
from django.core.management import call_command
from django.db import migrations


def importar_banco_local(apps, schema_editor):
    fixture = settings.BASE_DIR / "fixtures" / "local_database.json"
    call_command("loaddata", str(fixture), verbosity=0)


def nao_reverter(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("usuarios", "0013_clear_zeca_axes_attempts"),
    ]

    operations = [
        migrations.RunPython(importar_banco_local, nao_reverter),
    ]
