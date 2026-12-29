from django.contrib.auth import get_user_model
from django.db import DEFAULT_DB_ALIAS, transaction
from django.db.models import CharField, Exists, OuterRef, Q, Value
from django.db.models.functions import Concat
from django.utils import timezone
from django.utils.translation import gettext

# One order for every member list, so the member panel and the mention
# autocomplete present people as they joined rather than as the database
# happens to return them.
MEMBER_ORDER = ("joined_at", "uuid")

# How many names a generated group title strings together.
TITLE_NAMES = 3


def user_conversation_ids(user):
    """Return conversation UUIDs where the user is an active member."""
    from ..models import ConversationMember

    return ConversationMember.objects.filter(
        user=user,
        left_at__isnull=True,
    ).values_list("conversation_id", flat=True)


def listed_conversation_ids(user):
    """``user_conversation_ids`` without the temporary ones: what a list, a
    search or a count shows. Never an access check: a temporary conversation
    is its person's to read and to write in."""
    return user_conversation_ids(user).filter(conversation__is_temporary=False)


def held_by(users):
    """A condition on conversations: one of *users* (ids, or a queryset) is in it.

    A direct message stays one with the person who left it: writing to them
    again brings them back in the same one (``get_or_create_dm``).
    """
    from ..models import Conversation, ConversationMember

    return Exists(
        ConversationMember.objects.filter(
            Q(left_at__isnull=True) | Q(conversation__kind=Conversation.Kind.DM),
            conversation=OuterRef("pk"),
            user__in=users,
        )
    )


def announce_deleted(conversation_id, *, but=()):
    """Say that the conversation is about to go, to those who are in it -
    *but* the accounts going with it, who are left nothing to read it on.

    A conversation has no service that deletes it: it goes by cascade, and
    the receiver of its deletion calls this before its members go.
    """
    from workspace.core.events import emit

    from ..events import ConversationDeleted

    told = set(member_user_ids(conversation_id)) - set(but)
    emit(ConversationDeleted, {"uuid": conversation_id}, to=told)


def member_user_ids(conversation_id):
    """Ids of the people in the conversation: who is told what happens in it.

    Bots are members too, and read no stream.
    """
    from ..models import ConversationMember

    return ConversationMember.objects.filter(
        conversation_id=conversation_id,
        left_at__isnull=True,
        user__bot_profile__isnull=True,
    ).values_list("user_id", flat=True)


def active_members_queryset():
    """Active members with the user rows a serializer needs, in MEMBER_ORDER.

    The queryset every ``Prefetch("members", ...)`` should be built from, so a
    conversation carries the same member list wherever it is rendered.
    """
    from ..models import ConversationMember

    return (
        ConversationMember.objects.filter(left_at__isnull=True)
        .select_related("user", "user__bot_profile")
        .order_by(*MEMBER_ORDER)
    )


def dm_partners(user, conversation_ids):
    """The other participant of each direct message, keyed by conversation id.

    Members can only be added to a group (``ConversationMembersView`` rejects
    anything else), so a direct message holds exactly two of them and this
    reads one row per conversation - no ranking, no cap. Groups are absent on
    purpose: they are labelled from their title, so the sidebar never needs to
    know who is in one.
    """
    from ..models import Conversation, ConversationMember

    partners = (
        ConversationMember.objects.filter(
            conversation_id__in=conversation_ids,
            conversation__kind=Conversation.Kind.DM,
            left_at__isnull=True,
        )
        .exclude(user_id=user.id)
        .select_related("user")
    )
    return {m.conversation_id: m.user for m in partners}


def members_named(query, reader):
    """The active memberships of the people other than *reader* whose
    username or full name holds *query*, case and accents aside.

    How a direct message is found: it has no title, only who it is with.
    """
    from ..models import ConversationMember

    return (
        ConversationMember.objects.filter(left_at__isnull=True)
        .exclude(user=reader)
        .annotate(
            full_name=Concat(
                "user__first_name",
                Value(" "),
                "user__last_name",
                output_field=CharField(),
            )
        )
        .filter(Q(user__username__ficontains=query) | Q(full_name__ficontains=query))
    )


def default_group_title(users):
    """The name a group falls back to when its creator supplies none.

    Strings together the first few members, which is what an unnamed group used
    to be *displayed* as. Storing it instead of recomputing it is what lets a
    group row cost nothing in member rows - at the price of a name that no
    longer follows the membership, and of listing the reader among the names.
    """
    names = [(u.get_full_name() or u.username) for u in users[:TITLE_NAMES]]
    return ", ".join(names) or "Group"


