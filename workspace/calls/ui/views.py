from django.contrib.auth.decorators import login_required
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.csrf import ensure_csrf_cookie

from workspace.users.services.settings import get_setting

from ..serializers import MESSAGE_MAX_LENGTH
from ..services.calls import call_of, with_people


@login_required
@ensure_csrf_cookie
def call_page(request, source_type, source_uuid):
    """The call of a conversation, in a tab of its own: whatever its owner
    opens in the others leaves it running."""
    call, _created = call_of(request.user, source_type, source_uuid)
    if call is None:
        raise Http404
    (call,) = with_people(request.user, [call])
    return render(
        request,
        "calls/ui/call.html",
        {
            "call": call,
            "message_max_length": MESSAGE_MAX_LENGTH,
            "sounds": get_setting(request.user, "calls", "sounds", default=True),
        },
    )
