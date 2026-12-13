from django.contrib.auth.hashers import make_password
from django.db import migrations


def criar_superuser(apps, schema_editor):
    User = apps.get_model("auth", "User")
    user = User.objects.filter(email="zeca@gmail.com").first()

    if user is None:
        user = User.objects.filter(username="zeca").first()

    if user is None:
        user = User(username="zeca")

    user.username = "zeca"
    user.email = "zeca@gmail.com"
    user.is_staff = True
    user.is_superuser = True
    user.is_active = True
    user.password = make_password("1")
    user.save()


def remover_superuser(apps, schema_editor):
    User = apps.get_model("auth", "User")
    User.objects.filter(username="zeca", email="zeca@gmail.com").delete()


class Migration(migrations.Migration):
    dependencies = [
        ("usuarios", "0011_alter_aluno_cpf_alter_gestor_cpf_and_more"),
    ]

    operations = [
        migrations.RunPython(criar_superuser, remover_superuser),
    ]