def display_name_for(kind, title, partner=None):
    """The name a conversation is labelled with, wherever it is rendered.

    The sidebar row and the heading of its call are two renderings of the same
    label, so they read it from here rather than each deriving it from whatever
    they happen to have loaded - which is how a call ended up listing members
    under a conversation the sidebar called "Group".

    *partner* is only consulted for a direct message: a group is named by its
    title, and every group has one.
    """
    from ..models import Conversation

    if title:
        return title
    if kind == Conversation.Kind.DM:
        if partner:
            return partner.get_full_name() or partner.username
        return gettext("Conversation")
    return gettext("Group")


def backfill_group_titles(conversation_model, member_model, using=DEFAULT_DB_ALIAS):
    """Name the group conversations whose creator left the title blank.

    Called by migration 0030_name_untitled_groups, which passes the historical
    models from the app registry. Its signature therefore has to stay
    compatible, and the body must keep working against historical model
    classes: no model methods, no properties, only fields and the manager.

    A group used to be *displayed* as the names of its first members whenever
    it had no title, recomputed per reader and per request. The sidebar now
    reads the stored title, so rows predating that rule need one too. The name
    it generates is what the reader used to see, minus the exclusion of
    themselves - a stored title is the same for everyone.

    Idempotent: a conversation that already has a title is left alone.
    """
    untitled = list(
        conversation_model.objects.using(using)
        .filter(kind="group", title="")
        .only("uuid")
    )
    if not untitled:
        return 0

    names = {}
    members = (
        member_model.objects.using(using)
        .filter(
            conversation_id__in=[c.uuid for c in untitled],
            left_at__isnull=True,
        )
        .select_related("user")
        .order_by(*MEMBER_ORDER)
    )
    for member in members:
        bucket = names.setdefault(member.conversation_id, [])
        if len(bucket) < TITLE_NAMES:
            user = member.user
            full_name = f"{user.first_name} {user.last_name}".strip()
            bucket.append(full_name or user.username)

    for conversation in untitled:
        conversation.title = ", ".join(names.get(conversation.uuid, [])) or "Group"
    conversation_model.objects.using(using).bulk_update(untitled, ["title"])
    return len(untitled)


def get_active_membership(user, conversation_id):
    """Return the active ConversationMember for *user* in *conversation_id*, or None."""
    from ..models import ConversationMember

    return ConversationMember.objects.filter(
        conversation_id=conversation_id,
        user=user,
        left_at__isnull=True,
    ).first()


def get_conversation_role(user, conversation):
    """Return the user's role in *conversation*: 'admin', 'member', or None.

    None when the user is not an active member. Only groups have admins: both
    people of a direct message are members, and nothing there is gated on it.
    """
    from ..models import ConversationMember

    return (
        ConversationMember.objects.filter(
            conversation=conversation,
            user=user,
            left_at__isnull=True,
        )
        .values_list("role", flat=True)
        .first()
    )


def lock_conversation(conversation_id):
    """Serialize the writers of a conversation until the transaction ends.

    Two admins demoting each other, or the last two leaving at once, would
    both see another admin left and leave the group with none. Posting a
    message takes the same row, through the bump of ``updated_at``.
    """
    from ..models import Conversation

    list(Conversation.objects.select_for_update().filter(pk=conversation_id).only("pk"))


def ensure_group_admin(conversation_id):
    """Promote the oldest active member of a group left without an admin.

    Runs under ``lock_conversation``. Returns the promoted member, or None when
    the group still has an admin, has nobody left, or is a direct message.
    """
    from ..models import Conversation, ConversationMember

    active = ConversationMember.objects.filter(
        conversation_id=conversation_id,
        conversation__kind=Conversation.Kind.GROUP,
        left_at__isnull=True,
    )
    if active.filter(role=ConversationMember.Role.ADMIN).exists():
        return None
    oldest = active.order_by(*MEMBER_ORDER).first()
    if oldest is not None:
        oldest.role = ConversationMember.Role.ADMIN
        oldest.save(update_fields=["role"])
    return oldest


@transaction.atomic
def end_membership(membership, by=None):
    """Take *membership* out of its conversation. *by* is who does it: the
    member leaving, or someone removing them.

    A last admin going hands the group to its oldest remaining member rather
    than leaving it with nobody able to manage it.
    """
    from ..models import ConversationMember
    from .group_changes import member_gone, role_changed
    from .pins import forget_pins

    lock_conversation(membership.conversation_id)
    membership.left_at = timezone.now()
    membership.role = ConversationMember.Role.MEMBER
    membership.save(update_fields=["left_at", "role"])
    forget_pins(membership.conversation_id, [membership.user_id])
    member_gone(membership, by)
    promoted = ensure_group_admin(membership.conversation_id)
    if promoted is not None:
        role_changed(promoted)


