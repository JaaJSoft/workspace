from django.contrib import admin
from unfold.admin import ModelAdmin

from .models import EmailDelivery


@admin.register(EmailDelivery)
class EmailDeliveryAdmin(ModelAdmin):
    """The send record is written by the service alone: editing a row would
    rewrite the answer to "why did this person get this mail", and deleting one
    cancels a queued mail and frees a slot of the rate limits."""

    list_display = (
        "to_address",
        "feature",
        "subject",
        "status",
        "attempts",
        "created_at",
    )
    list_filter = ("status", "feature")
    list_select_related = ("user",)
    search_fields = ("to_address", "subject", "message_id", "user__username")
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
