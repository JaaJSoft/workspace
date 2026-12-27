import unicodedata

from django.conf import settings
from django.db import models

from workspace.common.text import fold_text
from workspace.common.uuids import uuid_v7_or_v4

EMAIL_TYPES = ("home", "work", "other")
PHONE_TYPES = ("home", "work", "cell", "fax", "other")
ADDRESS_TYPES = ("home", "work", "other")

SOURCE_MANUAL = "manual"
SOURCE_IMPORT = "import"
SOURCE_CARDDAV = "carddav"
SOURCE_CHOICES = [
    (SOURCE_MANUAL, "Manual"),
    (SOURCE_IMPORT, "Import"),
    (SOURCE_CARDDAV, "Synced from a device"),
]


def _one_scope_constraint(name):
    """Exactly one of ``owner`` / ``group`` is set."""
    return models.CheckConstraint(
        condition=(
            models.Q(owner__isnull=False, group__isnull=True)
            | models.Q(owner__isnull=True, group__isnull=False)
        ),
        name=name,
    )


def require_one_scope(owner, group):
    """Exactly one of ``owner`` / ``group``, checked before the constraint refuses it."""
    if (owner is None) == (group is None):
        raise ValueError(
            "An address book row belongs to exactly one owner or one group."
        )


def _unique_dav_name_constraints(prefix):
    """A CardDAV resource name is unique within its address book."""
    return [
        models.UniqueConstraint(
            fields=[scope, "dav_name"],
            condition=models.Q(**{f"{scope}__isnull": False}) & ~models.Q(dav_name=""),
            name=f"{prefix}_unique_dav_name_per_{scope}",
        )
        for scope in ("owner", "group")
    ]


# What `search_text_for` reads, in its order.
SEARCHED_NAMES = ("display_name", "given_name", "family_name", "organization")
SEARCHED_ENTRIES = ("emails", "phones")
SEARCHED_FIELDS = frozenset(SEARCHED_NAMES + SEARCHED_ENTRIES)


def search_text_for(person):
    """One folded string every search runs against, in place of a JSON scan.

    Folded with ``fold_text``: a search must fold its query the same way, or
    an accented or capitalized query matches nothing.
    """
    parts = [
        *(getattr(person, name) for name in SEARCHED_NAMES),
        *(
            entry.get("value", "")
            for name in SEARCHED_ENTRIES
            for entry in getattr(person, name) or []
        ),
    ]
    return fold_text(" ".join(part.strip() for part in parts if part and part.strip()))


def initial_of(display_name):
    """The header a name is listed under: its accent-folded initial, or ``#``."""
    first = unicodedata.normalize("NFKD", display_name[:1])[:1].upper()
    return first if first.isalpha() else "#"


def sort_key_for(display_name):
    """What the contact list is ordered by: the header, ``#`` last, then the
    name without its case.

    Bytes, because both databases compare them one by one. A text column
    follows a collation: SQLite's puts ``Zoe`` before ``alain``, PostgreSQL's
    may interleave accents, and either splits a letter into several headers.
    """
    initial = initial_of(display_name)
    rank = "1" if initial == "#" else "0"
    # NUL ends the header, so "S" and its names come before "SS" and its own.
    return f"{rank}{initial}\0{display_name.casefold()}".encode()