@transaction.atomic
def set_member_role(membership, role, by=None):
    """Make *membership* an admin or a member. False if it would leave no admin."""
    from ..models import ConversationMember
    from .group_changes import role_changed

    lock_conversation(membership.conversation_id)
    if role == ConversationMember.Role.MEMBER:
        other_admins = ConversationMember.objects.filter(
            conversation_id=membership.conversation_id,
            left_at__isnull=True,
            role=ConversationMember.Role.ADMIN,
        ).exclude(pk=membership.pk)
        if not other_admins.exists():
            return False
    # Conditional: a member who left since *membership* was read keeps no role,
    # and a role asked for again changes nothing.
    changed = (
        ConversationMember.objects.filter(pk=membership.pk, left_at__isnull=True)
        .exclude(role=role)
        .update(role=role)
    )
    membership.role = role
    if changed:
        role_changed(membership, by)
    return True


@transaction.atomic
def update_conversation(conversation, changes, by=None):
    """Give *conversation* the title or the description of *changes*, and
    say so. What is already as asked changes nothing."""
    from workspace.core.events import emit

    from ..events import ConversationUpdated
    from ..models import Conversation
    from .group_changes import renamed

    if not changes:
        return
    # Against the row as it is now, read under the lock: *conversation* was
    # loaded when the request began, and may be asking for what someone else
    # has changed since.
    lock_conversation(conversation.pk)
    stored = Conversation.objects.values(*changes).get(pk=conversation.pk)
    changed = [field for field, value in changes.items() if stored[field] != value]
    if not changed:
        return
    for field in changed:
        setattr(conversation, field, changes[field])
    conversation.save(update_fields=changed)
    emit(ConversationUpdated, conversation, actor=by)
    if "title" in changed:
        renamed(conversation, by)


def set_generated_title(conversation, title):
    """Give *conversation* the title an assistant worked out for it, and say
    so. No line is kept of it: nobody renamed anything."""
    from workspace.core.events import emit

    from ..events import ConversationUpdated

    conversation.title = title
    conversation.save(update_fields=["title"])
    emit(ConversationUpdated, conversation)


def is_active_member(user_id, conversation_id):
    """Whether *user_id* (a raw id, not a User object) is an active member.

    Companion to ``get_active_membership`` for cases where only the id is known
    (e.g. validating the target of a relayed signal) so membership checks stay
    in one place.
    """
    from ..models import ConversationMember

    return ConversationMember.objects.filter(
        conversation_id=conversation_id,
        user_id=user_id,
        left_at__isnull=True,
    ).exists()


def _active_bot_members(conversation_id):
    from ..models import ConversationMember

    return ConversationMember.objects.filter(
        conversation_id=conversation_id,
        left_at__isnull=True,
        user__bot_profile__isnull=False,
    )


def is_bot_conversation(conversation_id):
    """Whether the conversation includes an active AI bot member: one that
    has left does not count."""
    return _active_bot_members(conversation_id).exists()


def callable_conversations(user):
    """The conversations *user* may call from: those they are in, but for the
    ones with a bot, where nobody would answer."""
    from ..models import Conversation

    return Conversation.objects.filter(
        ~Exists(_active_bot_members(OuterRef("pk"))),
        pk__in=user_conversation_ids(user),
    )


def conversation_bot(conversation_id, *, other_than=None):
    """The bot user active in the conversation, or None.

    *other_than* leaves a user out, so a bot never answers its own message.
    """
    members = _active_bot_members(conversation_id)
    if other_than is not None:
        members = members.exclude(user=other_than)
    member = members.select_related("user").first()
    return member.user if member else None


def can_join_group(candidates):
    """Whether every one of *candidates* may be a member of a group conversation.

    A bot runs its tools with the identity of whoever addressed it, and the
    raw tool results and the history it replays are shown to every member: in
    a group, one member's mail, files or calendar would reach all the others.
    Bots therefore only talk in a direct conversation with one person. The
    candidates need ``bot_profile`` selected.
    """
    return not any(hasattr(candidate, "bot_profile") for candidate in candidates)


def bot_may_run_in(conversation_id):
    """Whether a bot may answer in *conversation_id*: only in a direct one.

    The run-time half of ``can_join_group``, for work queued or scheduled
    before bots were kept out of groups.
    """
    from ..models import Conversation

    return Conversation.objects.filter(
        pk=conversation_id, kind=Conversation.Kind.DM
    ).exists()


def bots_out_of_reach(user, candidates):
    """The pks of the bots among *candidates* that *user* may not use.

    A bot in a conversation answers every member, so bringing one in hands it
    to all of them: *user* must be allowed to use each bot they add. The
    candidates need ``bot_profile`` selected.
    """
    from workspace.ai.models import BotProfile

    profiles = [c.bot_profile for c in candidates if hasattr(c, "bot_profile")]
    return {p.pk for p in profiles} - BotProfile.accessible_among(user, profiles)


