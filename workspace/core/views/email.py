"""The admin's test mail."""

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.shortcuts import redirect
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
            f"Test email queued for {delivery.to_address}. Reload to see the outcome.",
        )
    else:
        messages.warning(request, f"Test email not sent: {delivery.error}")
    return redirect("admin:index")
