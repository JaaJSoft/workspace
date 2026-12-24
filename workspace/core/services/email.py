"""Mail the instance sends on its own behalf, from its own address.

The bottom layer only: render, record, deliver. A module that tells a user
something calls ``notify()`` and does not know mail exists; which notifications
are mailed, when, and how to stop them belongs to the notifications module. A
feature calls ``send_email`` itself when a notification cannot do the job,
because the reader has no account or cannot sign in: a password reset, an
invitation, a link shared with someone outside.

Never the user's own mail - that goes out through their account in the mail
module, and nothing here touches a ``MailAccount``. This is the single path
for everything else: no other code opens an SMTP connection
(core.tests.test_email_boundary fails on one).

``send_email`` renders the mail, records it, and hands delivery to a Celery
task; it never talks to the relay. With sending disabled it is a logged no-op
that returns ``None``, so callers need no guard of their own - though a
control that would send should ask ``email_unavailable_reason`` first and
show the reason instead of offering a button that does nothing.
"""

import logging
import smtplib
from contextlib import contextmanager
from datetime import timedelta
from email.utils import make_msgid, parseaddr

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMultiAlternatives
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import F
from django.template import Context
from django.template.loader import get_template, render_to_string
from django.utils import timezone, translation
from django.utils.translation import gettext

from workspace.common.logging import scrub
from workspace.common.task_priority import NORMAL_PRIORITY

from ..models import EmailDelivery

logger = logging.getLogger(__name__)

_RATE_WINDOW = timedelta(hours=1)

# Delivery retries: 1, 2, 4, 8 then 16 minutes, about half an hour in all -
# long enough to ride out a relay restart, short enough that a password reset
# arriving later than that is no longer worth sending.
MAX_DELIVERY_ATTEMPTS = 6
_RETRY_BASE_SECONDS = 60

# Far past the last retry: a mail still queued by then has lost its task.
_ABANDONED_AFTER = timedelta(days=1)


def normalize_address(address):
    return str(address).strip().lower()


def email_unavailable_reason():
    """Why the instance cannot send mail, or ``None`` if it can.

    Meant for the UI: a feature that would send disables its control and
    shows this instead of queueing a mail that goes nowhere.
    """
    if not settings.EMAIL_ENABLED:
        return gettext("Outgoing email is not configured on this instance.")
    return None


def send_email(
    to,
    template,
    *,
    feature,
    context=None,
    user=None,
    priority=NORMAL_PRIORITY,
):
    """Render ``template`` for ``to`` and queue its delivery.

    ``template`` names three files: ``<template>.subject.txt``,
    ``<template>.txt`` and ``<template>.html``; the last two usually extend
    ``core/email/base.txt`` and ``core/email/base.html``. ``feature`` says on
    whose behalf the mail goes out, for the send record. ``user`` is the
    account it is for, if any: the mail is written in their language and time
    zone.

    Returns the ``EmailDelivery`` - queued, or already rate limited - or
    ``None`` when sending is disabled. Raises ``ValueError`` on an address
    that is not one.
    """
    reason = email_unavailable_reason()
    if reason is not None:
        logger.info("Email %s to %s not sent: %s", scrub(feature), scrub(to), reason)
        return None

    address = normalize_address(to)
    try:
        validate_email(address)
    except ValidationError as exc:
        raise ValueError(f"Not an email address: {to!r}") from exc

    subject, text, html = render_email(template, context or {}, user=user)
    delivery = EmailDelivery(
        to_address=address,
        user=user,
        feature=feature,
        template=template,
        subject=subject[:255],
    )

    limit = _exceeded_rate_limit(address)
    if limit is not None:
        delivery.status = EmailDelivery.Status.RATE_LIMITED
        delivery.error = limit
        delivery.save()
        logger.warning(
            "Email %s to %s rate limited: %s", scrub(feature), scrub(address), limit
        )
        return delivery

    delivery.message_id = make_msgid(domain=_sender_domain())
    delivery.save()

    headers = {
        "Message-ID": delivery.message_id,
        # RFC 3834: nothing here is a human reply, so out-of-office robots
        # must not answer it.
        "Auto-Submitted": "auto-generated",
        "X-Auto-Response-Suppress": "All",
    }

    content = {"subject": subject, "text": text, "html": html, "headers": headers}
    transaction.on_commit(lambda: _enqueue(delivery, content, priority))
    return delivery