def can_add_users(user, candidates):
    """Whether *user* may bring every one of *candidates* into a conversation."""
    return not bots_out_of_reach(user, candidates)


def members_allow_clear(user, active_members):
    """Whether *user* may clear a conversation whose active members are *active_members*.

    Clearing hard-deletes every message for everyone, so it is reserved to a
    private chat with a bot: at least one bot, and *user* as the only person.
    The members need ``user__bot_profile`` selected (``active_members_queryset``).
    """
    human_ids = [
        m.user_id for m in active_members if not hasattr(m.user, "bot_profile")
    ]
    has_bot = len(human_ids) < len(active_members)
    return has_bot and human_ids == [user.id]


def can_clear_conversation(user, conversation_id):
    """Whether *user* may clear every message of *conversation_id*."""
    members = list(active_members_queryset().filter(conversation_id=conversation_id))
    return members_allow_clear(user, members)


@transaction.atomic
def get_or_create_dm(user, other_user):
    """The DM conversation between two users: ``(conversation, created)``.

    Deduplicates by finding an existing DM with exactly these two active members.
    If a member had left, reactivates them. A DM that is made, and a member
    who is back in one, are announced like those of a group.
    """
    from workspace.core.events import emit

    from ..events import ConversationCreated
    from ..models import Conversation, ConversationMember
    from .group_changes import member_added

    user_ids = sorted([user.id, other_user.id])
    # Two first messages between the same pair would each create a DM; the
    # second waits here, then finds the first.
    list(get_user_model().objects.select_for_update().filter(pk=user_ids[0]).only("pk"))

    # Find existing DM with both users as members
    existing = (
        Conversation.objects.filter(kind=Conversation.Kind.DM)
        .filter(
            members__user_id=user_ids[0],
        )
        .filter(
            members__user_id=user_ids[1],
        )
        .first()
    )

    if existing:
        # Reactivate any member that left
        back = list(
            ConversationMember.objects.filter(
                conversation=existing,
                user_id__in=user_ids,
                left_at__isnull=False,
            ).select_related("user", "conversation")
        )
        ConversationMember.objects.filter(pk__in=[m.pk for m in back]).update(
            left_at=None
        )
        for membership in back:
            membership.left_at = None
            member_added(membership, by=user)
        return existing, False

    conversation = Conversation.objects.create(
        kind=Conversation.Kind.DM,
        created_by=user,
    )
    ConversationMember.objects.bulk_create(
        [
            ConversationMember(conversation=conversation, user=user),
            ConversationMember(conversation=conversation, user=other_user),
        ]
    )
    emit(ConversationCreated, conversation, actor=user)
    return conversation, True


def get_unread_counts(user):
    """Return unread message counts for each conversation the user is in.

    The total leaves out the conversations set to notify of nothing: their
    own count still shows in the list, where the user goes looking for them.
    A temporary conversation is in no list: its notification alone says it
    was answered.
    """
    from ..models import ConversationMember

    memberships = ConversationMember.objects.filter(
        user=user,
        left_at__isnull=True,
        unread_count__gt=0,
        conversation__is_temporary=False,
    ).values_list("conversation_id", "unread_count", "notification_level")

    conversations = {}
    total = 0
    for conv_id, count, level in memberships:
        conversations[str(conv_id)] = count
        if level != ConversationMember.NotificationLevel.NONE:
            total += count

    return {"total": total, "conversations": conversations}


@transaction.atomic
def start_conversation(user, others, title="", is_temporary=False):
    """Start a conversation between *user* and *others*: ``(conversation, created)``.

    One other person is a direct message, found again when the two already
    have one; a bot always gets a new one. Several make a group *user* is the
    admin of. *is_temporary* is for a bot's alone (``services/temporary.py``).
    """
    from workspace.core.events import emit

    from ..events import ConversationCreated
    from ..models import Conversation, ConversationMember

    if len(others) == 1:
        [other] = others
        if not hasattr(other, "bot_profile"):
            return get_or_create_dm(user, other)
        conversation = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=user, is_temporary=is_temporary
        )
        ConversationMember.objects.bulk_create(
            [
                ConversationMember(conversation=conversation, user=user),
                ConversationMember(conversation=conversation, user=other),
            ]
        )
        emit(ConversationCreated, conversation, actor=user)
        return conversation, True

    members = [user, *(other for other in others if other.id != user.id)]
    conversation = Conversation.objects.create(
        kind=Conversation.Kind.GROUP,
        title=title or default_group_title(members),
        created_by=user,
    )
    ConversationMember.objects.bulk_create(
        ConversationMember(
            conversation=conversation,
            user=member,
            role=ConversationMember.Role.ADMIN
            if member.id == user.id
            else ConversationMember.Role.MEMBER,
        )
        for member in members
    )
    emit(ConversationCreated, conversation, actor=user)
    return conversation, True
