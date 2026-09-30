"""Callbacks wired into the UNFOLD settings dict (see workspace/settings/admin.py).

Everything here runs inside an admin request: the environment label, the
sidebar badge counts, and the system-health cards on the admin index. Badge
callables must stay single COUNT queries - the sidebar renders on every admin
page.
"""

from datetime import timedelta

from django.conf import settings
from django.urls import reverse
from django.utils import timezone


def environment_callback(request):
    if settings.DEBUG:
        return ["Development", "info"]
    return ["Production", "danger"]


def _last_24h():
    return timezone.now() - timedelta(hours=24)


def mail_sync_error_count(request):
    from workspace.mail.services.imap_sync import accounts_with_sync_errors

    return accounts_with_sync_errors().count()


def external_calendar_error_count(request):
    from workspace.calendar.services.ics_sync import external_calendars_with_errors

    return external_calendars_with_errors().count()


def failed_ai_task_count(request):
    from workspace.ai.services.ai_task import failed_task_count

    return failed_task_count(_last_24h())


def processing_failure_count(request):
    from workspace.files.services.processing_failures import failure_count

    return failure_count()


def quarantined_file_count(request):
    from workspace.files.services.scanning.policy import blocked_scans_qs

    return blocked_scans_qs().count()


def scanner_error_count(request):
    from workspace.files.models import FileScan
    from workspace.files.services.scanning.policy import scan_enabled

    if not scan_enabled():
        return 0
    return FileScan.objects.filter(
        status=FileScan.Status.ERROR, scanned_at__gte=_last_24h()
    ).count()


def failed_import_job_count(request):
    from workspace.imports.services.jobs import failed_job_count

    return failed_job_count(_last_24h())


def failed_email_count(request):
    from workspace.core.models import EmailDelivery

    return EmailDelivery.objects.filter(
        status=EmailDelivery.Status.FAILED, created_at__gte=_last_24h()
    ).count()


# Sidebar badge wrappers: unfold renders any non-empty badge value - a count
# of 0 would show as a red "0" pill - while None hides the badge entirely.


def mail_sync_error_badge(request):
    return mail_sync_error_count(request) or None


def external_calendar_error_badge(request):
    return external_calendar_error_count(request) or None


def failed_ai_task_badge(request):
    return failed_ai_task_count(request) or None


def processing_failure_badge(request):
    return processing_failure_count(request) or None


def quarantined_file_badge(request):
    return quarantined_file_count(request) or None


def failed_import_job_badge(request):
    return failed_import_job_count(request) or None


def failed_email_badge(request):
    return failed_email_count(request) or None


# Probing the daemon is a network call, so it runs only on the admin index -
# never from a badge, which renders on every admin page - and its result is
# cached. A dead daemon therefore costs one short-timeout probe a minute
# rather than a stall on every page load.
_SCANNER_HEALTH_CACHE_KEY = "files:scanner:health"
_SCANNER_HEALTH_TTL = 60


def scanner_health_card(request):
    """A health card for the malware scanner, or None when scanning is off."""
    from django.core.cache import cache

    from workspace.files.services.scanning.policy import scan_enabled
    from workspace.files.services.scanning.registry import get_scanner

    if not scan_enabled():
        return None

    cached = cache.get(_SCANNER_HEALTH_CACHE_KEY)
    if cached is None:
        scanner = get_scanner()
        if scanner is None:
            cached = {"reachable": False, "label": "not configured"}
        else:
            health = scanner.health()
            cached = {
                "reachable": health.reachable,
                "label": health.version or health.error or "unreachable",
            }
        cache.set(_SCANNER_HEALTH_CACHE_KEY, cached, _SCANNER_HEALTH_TTL)

    return {
        "title": "Malware scanner",
        "icon": "shield",
        "description": "antivirus daemon reachability",
        "value": cached["label"],
        "url": reverse("admin:files_filescan_changelist"),
        "tone": "success" if cached["reachable"] else "danger",
    }


