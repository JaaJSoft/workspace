"""The labels of a project."""

from ..events import LabelCreated, LabelDeleted, LabelUpdated
from ..models import Label
from .announcements import announce
from .rows import write_columns


def create_label(project, *, actor=None, **fields):
    label = Label.objects.create(project=project, **fields)
    announce(LabelCreated, project, actor=actor, uuid=label.pk)
    return label


def update_label(label, changes, *, actor=None):
    write_columns(label, changes)
    announce(LabelUpdated, label.project, actor=actor, uuid=label.pk)
    return label


def delete_label(label, *, actor=None):
    # Its identifier is taken off the instance by the deletion.
    uuid = label.pk
    label.delete()
    announce(LabelDeleted, label.project, actor=actor, uuid=uuid)