def _enqueue(delivery, content, priority):
    """Queue the delivery task, or fail the mail when the broker refuses it.

    The caller's own work is committed by now, so an unreachable broker is
    not raised at them; ``delivery`` is updated too, for a caller that looks.
    """
    from ..tasks import deliver_email

    try:
        deliver_email.apply_async(
            args=[str(delivery.uuid)], kwargs=content, priority=priority
        )
    except Exception as exc:
        logger.exception("Email %s could not be queued", delivery.uuid)
        delivery.status = EmailDelivery.Status.FAILED
        delivery.error = f"Could not be queued: {_describe(exc)}"
        _settle(delivery, delivery.status, delivery.error)


def render_email(template, context, *, user=None):
    """The subject, text body and HTML body of ``template``, in the
    recipient's language and time zone."""
    context = {
        "site_name": _site_name(),
        "base_url": settings.EMAIL_BASE_URL,
        **context,
    }
    with _recipient_locale(user):
        subject = _render_plain(f"{template}.subject.txt", context)
        text = _render_plain(f"{template}.txt", context)
        html = render_to_string(f"{template}.html", context)
    # A subject is a header: a newline there is a header injection, and
    # Django refuses the whole message over it.
    subject = " ".join(subject.split())
    return subject, text.strip() + "\n", html


def deliver(delivery_id, *, subject, text, html, headers, final_attempt):
    """Hand one queued mail to the relay. Called by the delivery task only.

    Returns ``True`` when the task should retry: the failure was transient
    and attempts remain. Everything else is settled on the record.
    """
    delivery = EmailDelivery.objects.filter(uuid=delivery_id).first()
    if delivery is None or delivery.status != EmailDelivery.Status.QUEUED:
        # Already settled: a duplicate delivery of the task.
        return False

    # Sending may have been turned off since the mail was queued, or be off in
    # this worker's own environment.
    reason = email_unavailable_reason()
    if reason is not None:
        _fail(delivery, reason)
        return False

    EmailDelivery.objects.filter(uuid=delivery.uuid).update(attempts=F("attempts") + 1)
    message = EmailMultiAlternatives(
        subject=subject,
        body=text,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[delivery.to_address],
        reply_to=settings.EMAIL_REPLY_TO or None,
        headers=headers,
    )
    message.attach_alternative(html, "text/html")

    try:
        sent = message.send(fail_silently=False)
    except Exception as exc:
        error = _describe(exc)
        if _is_transient(exc) and not final_attempt:
            EmailDelivery.objects.filter(uuid=delivery.uuid).update(
                error=error, updated_at=timezone.now()
            )
            logger.warning(
                "Email %s to %s failed, will retry: %s",
                delivery.uuid,
                scrub(delivery.to_address),
                scrub(error),
            )
            return True
        _fail(delivery, error)
        return False

    if not sent:
        _fail(delivery, "The email backend sent nothing")
        return False

    EmailDelivery.objects.filter(uuid=delivery.uuid).update(
        status=EmailDelivery.Status.SENT,
        sent_at=timezone.now(),
        error="",
        updated_at=timezone.now(),
    )
    logger.info("Email %s sent to %s", delivery.uuid, scrub(delivery.to_address))
    return False


def retry_delay(retries):
    """Seconds before the next delivery attempt, after ``retries`` retries."""
    return _RETRY_BASE_SECONDS * 2**retries


def purge_deliveries(older_than):
    """Delete send records created before ``older_than``; returns the count."""
    deleted, _ = EmailDelivery.objects.filter(created_at__lt=older_than).delete()
    return deleted


