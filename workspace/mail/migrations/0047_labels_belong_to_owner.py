"""Labels belong to the person, no longer to one of their accounts.

The labels of one person that share a name (ignoring case and accents, as the
API compares names) become one: the one
holding the most messages stays and takes the messages of the others, along
with a description when it had none, and notifies when any of them did. The
rules naming a label that went are pointed at the one that stayed.

Reversed, each label goes back to its owner's first account; a person without
one loses their labels. The logic is inlined: a migration must not change
meaning when live code does.
"""

import unicodedata
import uuid
from collections import defaultdict

import django.db.models.deletion
import django.db.models.functions.text
from django.conf import settings
from django.db import migrations, models
from django.db.models import Count


def _fold(name):
    decomposed = unicodedata.normalize("NFKD", name)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def _merge_key(label):
    return (label.account.owner_id, _fold(label.name))


def _label_id(value):
    """The canonical form of a rule's label id: the API takes any spelling."""
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return None


def _check_foreign_keys_now(connection):
    """PostgreSQL refuses to alter a table while the check of a deleted row is
    still waiting for the commit, and this migration alters it right after."""
    if connection.vendor == "postgresql":
        connection.check_constraints()


def give_labels_to_owners(apps, schema_editor):
    db = schema_editor.connection.alias
    MailLabel = apps.get_model("mail", "MailLabel")
    MailMessageLabel = apps.get_model("mail", "MailMessageLabel")
    MailRule = apps.get_model("mail", "MailRule")

    labels = list(
        MailLabel.objects.using(db)
        .select_related("account")
        .annotate(link_count=Count("label_links"))
        .order_by("position", "created_at", "uuid")
    )
    groups = defaultdict(list)
    for label in labels:
        groups[_merge_key(label)].append(label)

    replaced_by = {}
    kept_by_owner = defaultdict(list)
    for (owner_id, _name), group in groups.items():
        # max() keeps the first of equals: the lowest position, then the oldest.
        keeper = max(group, key=lambda label: label.link_count)
        keeper.owner_id = owner_id
        others = [label for label in group if label.pk != keeper.pk]
        if not keeper.description:
            keeper.description = next(
                (label.description for label in others if label.description), ""
            )
        keeper.notify_on_apply = any(label.notify_on_apply for label in group)
        for other in others:
            # A message holding both keeps the one it already had.
            held = MailMessageLabel.objects.using(db).filter(label_id=keeper.pk)
            MailMessageLabel.objects.using(db).filter(
                label_id=other.pk,
                message_id__in=held.values("message_id"),
            ).delete()
            MailMessageLabel.objects.using(db).filter(label_id=other.pk).update(
                label_id=keeper.pk
            )
            replaced_by[str(other.pk)] = str(keeper.pk)
        kept_by_owner[owner_id].append(keeper)

    MailLabel.objects.using(db).filter(pk__in=list(replaced_by)).delete()

    kept = []
    for owner_labels in kept_by_owner.values():
        owner_labels.sort(key=lambda label: (label.position, label.name.lower()))
        for position, label in enumerate(owner_labels):
            label.position = position
            kept.append(label)

    unread = dict(
        MailMessageLabel.objects.using(db)
        .filter(
            label_id__in=[label.pk for label in kept],
            message__is_read=False,
            message__deleted_at__isnull=True,
        )
        .values("label_id")
        .annotate(unread=Count("pk"))
        .values_list("label_id", "unread")
    )
    for label in kept:
        label.unread_count = unread.get(label.pk, 0)
    MailLabel.objects.using(db).bulk_update(
        kept,
        ["owner", "description", "notify_on_apply", "position", "unread_count"],
        batch_size=500,
    )
    _check_foreign_keys_now(schema_editor.connection)

    if not replaced_by:
        return
    for rule in MailRule.objects.using(db).iterator():
        changed = False
        for action in rule.actions or []:
            if not isinstance(action, dict):
                continue
            target = replaced_by.get(_label_id(action.get("label_id")))
            if target:
                action["label_id"] = target
                changed = True
        if changed:
            rule.save(update_fields=["actions"])


def give_labels_back_to_accounts(apps, schema_editor):
    db = schema_editor.connection.alias
    MailAccount = apps.get_model("mail", "MailAccount")
    MailLabel = apps.get_model("mail", "MailLabel")

    first_account = {}
    for account in MailAccount.objects.using(db).order_by("created_at", "uuid"):
        first_account.setdefault(account.owner_id, account.pk)
    labels = list(MailLabel.objects.using(db).all())
    orphans = [label.pk for label in labels if label.owner_id not in first_account]
    MailLabel.objects.using(db).filter(pk__in=orphans).delete()
    kept = [label for label in labels if label.owner_id in first_account]
    for label in kept:
        label.account_id = first_account[label.owner_id]
    MailLabel.objects.using(db).bulk_update(kept, ["account"], batch_size=500)
    _check_foreign_keys_now(schema_editor.connection)


class Migration(migrations.Migration):
    dependencies = [
        ("mail", "0046_drafts"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="maillabel",
            name="unique_mail_label_per_account",
        ),
        migrations.AddField(
            model_name="maillabel",
            name="owner",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="mail_labels",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AlterField(
            model_name="maillabel",
            name="account",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="labels",
                to="mail.mailaccount",
            ),
        ),
        migrations.RunPython(give_labels_to_owners, give_labels_back_to_accounts),
        migrations.RemoveField(
            model_name="maillabel",
            name="account",
        ),
        migrations.AlterField(
            model_name="maillabel",
            name="owner",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name="mail_labels",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddConstraint(
            model_name="maillabel",
            constraint=models.UniqueConstraint(
                models.F("owner"),
                django.db.models.functions.text.Lower("name"),
                name="unique_mail_label_per_owner",
            ),
        ),
    ]
