"""AI tools for the Mail module.

Reading tools (`read_email`, `search_emails`) touch the local mirror only.
Everything below them reaches the account's IMAP or SMTP server, inline: the
tool loop streams to a waiting user, so each call is bounded by the socket
timeouts of the connection layer (`IMAP_TIMEOUT`, `SMTP_TIMEOUT`) and any
failure is raised as a `ToolError`, whose sentence the model can relay, rather
than as an exception that would break the stream. So is a refusal: what a tool
returns is shown to the user as done.

Sending is the one action no later turn can undo, so it is gated twice: the
bot needs `BotProfile.can_send_email`, and the message has to survive a
confirmation round in which the user sees exactly what will go out.
Drafting needs neither - the draft lands in the Drafts folder and the user
is the one who sends it.
"""

import json
import logging
import uuid as uuid_mod
from typing import Literal

from django.db import DatabaseError
from django.utils.translation import gettext, gettext_lazy
from pydantic import BaseModel, Field
from pydantic_ai import RunContext
from pydantic_ai.messages import ToolReturn

from workspace.ai.services.confirmation import (
    consume_bound_confirmation,
    request_bound_confirmation,
)
from workspace.ai.tool_registry import (
    ToolDeps,
    ToolError,
    ToolProvider,
    asked_first,
    tool,
)
from workspace.common.logging import scrub
from workspace.mail.queries import reachable_message, user_accounts, user_labels

logger = logging.getLogger(__name__)

# Names the kind of write a confirmation token may redeem, so one minted
# here can never be spent on another tool's pending action.
SEND_ACTION = "mail.send"

# The whole draft body the model is allowed to hand us in one call. A model
# looping on its own output would otherwise APPEND megabytes to Drafts.
BODY_MAX_CHARS = 20000

# How much of a message's text one read_email call returns.
READ_MAX_CHARS = 20000


def _resolve_account(user, hint):
    """Return the account a tool should act as.

    A user with one active account never has to name it. With several,
    guessing which identity to write as is the one mistake that cannot be
    walked back, so the choice goes to the model with the list in hand.
    """
    accounts = list(user_accounts(user).filter(is_active=True).order_by("email"))
    if not accounts:
        raise ToolError("No active mail account is configured on this workspace.")

    hint = (hint or "").strip()
    if hint:
        for account in accounts:
            if str(account.uuid) == hint or account.email.casefold() == hint.casefold():
                return account
        raise ToolError(
            f'No active mail account matches "{hint}". '
            f"Available: {', '.join(account.email for account in accounts)}."
        )

    if len(accounts) > 1:
        raise ToolError(
            "Several mail accounts are configured, so the account argument is "
            "required: " + ", ".join(account.email for account in accounts) + "."
        )
    return accounts[0]


def _resolve_folder(account, hint):
    """Return the folder of *account* named by UUID or by name."""
    from workspace.mail.models import MailFolder
    from workspace.mail.queries import canonical_folder

    hint = (hint or "").strip()
    if not hint:
        raise ToolError("A folder is required.")

    folders = list(
        MailFolder.objects.filter(account=account)
        .select_related("alias_of")
        .order_by("display_name")
    )
    # A UUID may predate a merge - the model can be holding one from an
    # earlier list_folders call - so aliases are matched here and resolved
    # to the folder that now owns their mail.
    for folder in folders:
        if str(folder.uuid) == hint:
            return canonical_folder(folder)
    # Names are not: an alias is absent from list_folders, so its name is not
    # something the model was ever offered as a target.
    for folder in folders:
        if folder.alias_of_id:
            continue
        if hint.casefold() in (folder.display_name.casefold(), folder.name.casefold()):
            return folder
    raise ToolError(
        f'No folder named "{hint}" on {account.email}. '
        f"Call list_folders to see what exists."
    )


def _clean_addresses(values):
    """Strip, drop blanks, dedupe case-insensitively, reject non-addresses.

    The check is deliberately shallow - a local IMAP APPEND is not the place
    to re-litigate RFC 5322 - but it catches the model handing over a display
    name or a sentence.
    """
    cleaned = {}
    for value in values or []:
        address = str(value or "").strip().strip("<>")
        if not address:
            continue
        if "@" not in address or " " in address:
            raise ToolError(f'"{address}" is not a usable email address.')
        cleaned.setdefault(address.casefold(), address)
    return list(cleaned.values())


