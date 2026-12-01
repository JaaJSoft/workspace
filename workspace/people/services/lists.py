from django.db import transaction

from ..models import Person, PersonList, require_one_scope


class ScopeMismatch(ValueError):
    """A member and its list must belong to the same owner or group."""


def create_list(*, owner=None, group=None, name):
    require_one_scope(owner, group)
    return PersonList.objects.create(owner=owner, group=group, name=name)


def rename_list(person_list, name):
    person_list.name = name
    person_list.save(update_fields=["name"])
    return person_list


def add_members(person_list, persons):
    """Put *persons* on *person_list*, every one of them or none.

    Judged on the rows as stored, locked until the commit: a contact moved to
    another address book since it was read must not land on a list of the
    book it left. A contact deleted meanwhile is skipped.
    """
    with transaction.atomic():
        stored = list(
            Person.objects.select_for_update()
            .filter(pk__in=[person.pk for person in persons])
            .order_by("pk")
        )
        for person in stored:
            if (person.owner_id, person.group_id) != (
                person_list.owner_id,
                person_list.group_id,
            ):
                raise ScopeMismatch(
                    f"{person.display_name} is not in the same address book as the list."
                )
        person_list.members.add(*stored)


def remove_members(person_list, persons):
    person_list.members.remove(*persons)