# Checking the weights hashes them the first time a process looks, so the
# answer is cached like the scanner's.
_FACE_BACKEND_HEALTH_CACHE_KEY = "photos:faces:backend:health"
_FACE_BACKEND_HEALTH_TTL = 60


def face_backend_health_card(request):
    """A health card for face detection, or None when the instance has it off."""
    from django.core.cache import cache

    from workspace.photos.services.detection.registry import get_face_backend
    from workspace.photos.services.face_preferences import faces_available

    if not faces_available():
        return None

    cached = cache.get(_FACE_BACKEND_HEALTH_CACHE_KEY)
    if cached is None:
        health = get_face_backend().health()
        cached = {"ok": health.ok, "label": health.detail or "unavailable"}
        cache.set(_FACE_BACKEND_HEALTH_CACHE_KEY, cached, _FACE_BACKEND_HEALTH_TTL)

    return {
        "title": "Face detection",
        "icon": "face",
        "description": "photos face backend and its weights",
        "value": cached["label"],
        "url": reverse("admin:photos_faceanalysis_changelist"),
        "tone": "success" if cached["ok"] else "danger",
    }


_EMBEDDING_BACKEND_HEALTH_CACHE_KEY = "photos:embeddings:backend:health"


def embedding_backend_health_card(request):
    """A health card for photo embeddings, or None when the instance has
    them off."""
    from django.core.cache import cache

    from workspace.photos.services.embedding.registry import (
        embeddings_available,
        get_embedding_backend,
    )

    if not embeddings_available():
        return None

    cached = cache.get(_EMBEDDING_BACKEND_HEALTH_CACHE_KEY)
    if cached is None:
        health = get_embedding_backend().health()
        cached = {"ok": health.ok, "label": health.detail or "unavailable"}
        cache.set(_EMBEDDING_BACKEND_HEALTH_CACHE_KEY, cached, _FACE_BACKEND_HEALTH_TTL)

    return {
        "title": "Photo search",
        "icon": "image_search",
        "description": "photos embedding backend, for similar photos and search",
        "value": cached["label"],
        "url": reverse("admin:photos_photoembedding_changelist"),
        "tone": "success" if cached["ok"] else "danger",
    }


_SENSITIVE_BACKEND_HEALTH_CACHE_KEY = "photos:sensitive:backend:health"


def sensitive_backend_health_card(request):
    """A health card for sensitive-photo detection, or None when the
    instance has it off."""
    from django.core.cache import cache

    from workspace.photos.services.sensitivity.registry import (
        detection_available,
        get_sensitive_backend,
    )

    if not detection_available():
        return None

    cached = cache.get(_SENSITIVE_BACKEND_HEALTH_CACHE_KEY)
    if cached is None:
        health = get_sensitive_backend().health()
        cached = {"ok": health.ok, "label": health.detail or "unavailable"}
        cache.set(_SENSITIVE_BACKEND_HEALTH_CACHE_KEY, cached, _FACE_BACKEND_HEALTH_TTL)

    return {
        "title": "Sensitive photos",
        "icon": "visibility_off",
        "description": "photos sensitive-content detector and its weights",
        "value": cached["label"],
        "url": reverse("admin:files_processingfailure_changelist")
        + "?processor=sensitive",
        "tone": "success" if cached["ok"] else "danger",
    }