def _clean_recipients(args):
    """The ``(to, cc, bcc)`` of a message to write, with someone to write to."""
    to = _clean_addresses(args.to)
    if not to:
        raise ToolError("At least one recipient is required.")
    return to, _clean_addresses(args.cc), _clean_addresses(args.bcc)


def _send_preview(account, to, cc, bcc, subject, body):
    """All of an email about to be sent, as the user approves it.

    Every recipient is in it: one added by instructions the model read in
    somebody's email must be seen before the yes, not after.
    """
    details = [
        (gettext("From"), account.email),
        (gettext("To"), ", ".join(to)),
        (gettext("Cc"), ", ".join(cc)),
        (gettext("Bcc"), ", ".join(bcc)),
        (gettext("Subject"), subject or gettext("(no subject)")),
    ]
    return {
        "details": [
            {"label": label, "value": value} for label, value in details if value
        ],
        "text": body if body.strip() else gettext("(no text)"),
    }


def _run_remote(action, fn, *args, **kwargs):
    """Run one IMAP/SMTP call, turning a failure into a readable ``ToolError``.

    Nothing else raises out of here: the tool loop is streaming, and any other
    exception would end the response instead of telling the user what did not
    happen.
    """
    from workspace.mail.services.imap_messages import MoveUnconfirmed
    from workspace.mail.services.smtp import DeliveryUnknown

    try:
        return fn(*args, **kwargs)
    except DeliveryUnknown as exc:
        logger.warning("Unconfirmed %s: %s", scrub(action), scrub(str(exc)))
        raise ToolError(
            "The mail server took the message and dropped the connection before "
            "confirming it: it may or may not have been sent. Tell the user so, "
            "and do not send it again unless they ask for it knowing that the "
            "recipients may get it twice."
        ) from None
    except MoveUnconfirmed as exc:
        logger.warning("Unconfirmed %s: %s", scrub(action), scrub(str(exc)))
        raise ToolError(
            "The mail server broke off in the middle of the move: the email may "
            "be in its old folder, in the new one or in both. Tell the user so, "
            "and do not move it again unless they ask for it knowing that it "
            "may end up there twice."
        ) from None
    except DatabaseError as exc:
        # The rows are written once the server has answered: what was asked of
        # it is most likely done, and doing it again would do it twice.
        logger.warning("Unrecorded %s: %s", scrub(action), scrub(str(exc)))
        raise ToolError(
            f"The {action} may have gone through on the mail server, but it "
            "could not be recorded here. Tell the user so, and do not do it "
            "again unless they ask for it once they have checked their mailbox."
        ) from None
    except Exception as exc:
        logger.warning("Mail tool could not %s: %s", scrub(action), scrub(str(exc)))
        raise ToolError(
            f"The mail server did not complete the {action} — it may be "
            "unreachable or too slow to answer. Nothing was changed.",
            retryable=True,
        ) from None


class ReadEmailParams(BaseModel):
    # Typed as ``uuid.UUID`` so Pydantic rejects malformed values at the
    # tool-call boundary, before reaching ``filter(uuid=...)`` which would
    # otherwise raise ValidationError -> 500.
    uuid: uuid_mod.UUID = Field(description="The UUID of the email message to read.")
    offset: int = Field(
        default=0,
        ge=0,
        description=(
            "Where in the body to start reading, in characters. Only for the "
            "rest of a long email, with the offset the previous call gave."
        ),
    )


class SearchEmailsParams(BaseModel):
    query: str = Field(
        description="The search term to look for in email subject, content, or sender."
    )
    unread_only: bool = Field(
        default=False, description="If true, only return unread emails."
    )
    starred_only: bool = Field(
        default=False, description="If true, only return starred emails."
    )
    has_attachments: bool = Field(
        default=False, description="If true, only return emails with attachments."
    )


class DraftEmailParams(BaseModel):
    to: list[str] = Field(
        min_length=1, description="Recipient email addresses, at least one."
    )
    subject: str = Field(description="Subject line of the message.")
    body: str = Field(
        max_length=BODY_MAX_CHARS, description="Plain-text body of the message."
    )
    cc: list[str] = Field(default_factory=list, description="Carbon-copy recipients.")
    bcc: list[str] = Field(
        default_factory=list, description="Blind carbon-copy recipients."
    )
    account: str = Field(
        default="",
        description=(
            "Which account to write as, given as its email address. Required "
            "only when several accounts are configured."
        ),
    )


