from datetime import date as date_type
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth.views import LoginView, LogoutView
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import ngettext, pgettext_lazy

from workspace.common.prefetch import prefetchable
from workspace.common.services.image import SOURCE_TYPES
from workspace.core.services.activity import (
    allowed_activity_sources,
    annotate_time_ago,
    get_daily_counts,
    get_recent_events,
    get_sources,
    get_usage_stats,
    get_visible_usage_stats,
)
from workspace.users.banner_palettes import BANNER_PALETTES, gradient_from_palette_value
from workspace.users.forms import SignInForm
from workspace.users.services import avatar as avatar_service
from workspace.users.services import presence as presence_service
from workspace.users.services.settings import get_module_settings

ACTIVITY_LIMIT = 10

# Django's own "M" format abbreviates June and July to "Jui" and "Jul" in French.
MONTH_ABBREVIATIONS = (
    pgettext_lazy("abbreviated month", "Jan"),
    pgettext_lazy("abbreviated month", "Feb"),
    pgettext_lazy("abbreviated month", "Mar"),
    pgettext_lazy("abbreviated month", "Apr"),
    pgettext_lazy("abbreviated month", "May"),
    pgettext_lazy("abbreviated month", "Jun"),
    pgettext_lazy("abbreviated month", "Jul"),
    pgettext_lazy("abbreviated month", "Aug"),
    pgettext_lazy("abbreviated month", "Sep"),
    pgettext_lazy("abbreviated month", "Oct"),
    pgettext_lazy("abbreviated month", "Nov"),
    pgettext_lazy("abbreviated month", "Dec"),
)


class WorkspaceLogoutView(LogoutView):
    """Sign out, and have the browser drop what it kept of the session.

    Its HTTP cache holds the pages, lists and files of the user leaving,
    stored ``private`` for them alone, and its back-forward cache their last
    pages: on a shared computer the next person would page back into them.
    ``Clear-Site-Data: "cache"`` drops both, on a secure origin. The pages
    the service worker kept go with the sign out too (``sw.js``).
    """

    def post(self, request, *args, **kwargs):
        response = super().post(request, *args, **kwargs)
        response["Clear-Site-Data"] = '"cache"'
        return response


class WorkspaceLoginView(LoginView):
    """Login view that also exposes the OIDC flag to the template.

    Read at request time (not frozen at urls-import) so tests can toggle it with
    override_settings.
    """

    template_name = "users/ui/auth/login.html"
    authentication_form = SignInForm

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["oidc_enabled"] = settings.OIDC_ENABLED
        ctx["oidc_provider_name"] = settings.OIDC_PROVIDER_NAME
        return ctx