class Person(models.Model):
    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="persons",
    )
    group = models.ForeignKey(
        "auth.Group",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="persons",
    )
    display_name = models.CharField(max_length=255)
    given_name = models.CharField(max_length=255, blank=True, default="")
    family_name = models.CharField(max_length=255, blank=True, default="")
    organization = models.CharField(max_length=255, blank=True, default="")
    title = models.CharField(max_length=255, blank=True, default="")
    birthday = models.DateField(null=True, blank=True)
    emails = models.JSONField(default=list, blank=True)
    phones = models.JSONField(default=list, blank=True)
    addresses = models.JSONField(default=list, blank=True)
    # vCard properties with no column of their own, kept for the round trip.
    extra_properties = models.JSONField(default=dict, blank=True)
    notes = models.TextField(blank=True, default="")
    source = models.CharField(
        max_length=16, choices=SOURCE_CHOICES, default=SOURCE_MANUAL
    )
    # The vCard UID the person came in with: a re-import finds it again by
    # this, before falling back to an email match.
    import_uid = models.CharField(max_length=255, blank=True, default="")
    # CardDAV resource name in its address book; blank means "<uuid>.vcf".
    dav_name = models.CharField(max_length=255, blank=True, default="")
    linked_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="linked_persons",
    )
    has_avatar = models.BooleanField(default=False)
    # Never cut: the lookup of a contact by email starts from this column. No
    # index: every search is by substring, which none serves, and PostgreSQL
    # refuses to index a long text.
    search_text = models.TextField(blank=True, default="")
    # No index: the list sorts the rows of the few books its reader reaches,
    # and an index on the key alone would have it walk every user's contacts.
    sort_key = models.BinaryField(default=b"")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["display_name", "uuid"]
        constraints = [
            _one_scope_constraint("person_one_scope"),
            models.UniqueConstraint(
                fields=["owner", "linked_user"],
                condition=models.Q(owner__isnull=False, linked_user__isnull=False),
                name="person_unique_linked_user_per_owner",
            ),
            models.UniqueConstraint(
                fields=["group", "linked_user"],
                condition=models.Q(group__isnull=False, linked_user__isnull=False),
                name="person_unique_linked_user_per_group",
            ),
            *_unique_dav_name_constraints("person"),
        ]
        indexes = [
            models.Index(fields=["owner", "display_name"], name="person_owner_name"),
            models.Index(fields=["group", "display_name"], name="person_group_name"),
            models.Index(fields=["owner", "import_uid"], name="person_owner_uid"),
            models.Index(fields=["group", "import_uid"], name="person_group_uid"),
        ]

    def __str__(self):
        return self.display_name

    def save(self, *args, **kwargs):
        self.search_text = search_text_for(self)
        self.sort_key = sort_key_for(self.display_name)
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            # Only next to what each is made from: this instance may hold the
            # names the row had before somebody else changed them.
            written = set(update_fields)
            if not SEARCHED_FIELDS.isdisjoint(written):
                written.add("search_text")
            if "display_name" in written:
                written.add("sort_key")
            kwargs["update_fields"] = written
        super().save(*args, **kwargs)

    @property
    def primary_email(self):
        return self.emails[0]["value"] if self.emails else ""


class PersonList(models.Model):
    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="person_lists",
    )
    group = models.ForeignKey(
        "auth.Group",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="person_lists",
    )
    name = models.CharField(max_length=255)
    members = models.ManyToManyField(Person, related_name="lists", blank=True)
    # The UID and CardDAV resource name a device created the list with.
    import_uid = models.CharField(max_length=255, blank=True, default="")
    dav_name = models.CharField(max_length=255, blank=True, default="")
    # Member UIDs a device sent before their cards: served back as sent, and
    # turned into members when the cards arrive.
    pending_member_uids = models.JSONField(default=list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name", "uuid"]
        constraints = [
            _one_scope_constraint("person_list_one_scope"),
            models.UniqueConstraint(
                fields=["owner", "name"],
                condition=models.Q(owner__isnull=False),
                name="person_list_unique_name_per_owner",
            ),
            models.UniqueConstraint(
                fields=["group", "name"],
                condition=models.Q(group__isnull=False),
                name="person_list_unique_name_per_group",
            ),
            *_unique_dav_name_constraints("person_list"),
        ]

    def __str__(self):
        return self.name


class AddressBook(models.Model):
    """The sync state of one address book: a user's own, or a group's.

    The address book itself is the scope (``owner`` or ``group``); this row
    only exists once something in it changed, and holds the revision every
    change bumps - the CardDAV sync token and ctag.
    """

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    owner = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="address_book",
    )
    group = models.OneToOneField(
        "auth.Group",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="address_book",
    )
    sync_revision = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [_one_scope_constraint("address_book_one_scope")]

    def __str__(self):
        return f"{self.owner_id or self.group_id}@{self.sync_revision}"


class AddressBookChange(models.Model):
    """The last revision at which one card of an address book changed.

    A card is a person or a list. One row per card, rewritten on every
    change. The card may be gone - deleted or moved to another book - which
    is why ``object_uuid`` is no foreign key and ``name`` keeps the href to
    report it under.
    """

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    address_book = models.ForeignKey(
        AddressBook, on_delete=models.CASCADE, related_name="changes"
    )
    object_uuid = models.UUIDField()
    name = models.CharField(max_length=255)
    revision = models.PositiveBigIntegerField()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["address_book", "object_uuid"],
                name="unique_change_per_address_book",
            ),
        ]
        indexes = [
            models.Index(fields=["address_book", "revision"], name="abchange_book_rev"),
        ]

    def __str__(self):
        return f"{self.address_book_id}/{self.name}@{self.revision}"