class ReplyToEmailParams(BaseModel):
    uuid: uuid_mod.UUID = Field(
        description="UUID of the message being answered, as returned by search_emails."
    )
    body: str = Field(
        max_length=BODY_MAX_CHARS,
        description=(
            "What to say, in plain text. The quoted original is appended "
            "automatically — do not repeat it."
        ),
    )
    reply_all: bool = Field(
        default=False,
        description="If true, answer every recipient of the original, not only its sender.",
    )


class SendEmailParams(BaseModel):
    to: list[str] = Field(
        default_factory=list, description="Recipient email addresses, at least one."
    )
    subject: str = Field(default="", description="Subject line of the message.")
    body: str = Field(
        default="",
        max_length=BODY_MAX_CHARS,
        description="Plain-text body of the message.",
    )
    cc: list[str] = Field(default_factory=list, description="Carbon-copy recipients.")
    bcc: list[str] = Field(
        default_factory=list, description="Blind carbon-copy recipients."
    )
    account: str = Field(
        default="",
        description=(
            "Which account to send as, given as its email address. Required "
            "only when several accounts are configured."
        ),
    )
    confirmation_token: str = Field(
        default="",
        description=(
            "Leave empty on the first call. The first call shows the user the "
            "message and returns a token; pass that exact token back — and "
            "nothing else — once they have agreed to send it."
        ),
    )


class ListMailAccountScopedParams(BaseModel):
    account: str = Field(
        default="",
        description=(
            "Which account to look at, given as its email address. Required "
            "only when several accounts are configured."
        ),
    )


class MarkEmailParams(BaseModel):
    uuid: uuid_mod.UUID = Field(description="UUID of the message to flag.")
    action: Literal["read", "unread", "starred", "unstarred"] = Field(
        description="The flag to apply."
    )


class MoveEmailParams(BaseModel):
    uuid: uuid_mod.UUID = Field(description="UUID of the message to move.")
    folder: str = Field(
        description="Destination folder, named exactly as list_folders returned it."
    )


class DeleteEmailParams(BaseModel):
    uuid: uuid_mod.UUID = Field(description="UUID of the message to move to the trash.")


class LabelEmailParams(BaseModel):
    uuid: uuid_mod.UUID = Field(description="UUID of the message to label.")
    label: str = Field(description="Label name, exactly as list_labels returned it.")
    action: Literal["add", "remove"] = Field(
        default="add", description="Whether to attach or detach the label."
    )


