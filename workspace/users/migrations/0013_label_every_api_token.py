from django.conf import settings
from django.db import migrations


def label_every_token(apps, schema_editor):
    """The API names a token by the uuid of its label. A token made in the
    admin had none, and could be neither listed nor revoked through the API."""
    app_label, model_name = settings.KNOX_TOKEN_MODEL.split(".")
    AuthToken = apps.get_model(app_label, model_name)
    APITokenLabel = apps.get_model("users", "APITokenLabel")
    db = schema_editor.connection.alias
    labelled = APITokenLabel.objects.using(db).values("auth_token_id")
    unlabelled = AuthToken.objects.using(db).exclude(pk__in=labelled)
    APITokenLabel.objects.using(db).bulk_create(
        [APITokenLabel(auth_token_id=pk) for pk in unlabelled.values_list("pk", flat=True)]
    )


class Migration(migrations.Migration):
    dependencies = [
        ("users", "0012_groupvisibility"),
        migrations.swappable_dependency(settings.KNOX_TOKEN_MODEL),
    ]

    operations = [
        migrations.RunPython(label_every_token, migrations.RunPython.noop),
    ]
