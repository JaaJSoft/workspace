"""The admin's test mail."""

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.shortcuts import redirect
from django.utils.translation import gettext
from django.views.decorators.http import require_POST

from workspace.core.services import admin_dashboard
from workspace.core.services.admin_dashboard import test_email_unavailable_reason


@staff_member_required
@require_POST
def send_test_email(request):
    """Send the administrator a test mail; the admin index shows how it went."""
    reason = test_email_unavailable_reason(request.user)
    if reason is not None:
        messages.error(request, reason)
        return redirect("admin:index")

    delivery = admin_dashboard.send_test_email(request.user)
    if delivery.status == delivery.Status.QUEUED:
        messages.success(
            request,
            gettext("Test email queued for %(address)s. Reload to see the outcome.")
            % {"address": delivery.to_address},
        )
    else:
        messages.warning(
            request,
            gettext("Test email not sent: %(reason)s") % {"reason": delivery.error},
        )
    return redirect("admin:index")