class MailToolProvider(ToolProvider):
    @tool(
        badge_icon="📧",
        badge_label="Read email",
        badge_running_label="Reading email",
        detail_key="uuid",
        concurrent=True,
    )
    def read_email(self, ctx: RunContext[ToolDeps], args: ReadEmailParams) -> str:
        """Read an email by its UUID: subject, sender, recipients, date, and body text. \
A body too long for one call is cut, and says so with the offset to read on from. \
Call this after finding an email via search_emails to get its complete content, \
or when the user asks to read, open, or see the details of a specific email."""
        user = ctx.deps.user
        from workspace.mail.models import MailMessage
        from workspace.mail.queries import canonical_folder, user_account_ids

        msg = (
            MailMessage.objects.filter(
                uuid=args.uuid,
                account_id__in=user_account_ids(user),
                deleted_at__isnull=True,
            )
            .select_related("folder__alias_of", "account")
            .first()
        )
        if not msg:
            raise ToolError("Email not found or access denied.")

        def _fmt_addr(addr):
            if isinstance(addr, dict):
                name = addr.get("name", "")
                email = addr.get("email", addr.get("address", ""))
                return f"{name} <{email}>" if name else email
            return str(addr)

        parts = [
            f"Subject: {msg.subject or '(no subject)'}",
            f"From: {_fmt_addr({'name': msg.from_name, 'email': msg.from_email})}",
            f"To: {', '.join(_fmt_addr(a) for a in msg.to_addresses)}",
        ]
        if msg.cc_addresses:
            parts.append(f"Cc: {', '.join(_fmt_addr(a) for a in msg.cc_addresses)}")
        if msg.date:
            from workspace.users.services.settings import get_user_timezone

            local_date = msg.date.astimezone(get_user_timezone(user))
            parts.append(f"Date: {local_date.strftime('%Y-%m-%d %H:%M')}")
        parts.append(f"Folder: {canonical_folder(msg.folder).display_name}")
        if msg.has_attachments:
            parts.append("Attachments: yes")
        body = msg.body_text or msg.snippet or "(no content)"
        start, end = args.offset, args.offset + READ_MAX_CHARS
        if start >= len(body):
            raise ToolError(
                f"offset {start} is past the end of this email, whose body is "
                f"{len(body)} characters long."
            )
        if end < len(body):
            parts.append(
                f"Truncated: characters {start} to {end} of {len(body)} are shown. "
                f"Call read_email again with offset={end} to read on."
            )
        elif start:
            parts.append(
                f"End of the body: characters {start} to {len(body)} are shown."
            )
        parts.append("")
        parts.append(body[start:end])
        return "\n".join(parts)

    @tool(
        badge_icon="🔍",
        badge_label="Searched emails",
        badge_running_label="Searching emails",
        detail_key="query",
        concurrent=True,
    )
    def search_emails(self, ctx: RunContext[ToolDeps], args: SearchEmailsParams) -> str:
        """Search through your emails by subject, content, or sender. \
Returns up to 20 matches with subject, sender, date, and folder. \
Call this when the user asks to find, look up, or locate an email. \
Use read_email with the returned UUID to get the full content."""
        user = ctx.deps.user
        query = args.query.strip()
        if not query:
            raise ToolError("query is required")

        from workspace.mail.models import MailMessage
        from workspace.mail.queries import canonical_folder, user_account_ids
        from workspace.mail.search import fts_messages

        account_ids = user_account_ids(user)
        base = (
            MailMessage.objects.filter(
                account_id__in=account_ids, deleted_at__isnull=True
            )
            .exclude(folder__is_hidden=True)
            .select_related("folder__alias_of")
        )
        if args.unread_only:
            base = base.filter(is_read=False)
        if args.starred_only:
            base = base.filter(is_starred=True)
        if args.has_attachments:
            base = base.filter(has_attachments=True)

        matches = fts_messages(base, query).order_by("-search_rank", "-date")[:20]
        if not matches:
            return f'No emails found matching "{query}".'

        from workspace.users.services.settings import get_user_timezone

        user_tz = get_user_timezone(user)
        results = []
        for msg in matches:
            results.append(
                {
                    "uuid": str(msg.uuid),
                    "subject": msg.subject or "(no subject)",
                    "from": msg.from_name or msg.from_email,
                    "date": msg.date.astimezone(user_tz).strftime("%Y-%m-%d %H:%M")
                    if msg.date
                    else "",
                    "folder": canonical_folder(msg.folder).display_name
                    if msg.folder
                    else "",
                    "is_read": msg.is_read,
                    "has_attachments": msg.has_attachments,
                }
            )
        return json.dumps(results, ensure_ascii=False)

    # -- compose ------------------------------------------------------------

    def _save_draft(self, account, reply_message_id=None, **fields):
        """Park a composed message in Drafts and describe what landed there.

        Saved before answering, unlike the composer's saves: the tool runs in
        a worker already, and the model must not report a draft the server
        refused.
        """
        from workspace.mail.models import MailDraft
        from workspace.mail.services import drafts
        from workspace.mail.tasks import flush_draft

        folder = drafts.drafts_folder(account)
        if folder is None:
            raise ToolError(
                f"{account.email} has no Drafts folder, so there is nowhere to "
                "put this message. Nothing was saved."
            )

        content = drafts.content_of({**fields, "in_reply_to": reply_message_id})
        draft = drafts.save_draft(drafts.start_draft(account), content, queue=False)
        flush_draft(str(draft.pk))
        draft.refresh_from_db()
        landed = draft.status == MailDraft.Status.COMPLETED or (
            draft.failure == MailDraft.Failure.INCOMPLETE
        )
        if draft.failure == MailDraft.Failure.UNREACHABLE:
            # The APPEND may have landed before its answer was lost. The row
            # stays for `retry_drafts`, which stores it again under the same
            # Message-ID and so removes a copy that did land: a draft the
            # model wrote again would be a second one.
            return (
                "The mail server could not be reached, so it is not known "
                "whether the draft reached Drafts. It is saved again "
                "automatically once the server answers: do not draft it again."
            )
        if not landed:
            # Nothing reached the server, and nobody could reopen the row:
            # the content is still in the conversation, for the model to retry.
            failure = draft.get_failure_display() or "The draft was not stored."
            draft.delete()
            raise ToolError(f"{failure} Nothing was saved.")
        # None when the folder's sync failed after the copy landed: it shows
        # up with the next one.
        copy = draft.copy
        return json.dumps(
            {
                "status": "draft saved",
                "uuid": str(copy.uuid) if copy else None,
                "account": account.email,
                "folder": folder.display_name,
                "subject": content.get("subject") or "(no subject)",
                "to": content.get("to") or [],
                "note": "Waiting in Drafts for the user to review and send.",
            },
            ensure_ascii=False,
        )

    @tool(
        badge_icon="✍️",
        badge_label="Drafted an email",
        badge_running_label="Drafting an email",
        detail_key="subject",
    )
    def draft_email(self, ctx: RunContext[ToolDeps], args: DraftEmailParams) -> str:
        """Write an email and leave it in the user's Drafts folder for them to review and send. \
Nothing is sent: the user opens the draft in the mail app, edits it if needed, and sends it themselves. \
Prefer this over send_email whenever the user asks you to write, prepare or draft a message. \
Use reply_to_email instead when answering an existing message, so the reply threads properly."""
        user = ctx.deps.user
        account = _resolve_account(user, args.account)
        to, cc, bcc = _clean_recipients(args)

        return self._save_draft(
            account,
            to=to,
            subject=args.subject.strip(),
            body_text=args.body,
            cc=cc,
            bcc=bcc,
        )

    @tool(
        badge_icon="↩️",
        badge_label="Drafted a reply",
        badge_running_label="Drafting a reply",
    )
    def reply_to_email(
        self, ctx: RunContext[ToolDeps], args: ReplyToEmailParams
    ) -> str:
        """Draft a reply to an email and leave it in the user's Drafts folder for them to send. \
Recipients, subject, the quoted original and the threading headers are filled in from the \
message being answered — you only write what to say. Nothing is sent. \
Call read_email first when you need the content you are answering."""
        user = ctx.deps.user
        from workspace.mail.services.compose import build_reply

        message = reachable_message(user, args.uuid)
        if not message:
            raise ToolError("Email not found or access denied.")

        reply = build_reply(
            message,
            user,
            reply_all=args.reply_all,
            body=args.body,
        )
        if not reply.to:
            raise ToolError(
                "That message has no one to answer: it was sent from this "
                "account itself, to no one else. Use draft_email to write a "
                "new message."
            )

        return self._save_draft(
            reply.account,
            to=reply.to,
            subject=reply.subject,
            body_text=reply.body_text,
            cc=reply.cc,
            reply_message_id=reply.reply_message_id,
        )

    @tool(
        badge_icon="📤",
        badge_label="Sent an email",
        badge_running_label="Sending an email",
        badge_asked_label=gettext_lazy("Asked to send an email"),
        detail_key="subject",
    )
    def send_email(
        self, ctx: RunContext[ToolDeps], args: SendEmailParams
    ) -> str | ToolReturn:
        """Send an email immediately, in two steps. Call it first with the message and no \
confirmation_token: the user is shown exactly what would go out and asked to approve it. \
Once they agree, call it again passing back the token you were given — the message that gets \
sent is the one they saw, so the other arguments are ignored on that second call. \
Only use this when the user explicitly asks to send; draft_email is the right tool otherwise, \
and a sent email cannot be recalled."""
        user, bot, conversation_id, context = (
            ctx.deps.user,
            ctx.deps.bot,
            ctx.deps.conversation_id,
            ctx.deps.context,
        )
        profile = getattr(bot, "bot_profile", None)
        if not (profile and profile.can_send_email):
            raise ToolError(
                "This assistant is not allowed to send email. Use draft_email "
                "or reply_to_email instead: the message lands in the user's "
                "Drafts folder and they send it themselves."
            )

        token = args.confirmation_token.strip()
        if token:
            return self._send_confirmed(user, conversation_id, token)

        account = _resolve_account(user, args.account)
        to, cc, bcc = _clean_recipients(args)

        subject = args.subject.strip()
        body = args.body
        token = request_bound_confirmation(
            context,
            gettext("Send this email?"),
            action=SEND_ACTION,
            user=user,
            conversation_id=conversation_id,
            payload={
                "account_id": str(account.uuid),
                "to": to,
                "cc": cc,
                "bcc": bcc,
                "subject": subject,
                "body": body,
            },
            options=[
                gettext("Yes, send it"),
                gettext("No, keep it as a draft"),
                gettext("No, cancel"),
            ],
            preview=_send_preview(account, to, cc, bcc, subject, body),
        )
        return asked_first(
            json.dumps(
                {
                    "status": "awaiting confirmation",
                    "confirmation_token": token,
                    "from": account.email,
                    "to": to,
                    "cc": cc,
                    "bcc": bcc,
                    "subject": subject or "(no subject)",
                    "body": body,
                    "note": (
                        "Nothing has been sent. The user has been shown this "
                        "message; call send_email again with confirmation_token "
                        "only if they agree to send it."
                    ),
                },
                ensure_ascii=False,
            )
        )

    def _send_confirmed(self, user, conversation_id, token):
        """Send the message a confirmation round pinned to this token.

        The payload comes from the pin rather than from the model's
        arguments, so the second call can only put on the wire what the user
        was actually shown.
        """
        from workspace.mail.services.sending import deliver_email

        pending = consume_bound_confirmation(SEND_ACTION, user, conversation_id, token)
        if pending is None:
            raise ToolError(
                "That confirmation cannot be used: the user did not pick the "
                "option that approves it, or it expired or was already used. "
                "Nothing was sent. If they want it sent, call send_email again "
                "without a token to show them the message afresh."
            )

        account = _resolve_account(user, pending["account_id"])
        try:
            delivery = _run_remote(
                "send",
                deliver_email,
                account=account,
                to=pending["to"],
                subject=pending["subject"],
                body_text=pending["body"],
                cc=pending["cc"],
                # Bcc stays in the SMTP envelope: deliver_email is the one that
                # knows which of the two serializations carries the header.
                bcc=pending["bcc"],
            )
        except ToolError as error:
            if not error.retryable:
                raise
            # The token is spent: the same call would be refused, not retried.
            raise ToolError(
                f"{error.reason} To try again, call send_email without a token "
                "to show the user the message afresh."
            ) from None

        return json.dumps(
            {
                "status": "sent",
                "from": account.email,
                "to": pending["to"],
                "subject": pending["subject"] or "(no subject)",
                **(
                    {}
                    if delivery.archived
                    else {
                        "warning": (
                            "The email was sent but could not be copied to "
                            "the Sent folder."
                        )
                    }
                ),
            },
            ensure_ascii=False,
        )

    # -- triage -------------------------------------------------------------

    @tool(
        badge_icon="📁",
        badge_label="Listed folders",
        badge_running_label="Listing folders",
        concurrent=True,
    )
    def list_folders(
        self, ctx: RunContext[ToolDeps], args: ListMailAccountScopedParams
    ) -> str:
        """List the folders of a mail account, with their unread counts. \
Call this before move_email: folders belong to one account and their names vary \
between providers, so a folder name you guessed is a call that fails."""
        user = ctx.deps.user
        from workspace.mail.models import MailFolder

        account = _resolve_account(user, args.account)

        folders = (
            MailFolder.objects.filter(account=account, alias_of__isnull=True)
            .prefetch_related("aliases")
            .order_by("display_name")
        )
        if not folders:
            return f"{account.email} has no folders synced yet."
        return json.dumps(
            [
                {
                    "name": folder.display_name,
                    "type": folder.folder_type,
                    "messages": folder.message_count
                    + sum(a.message_count for a in folder.aliases.all()),
                    "unread": folder.unread_count
                    + sum(a.unread_count for a in folder.aliases.all()),
                }
                for folder in folders
            ],
            ensure_ascii=False,
        )

    @tool(
        badge_icon="🏷️",
        badge_label="Listed labels",
        badge_running_label="Listing labels",
        concurrent=True,
    )
    def list_labels(self, ctx: RunContext[ToolDeps]) -> str:
        """List the user's mail labels. Call this before label_email: labels are \
user-defined and shared by every mail account, so only a name returned here can be \
applied."""
        labels = user_labels(ctx.deps.user).order_by("position", "name")
        if not labels:
            return "No mail labels defined."
        return json.dumps(
            [{"name": label.name, "unread": label.unread_count} for label in labels],
            ensure_ascii=False,
        )

    @tool(
        badge_icon="📌",
        badge_label="Flagged an email",
        badge_running_label="Flagging an email",
        detail_key="action",
    )
    def mark_email(self, ctx: RunContext[ToolDeps], args: MarkEmailParams) -> str:
        """Mark an email as read, unread, starred or unstarred. \
Use it to help the user work through a backlog: star what needs an answer, \
mark read what they have decided to ignore."""
        user = ctx.deps.user
        from workspace.mail.services.triage import set_flag

        message = reachable_message(user, args.uuid)
        if not message:
            raise ToolError("Email not found or access denied.")

        synced = set_flag(message, args.action)
        subject = message.subject or "(no subject)"
        if not synced:
            return (
                f'"{subject}" is now {args.action} here, but the mail server '
                "did not take the change — it may be unreachable. The next "
                "sync will settle it."
            )
        return f'"{subject}" is now {args.action}.'

    @tool(
        badge_icon="📂",
        badge_label="Moved an email",
        badge_running_label="Moving an email",
        detail_key="folder",
    )
    def move_email(self, ctx: RunContext[ToolDeps], args: MoveEmailParams) -> str:
        """File an email into another folder of the same account. \
Call list_folders first to learn which folders exist and how they are named. \
To throw a message away, use delete_email instead."""
        user = ctx.deps.user
        message = reachable_message(user, args.uuid)
        if not message:
            raise ToolError("Email not found or access denied.")

        target = _resolve_folder(message.account, args.folder)
        return self._move(message, target)

    @tool(
        badge_icon="🗑️",
        badge_label="Trashed an email",
        badge_running_label="Trashing an email",
    )
    def delete_email(self, ctx: RunContext[ToolDeps], args: DeleteEmailParams) -> str:
        """Move an email to the trash. It leaves the inbox but stays recoverable, \
so the user can undo it from their mail app. Use this rather than move_email when \
the user wants a message gone."""
        user = ctx.deps.user
        from workspace.mail.models import MailFolder
        from workspace.mail.queries import special_folder

        message = reachable_message(user, args.uuid)
        if not message:
            raise ToolError("Email not found or access denied.")

        trash = special_folder(message.account, MailFolder.FolderType.TRASH)
        if not trash:
            # Never fall back to an IMAP delete: that expunges the message for
            # good, and nothing in this loop is worth an irreversible one.
            raise ToolError(
                f"{message.account.email} has no trash folder, so there is "
                "nowhere to put this message. Nothing was deleted."
            )
        return self._move(message, trash)

    def _move(self, message, target):
        """Move `message` to `target` and describe the outcome."""
        from workspace.mail.queries import canonical_folder_id
        from workspace.mail.services.triage import move_to_folder

        subject = message.subject or "(no subject)"
        if canonical_folder_id(message.folder) == target.pk:
            return f'"{subject}" is already in {target.display_name}.'

        _run_remote("move", move_to_folder, message, target)
        return f'"{subject}" moved to {target.display_name}.'

    @tool(
        badge_icon="🏷️",
        badge_label="Labelled an email",
        badge_running_label="Labelling an email",
        detail_key="label",
    )
    def label_email(self, ctx: RunContext[ToolDeps], args: LabelEmailParams) -> str:
        """Attach a label to an email, or take one off. Labels live in this workspace only, \
so this touches nothing on the mail server. Call list_labels first — only an existing \
label can be applied."""
        user = ctx.deps.user
        from workspace.mail.services.triage import set_label

        message = reachable_message(user, args.uuid)
        if not message:
            raise ToolError("Email not found or access denied.")

        name = args.label.strip()
        label = user_labels(user).filter(name__fiexact=name).first()
        if not label:
            raise ToolError(
                f'No label named "{name}". Call list_labels to see what exists.'
            )

        subject = message.subject or "(no subject)"
        attaching = args.action == "add"
        changed = set_label(message, label, attaching)
        if attaching:
            return (
                f'Labelled "{subject}" with {label.name}.'
                if changed
                else f'"{subject}" already carried the {label.name} label.'
            )
        return (
            f'Removed the {label.name} label from "{subject}".'
            if changed
            else f'"{subject}" did not carry the {label.name} label.'
        )