def fail_abandoned_deliveries():
    """Settle the mails whose task was lost (a worker killed mid-delivery, a
    broker emptied), which would read "queued" forever; returns the count.

    They are not sent again: the body is not kept, and the relay may have
    accepted the mail before the worker died.
    """
    return EmailDelivery.objects.filter(
        status=EmailDelivery.Status.QUEUED,
        created_at__lt=timezone.now() - _ABANDONED_AFTER,
    ).update(
        status=EmailDelivery.Status.FAILED,
        error="Delivery was interrupted, the mail may or may not have been sent",
        updated_at=timezone.now(),
    )


def _exceeded_rate_limit(address):
    """The limit a new mail to ``address`` would break, or ``None``.

    Counted on the send records, so every worker and web process shares the
    same view; a mail the limit refused does not count against it. Two sends
    racing each other may both pass the last free slot: the limits are there
    to cap a runaway loop, not to be exact.
    """
    recent = EmailDelivery.objects.filter(
        created_at__gte=timezone.now() - _RATE_WINDOW
    ).exclude(status=EmailDelivery.Status.RATE_LIMITED)
    per_recipient = settings.EMAIL_RATE_LIMIT_PER_RECIPIENT
    if recent.filter(to_address=address).count() >= per_recipient:
        return f"Per-recipient limit reached ({per_recipient} per hour)"
    global_limit = settings.EMAIL_RATE_LIMIT_GLOBAL
    if recent.count() >= global_limit:
        return f"Instance limit reached ({global_limit} per hour)"
    return None


def _render_plain(name, context):
    # Text parts and subjects are not HTML: autoescaping would put &amp; and
    # &#x27; in front of the reader.
    return get_template(name).template.render(Context(context, autoescape=False))


@contextmanager
def _recipient_locale(user):
    """Render in the recipient's language and time zone, the instance's own
    for an address without an account."""
    from workspace.users.services.settings import get_user_language, get_user_timezone

    if user is None:
        language, zone = settings.LANGUAGE_CODE, timezone.get_default_timezone()
    else:
        language, zone = get_user_language(user), get_user_timezone(user)
    with translation.override(language), timezone.override(zone):
        yield


def _sender_domain():
    address = parseaddr(settings.DEFAULT_FROM_EMAIL)[1]
    return address.rpartition("@")[2] or "localhost"


def _site_name():
    return parseaddr(settings.DEFAULT_FROM_EMAIL)[0] or "Workspace"


def _fail(delivery, error):
    _settle(delivery, EmailDelivery.Status.FAILED, error)
    logger.error(
        "Email %s to %s failed: %s",
        delivery.uuid,
        scrub(delivery.to_address),
        scrub(error),
    )


def _settle(delivery, status, error):
    EmailDelivery.objects.filter(uuid=delivery.uuid).update(
        status=status, error=error[:2000], updated_at=timezone.now()
    )


def _describe(exc):
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        codes = ", ".join(
            f"{code} {_decode(message)}" for code, message in exc.recipients.values()
        )
        return f"Recipient refused: {codes}"
    if isinstance(exc, smtplib.SMTPResponseException):
        return f"{type(exc).__name__}: {exc.smtp_code} {_decode(exc.smtp_error)}"
    return f"{type(exc).__name__}: {exc}"


def _decode(message):
    if isinstance(message, bytes):
        return message.decode("utf-8", "replace")
    return str(message)


def _is_transient(exc):
    """Whether retrying the same mail later can succeed.

    SMTP says so itself: a 4xx reply is "try again", a 5xx one is final. A
    network error (refused, timeout, TLS) is taken as transient, since a relay
    being restarted looks exactly like that.
    """
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        return any(code < 500 for code, _ in exc.recipients.values())
    if isinstance(exc, smtplib.SMTPResponseException):
        return exc.smtp_code < 500
    # Every other SMTPException is an OSError too.
    return isinstance(exc, OSError)