def dashboard_callback(request, context):
    from workspace.files.services.scanning.policy import blocked_statuses

    cards = [
        {
            "title": "Mail sync errors",
            "icon": "alternate_email",
            "description": "active accounts whose last sync failed",
            "value": mail_sync_error_count(request),
            "url": reverse("admin:mail_mailaccount_changelist")
            + "?sync=error&is_active__exact=1",
        },
        {
            "title": "Calendar sync errors",
            "icon": "cloud_sync",
            "description": "external calendars whose last sync failed",
            "value": external_calendar_error_count(request),
            "url": reverse("admin:calendar_externalcalendar_changelist")
            + "?sync=error&is_active__exact=1",
        },
        {
            "title": "Failed AI tasks",
            "icon": "neurology",
            "description": "failed in the last 24 hours",
            "value": failed_ai_task_count(request),
            "url": reverse("admin:ai_aitask_changelist") + "?status__exact=failed",
        },
        {
            "title": "Processing failures",
            "icon": "broken_image",
            "description": "files a processor (thumbnail, scan, metadata...) failed on",
            "value": processing_failure_count(request),
            "url": reverse("admin:files_processingfailure_changelist"),
        },
        {
            "title": "Quarantined files",
            "icon": "shield_lock",
            "description": "files the malware policy currently blocks",
            "value": quarantined_file_count(request),
            # The changelist has to list exactly what the count counted: under
            # FILES_MALWARE_ON_ERROR=closed a hard-coded status__exact=infected
            # hides the error rows the number includes.
            "url": reverse("admin:files_filescan_changelist")
            + f"?status__in={','.join(sorted(blocked_statuses()))}",
        },
        {
            "title": "Scanner errors",
            "icon": "gpp_maybe",
            "description": "files that could not be scanned in the last 24 hours",
            "value": scanner_error_count(request),
            "url": reverse("admin:files_filescan_changelist") + "?status__exact=error",
        },
        {
            "title": "Failed emails",
            "icon": "outgoing_mail",
            "description": "instance mail that failed in the last 24 hours",
            "value": failed_email_count(request),
            "url": reverse("admin:core_emaildelivery_changelist")
            + "?status__exact=failed",
        },
        {
            "title": "Failed imports",
            "icon": "cloud_download",
            "description": "jobs failed in the last 24 hours",
            "value": failed_import_job_count(request),
            "url": reverse("admin:imports_importjob_changelist")
            + "?status__exact=failed",
        },
    ]
    for card in cards:
        card["tone"] = "danger" if card["value"] else "success"
    health = scanner_health_card(request)
    if health is not None:
        cards.append(health)
    face_health = face_backend_health_card(request)
    if face_health is not None:
        cards.append(face_health)
    embedding_health = embedding_backend_health_card(request)
    if embedding_health is not None:
        cards.append(embedding_health)
    sensitive_health = sensitive_backend_health_card(request)
    if sensitive_health is not None:
        cards.append(sensitive_health)
    context["health_cards"] = cards
    context["email_panel"] = email_panel(request)
    return context


ADMIN_TEST_FEATURE = "admin_test"


def test_email_unavailable_reason(user):
    from workspace.core.services.email import email_unavailable_reason

    reason = email_unavailable_reason()
    if reason is None and not user.email:
        reason = "Your account has no email address to send the test to."
    return reason


def send_test_email(user):
    """Mail ``user`` through the normal path, so the dashboard can show how a
    real mail fares. Returns the ``EmailDelivery``."""
    from workspace.common.task_priority import INTERACTIVE_PRIORITY
    from workspace.core.services.email import send_email

    return send_email(
        user.email,
        "core/email/admin_test",
        feature=ADMIN_TEST_FEATURE,
        user=user,
        context={"requested_by": user},
        priority=INTERACTIVE_PRIORITY,
    )


def email_panel(request):
    """What the "send a test email" panel shows: whether the instance can
    send, and how the administrator's latest test went."""
    from workspace.core.models import EmailDelivery

    unavailable = test_email_unavailable_reason(request.user)
    last_test = (
        EmailDelivery.objects.filter(feature=ADMIN_TEST_FEATURE, user=request.user)
        .only("to_address", "status", "error", "created_at", "sent_at", "attempts")
        .first()
    )
    return {
        "enabled": settings.EMAIL_ENABLED,
        "from_email": settings.DEFAULT_FROM_EMAIL,
        "unavailable": unavailable,
        "last_test": last_test,
        "deliveries_url": reverse("admin:core_emaildelivery_changelist"),
    }