def _build_heatmap_data(user_id, viewer_id=None, allowed_sources=None):
    """Build contribution heatmap grid data for the last 12 months."""
    today = timezone.localdate()
    # Go back ~12 months (52 weeks)
    # Start from the Monday of the week 51 weeks ago
    start = today - timedelta(days=today.weekday()) - timedelta(weeks=51)
    date_from = start
    date_to = today

    counts = get_daily_counts(
        user_id,
        date_from,
        date_to,
        viewer_id=viewer_id,
        allowed_sources=allowed_sources,
    )

    # Compute quantile thresholds from non-zero values
    nonzero = sorted(v for v in counts.values() if v > 0)
    if nonzero:
        q1 = nonzero[len(nonzero) // 4] if len(nonzero) >= 4 else 1
        q2 = nonzero[len(nonzero) // 2] if len(nonzero) >= 2 else q1 + 1
        q3 = nonzero[3 * len(nonzero) // 4] if len(nonzero) >= 4 else q2 + 1
    else:
        q1, q2, q3 = 1, 2, 3

    def level(count):
        if count == 0:
            return 0
        if count <= q1:
            return 1
        if count <= q2:
            return 2
        if count <= q3:
            return 3
        return 4

    # Build weeks (columns), each week has 7 days (rows: Mon=0 ... Sun=6)
    weeks = []
    current = start
    week = []
    while current <= date_to:
        c = counts.get(current, 0)
        week.append(
            {
                "date": current.isoformat(),
                "count": c,
                "level": level(c),
                "label": ngettext(
                    "%(count)s contribution on %(date)s",
                    "%(count)s contributions on %(date)s",
                    c,
                )
                % {"count": c, "date": date_format(current)},
            }
        )
        if len(week) == 7:
            weeks.append(week)
            week = []
        current += timedelta(days=1)
    if week:
        weeks.append(week)

    # Month labels: label only the first week that contains a new month
    month_labels = []
    last_labeled_month = None
    for w in weeks:
        label = ""
        for day in w:
            d = date_type.fromisoformat(day["date"])
            if d.day <= 7 and d.month != last_labeled_month:
                label = MONTH_ABBREVIATIONS[d.month - 1]
                last_labeled_month = d.month
                break
        month_labels.append(label)

    total_contributions = sum(counts.values())

    return {
        "weeks": weeks,
        "month_labels": month_labels,
        "total_contributions": total_contributions,
    }


def _get_profile_activity_context(
    username, user_id, viewer=None, viewer_id=None, source=None, offset=0, search=None
):
    """Build activity feed context for the profile page.

    ``viewer`` is the requesting user; module visibility (preview modules
    hidden from non-staff) follows them, not the profile owner.
    """
    events = get_recent_events(
        user_id=user_id,
        viewer_id=viewer_id,
        source=source,
        search=search,
        limit=ACTIVITY_LIMIT + 1,
        offset=offset,
        visible_to=viewer,
    )

    has_more = len(events) > ACTIVITY_LIMIT
    events = events[:ACTIVITY_LIMIT]
    annotate_time_ago(events)

    return {
        "activity_events": events,
        "activity_sources": get_sources(viewer),
        "activity_source": source,
        "activity_search": search or "",
        "activity_has_more": has_more,
        "activity_next_offset": offset + ACTIVITY_LIMIT,
        "activity_prefix": "profile-activity",
        "activity_base_url": reverse(
            "users_ui:profile_activity_feed", kwargs={"username": username}
        ),
    }


@prefetchable
@login_required
def profile_view(request, username=None):
    if username is None:
        profile_user = request.user
    else:
        try:
            profile_user = User.objects.get(
                username=username, is_active=True, bot_profile__isnull=True
            )
        except User.DoesNotExist:
            raise Http404 from None

    is_own_profile = profile_user == request.user
    user_id = profile_user.id
    viewer_id = None if is_own_profile else request.user.id

    stats = get_visible_usage_stats(
        user_id, viewer_id=viewer_id, visible_to=request.user
    )
    heatmap = _build_heatmap_data(
        user_id,
        viewer_id=viewer_id,
        allowed_sources=allowed_activity_sources(request.user),
    )

    # Profile fields - single query for all three keys instead of one per get_setting
    profile_settings = get_module_settings(profile_user, "profile")
    profile_bio = profile_settings.get("bio")
    profile_role = profile_settings.get("role")
    banner_gradient = gradient_from_palette_value(
        profile_settings.get("banner_palette")
    )

    context = {
        "profile_user": profile_user,
        "is_own_profile": is_own_profile,
        "last_seen": presence_service.get_last_seen(user_id),
        "activity_stats": stats,
        "heatmap": heatmap,
        "profile_bio": profile_bio,
        "profile_role": profile_role,
        "banner_gradient": banner_gradient,
        # Activity feed shell only - the feed itself loads asynchronously (see
        # profile_activity_feed) so the initial render skips the per-provider
        # fan-out. get_sources() is in-memory, so this adds no DB cost.
        "activity_sources": get_sources(request.user),
    }
    return render(request, "users/ui/profile.html", context)


@login_required
def profile_activity_feed(request, username):
    """Activity feed partial for Alpine AJAX load-more on profile page."""
    try:
        profile_user = User.objects.get(
            username=username, is_active=True, bot_profile__isnull=True
        )
    except User.DoesNotExist:
        raise Http404 from None

    is_own_profile = profile_user == request.user
    viewer_id = None if is_own_profile else request.user.id

    source = request.GET.get("source")
    search = request.GET.get("q", "").strip() or None
    try:
        offset = int(request.GET.get("offset", 0))
    except TypeError, ValueError:
        offset = 0

    activity_ctx = _get_profile_activity_context(
        username,
        profile_user.id,
        viewer=request.user,
        viewer_id=viewer_id,
        source=source,
        offset=offset,
        search=search,
    )
    activity_ctx["profile_user"] = profile_user

    append = offset > 0
    if request.headers.get("X-Alpine-Request"):
        template = (
            "core/partials/activity_page.html"
            if append
            else "core/partials/activity_feed.html"
        )
        return render(request, template, activity_ctx)

    return redirect("users_ui:profile_by_username", username=username)


@prefetchable
@login_required
def settings_view(request):
    from django.conf import settings as django_settings

    from workspace.files.services.quota import (
        effective_quota,
        personal_usage,
        usage_percent,
    )
    from workspace.users.services.oidc import is_oidc_managed

    profile_settings = get_module_settings(request.user, "profile")
    storage_usage = personal_usage(request.user.pk)
    storage_quota = effective_quota(request.user.pk)
    return render(
        request,
        "users/ui/settings.html",
        {
            "has_avatar": avatar_service.has_avatar(request.user),
            "avatar_types": SOURCE_TYPES,
            "usage_stats": get_usage_stats(request.user.id),
            "storage_usage": storage_usage,
            "storage_quota": storage_quota,
            "storage_percent": usage_percent(storage_usage, storage_quota),
            "profile_bio": profile_settings.get("bio") or "",
            "profile_role": profile_settings.get("role") or "",
            "banner_palette": profile_settings.get("banner_palette"),
            "banner_palettes": BANNER_PALETTES,
            "oidc_managed": is_oidc_managed(request.user),
            "oidc_provider_name": django_settings.OIDC_PROVIDER_NAME,
        },
    )


@login_required
def user_card_view(request, user_id):
    try:
        card_user = User.objects.get(pk=user_id, is_active=True)
    except User.DoesNotExist:
        raise Http404 from None
    card_status = presence_service.get_status(card_user.id)
    ctx = {
        "card_user": card_user,
        "card_user_status": card_status,
    }
    if card_status != "online":
        ctx["card_user_last_seen"] = presence_service.get_last_seen(card_user.id)
    return render(request, "users/ui/partials/user_card.html", ctx)
