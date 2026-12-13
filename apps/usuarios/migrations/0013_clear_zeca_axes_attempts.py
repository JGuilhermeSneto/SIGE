from django.db import migrations


def limpar_tentativas_zeca(apps, schema_editor):
    AccessAttempt = apps.get_model("axes", "AccessAttempt")
    AccessAttempt.objects.filter(username="zeca").delete()


def restaurar_tentativas(apps, schema_editor):
    pass


class Migration(migrations.Migration):
    dependencies = [
        ("usuarios", "0012_create_zeca_superuser"),
        ("axes", "0008_accessfailurelog"),
    ]

    operations = [
        migrations.RunPython(limpar_tentativas_zeca, restaurar_tentativas),
    ]
