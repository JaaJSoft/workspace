from django.contrib.auth.decorators import login_required
from django.http import HttpResponseBadRequest
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie

from workspace.common.prefetch import prefetchable
from workspace.mail.queries import user_accounts
from workspace.mail.serializers import MailAccountSerializer, OAuthProviderSerializer
from workspace.mail.services.ai_settings import (
    MAIL_AI_FEATURES,
    is_mail_ai_feature_enabled,
)
from workspace.mail.services.notifications import (
    resolve_notify_burst,
    resolve_notify_mode,
)
from workspace.mail.services.oauth2 import get_available_providers
from workspace.mail.services.rules.choices import condition_fields
from workspace.mail.services.search_query import OPERATORS
from workspace.mail.services.triage import ARCHIVE_REFUSED_FROM, SPAM_REFUSED_FROM
from workspace.people.queries import person_with_email, user_persons
from workspace.users.queries import active_user_with_email
from workspace.users.services.settings import get_setting


@prefetchable
@login_required
@ensure_csrf_cookie
def index(request):
    accounts = user_accounts(request.user).filter(is_active=True)
    preferences = get_setting(request.user, "mail", "preferences", default={})

    return render(
        request,
        "mail/ui/index.html",
        {
            "accounts": MailAccountSerializer(accounts, many=True).data,
            "oauth_providers": OAuthProviderSerializer(
                get_available_providers(), many=True
            ).data,
            "mail_ai_features": {
                f: is_mail_ai_feature_enabled(request.user, f) for f in MAIL_AI_FEATURES
            },
            "notify_mode": resolve_notify_mode(request.user),
            "notify_max_burst": resolve_notify_burst(request.user),
            "mail_prefs": preferences if isinstance(preferences, dict) else {},
            "labels_collapsed": get_setting(
                request.user, "mail", "labels_collapsed", default=False
            )
            is True,
            "rule_condition_fields": condition_fields(),
            "search_operators": list(OPERATORS),
            "filing_rules": {
                "archive_refused_from": list(ARCHIVE_REFUSED_FROM),
                "spam_refused_from": list(SPAM_REFUSED_FROM),
            },
        },
    )


@login_required
def contact_card(request):
    """The hover card of an address in a message header.

    Shows the address book's person for it when there is one, and offers to
    add it otherwise - linked to the workspace account that carries it, if any.
    """
    email = request.GET.get("email", "").strip()[:254]
    if not email:
        return HttpResponseBadRequest()
    name = request.GET.get("name", "").strip()[:255]
    person = person_with_email(user_persons(request.user), email)
    account = None
    if person is None or person.linked_user_id is None:
        account = active_user_with_email(email)
    return render(
        request,
        "mail/ui/partials/contact_card.html",
        {"email": email, "name": name, "person": person, "account": account},
    )
