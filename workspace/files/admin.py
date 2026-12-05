from collections import Counter

from django import forms
from django.contrib import admin, messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.defaultfilters import filesizeformat
from django.urls import reverse
from unfold.admin import ModelAdmin, StackedInline
from unfold.contrib.filters.admin import RangeDateTimeFilter
from unfold.decorators import action as unfold_action
from unfold.decorators import display
from unfold.enums import ActionVariant
from unfold.forms import ActionForm, BaseDialogForm
from unfold.widgets import UnfoldAdminTextInputWidget

from .models import (
    File,
    FileComment,
    FileFavorite,
    FileScan,
    FileShare,
    GroupStorageQuota,
    PinnedFolder,
    ProcessingFailure,
    UserStorageQuota,
)
from .services.hard_delete import delete_for_good, delete_for_good_in_batches
from .services.processing_failures import retry_failures
from .services.quota import (
    group_usage,
    group_usage_subquery,
    personal_usage,
    personal_usage_subquery,
)
from .services.scanning.policy import blocked_statuses, override_applies


@admin.register(FileComment)
class FileCommentAdmin(ModelAdmin):
    list_display = ("file", "author", "body", "created_at", "edited_at", "deleted_at")
    list_filter = ("created_at", "deleted_at")
    list_select_related = ("file", "author")
    search_fields = ("file__name", "author__username", "body")
    autocomplete_fields = ("file", "author")


@admin.register(FileShare)
class FileShareAdmin(ModelAdmin):
    list_display = (
        "file",
        "shared_by",
        "shared_with",
        "shared_with_group",
        "shared_with_project",
        "created_at",
    )
    list_filter = ("created_at",)
    list_select_related = (
        "file",
        "shared_by",
        "shared_with",
        "shared_with_group",
        "shared_with_project",
    )
    search_fields = (
        "file__name",
        "shared_by__username",
        "shared_with__username",
        "shared_with_group__name",
        "shared_with_project__name",
    )
    autocomplete_fields = (
        "file",
        "shared_by",
        "shared_with",
        "shared_with_group",
        "shared_with_project",
    )


@admin.register(File)
class FileAdmin(ModelAdmin):
    """Every node of every tree, the trashed ones included.

    Deleting here is permanent, from a node's page as from the list's
    "Delete selected" action: the rows and the bytes of the whole subtree
    go, and nothing lands in anyone's trash. Trashing is something a user
    does in the files app, where the tree's rules, the event and the
    notifications apply; an operator who deletes a node here has read a
    confirmation page listing everything that goes with it.

    A node is never added or edited here: its blob lives at its tree path,
    so a parent, name or owner changed on the row alone leaves the bytes
    behind. Moves and renames go through the tree services, in the app.
    """

    list_display = (
        "uuid",
        "name",
        "node_type",
        "owner",
        "size",
        "created_at",
        "deleted_at",
    )
    list_filter = ("node_type", "deleted_at", ("created_at", RangeDateTimeFilter))
    list_filter_submit = True
    list_select_related = ("owner",)
    search_fields = ("uuid", "name", "path", "owner__username")
    readonly_fields = ("uuid", "created_at", "updated_at")
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def delete_model(self, request, obj):
        delete_for_good(obj, acting_user=request.user)

    def delete_queryset(self, request, queryset):
        delete_for_good_in_batches(queryset, acting_user=request.user)


@admin.register(FileFavorite)
class FileFavoriteAdmin(ModelAdmin):
    list_display = ("uuid", "owner", "file", "created_at")
    list_select_related = ("owner", "file")
    search_fields = ("owner__username", "file__name")
    autocomplete_fields = ("owner", "file")


@admin.register(PinnedFolder)
class PinnedFolderAdmin(ModelAdmin):
    list_display = ("uuid", "owner", "folder", "position", "created_at")
    list_select_related = ("owner", "folder")
    search_fields = ("owner__username", "folder__name")
    autocomplete_fields = ("owner", "folder")


@admin.register(ProcessingFailure)
class ProcessingFailureAdmin(ModelAdmin):
    """Recorded processor errors; a file is unparked by deleting its row (the
    retry action does that and queues the processor again)."""

    list_display = ("file", "processor", "attempts", "last_attempt_at", "last_error")
    list_filter = ("processor", "last_attempt_at")
    list_select_related = ("file",)
    search_fields = ("file__name", "last_error")
    actions = ("retry_processing",)

    # Rows are written by the processor runner; there is nothing to author or
    # edit by hand. Deleting a row is the documented way to unpark a file.
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.action(description="Retry the failed processor", permissions=["delete"])
    def retry_processing(self, request, queryset):
        count = retry_failures(queryset)
        self.message_user(
            request,
            f"Unparked {count} failure(s); the processors are queued again.",
            messages.SUCCESS,
        )


class _MarkSafeActionForm(ActionForm):
    """Adds the clearance justification to the changelist's action bar.

    Optional, because an operator clearing a batch of obviously-benign
    detections should not be forced to type the same sentence ten times - but
    it is the only field an audit has to go on later, so it is offered on
    every action rather than hidden behind a confirmation page.

    Subclasses unfold's ActionForm, never Django's: the Run button is gated on
    ``x-show="action"``, and the ``x-model`` that feeds it lives on unfold's
    widget. Swapping in a plain ActionForm leaves every action on this
    changelist unrunnable, while a test that posts to the changelist directly
    still passes.
    """

    # No label: the action bar lays its fields out in a row, and a label above
    # the input makes that one cell taller than the select and the run button.
    # The placeholder carries the meaning instead, exactly as unfold's own
    # action field does.
    override_reason = forms.CharField(
        required=False,
        max_length=500,
        label="",
        widget=UnfoldAdminTextInputWidget(
            attrs={"placeholder": "Clearance reason (optional)"}
        ),
    )


class _ClearQuarantineDialogForm(BaseDialogForm):
    """The one-row version of the same question, asked in a dialog.

    A dialog has room for a label, so unlike the bulk bar this one keeps it.
    """

    override_reason = forms.CharField(
        required=False,
        max_length=500,
        label="Clearance reason",
        widget=UnfoldAdminTextInputWidget(
            attrs={"placeholder": "Why this detection is wrong"}
        ),
    )


_CLEAR_DIALOG = {
    "title": "Clear this quarantine",
    "description": (
        "The file becomes readable again. Its verdict and signature stay on "
        "the record, together with your name and the reason below."
    ),
    "form_class": _ClearQuarantineDialogForm,
    "form_submit_text": "Clear the quarantine",
}


@admin.register(FileScan)
class FileScanAdmin(ModelAdmin):
    """Malware scan verdicts, one row per scanned file.

    Every verdict is listed, ``clean`` included: being able to answer "was
    this file ever scanned, and when?" is the point of an audit surface, and
    the status filter narrows it to the interesting rows in one click.
    """

    list_display = (
        "file",
        "owner",
        "status",
        "signature",
        "is_current",
        "quarantine",
        "scanned_at",
    )
    list_filter = ("status", "overridden_at", "scanned_at")
    list_select_related = ("file", "file__owner", "overridden_by")
    search_fields = ("file__name", "signature", "override_reason")
    ordering = ("-scanned_at",)

    actions = ("rescan_files", "mark_safe")
    actions_row = ("clear_quarantine",)
    action_form = _MarkSafeActionForm

    # Rows are written by the scan worker; there is nothing to author by hand.
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        """Deleting a verdict is not how you clear one.

        A file with no scan row reads as never scanned, and never scanned is
        readable - so removing an INFECTED row would silently un-quarantine
        the file and let it be downloaded, attached and copied again. Use the
        re-scan action, which leaves the row in place until a fresh verdict
        replaces it.

        This differs from ProcessingFailure, where deleting the row IS the
        documented way to unpark a file: there the row only withholds a
        processor's next attempt, here it withholds the file itself.
        """
        return False

    def has_override_permission(self, request):
        """Backs ``permissions=["override"]`` on the mark_safe action."""
        return request.user.has_perm("files.override_filescan")

    # The label has to fit unfold's w-48 row dropdown, which truncates rather
    # than wraps, and the icon has to be a real Material Symbols ligature - an
    # unknown name renders as its own text in the menu.
    @unfold_action(
        description="Clear quarantine",
        url_path="clear-quarantine",
        # The method form, not "files.override_filescan": unfold validates a
        # dotted permission with a query against auth_permission, and system
        # checks run before migrations - so the dotted form makes migrate
        # crash on a database that does not have that table yet.
        permissions=["override"],
        icon="gpp_good",
        variant=ActionVariant.SUCCESS,
        dialog=_CLEAR_DIALOG,
    )
    def clear_quarantine(self, request, form, object_id):
        """The single-row path: no checkbox, no bulk dropdown, one dialog.

        unfold hands row actions the request only, never the object, so this
        button shows on every row - including the ones nothing is withholding.
        The outcomes below say which case the operator landed on, which is why
        mark_safe reports three of them rather than a boolean.
        """
        from workspace.files.services.scanning.override import (
            LIFTED,
            UNPINNABLE,
            mark_safe,
        )

        scan = get_object_or_404(FileScan.objects.select_related("file"), pk=object_id)
        outcome = mark_safe(
            scan, user=request.user, reason=form.cleaned_data["override_reason"]
        )

        if outcome == LIFTED:
            self.message_user(
                request,
                f"Cleared the quarantine on {scan.file}. The verdict is kept "
                "for the record.",
                messages.SUCCESS,
            )
        elif outcome == UNPINNABLE:
            self.message_user(
                request,
                "This verdict does not describe the file's current content, so "
                "clearing it would have no effect. Re-scan it first.",
                messages.WARNING,
            )
        else:
            self.message_user(
                request, "That verdict was not blocking anything.", messages.INFO
            )

        changelist = reverse(f"{self.admin_site.name}:files_filescan_changelist")
        if request.headers.get("HX-Request"):
            # The dialog posts through htmx, which swaps the response into the
            # modal rather than following a redirect - the operator would be
            # left on a spinning dialog over a clearance that already happened.
            # This header is what makes the browser navigate instead.
            response = HttpResponse(status=204)
            response["HX-Redirect"] = changelist
            return response
        return redirect(changelist)

    @display(
        description="Quarantine",
        label={"Quarantined": "danger", "Cleared": "success"},
    )
    def quarantine(self, obj):
        """Whether this verdict is withholding the file right now.

        The derived answer, which neither the status nor a clearance timestamp
        gives on its own. Computed from the row and its joined file rather than
        through is_blocked(file), which would re-fetch file.scan once per row.
        """
        if obj.status not in blocked_statuses():
            return None
        return "Cleared" if override_applies(obj, obj.file) else "Quarantined"

    @admin.action(
        description="Clear the quarantine (false positive)",
        permissions=["override"],
    )
    def mark_safe(self, request, queryset):
        from workspace.files.services.scanning.override import (
            LIFTED,
            NOT_BLOCKED,
            UNPINNABLE,
            mark_safe,
        )

        reason = request.POST.get("override_reason", "").strip()
        outcomes = Counter(
            mark_safe(scan, user=request.user, reason=reason)
            for scan in queryset.select_related("file")
        )

        if outcomes[LIFTED]:
            self.message_user(
                request,
                f"Cleared the quarantine on {outcomes[LIFTED]} file(s). The "
                "verdict is kept for the record.",
                messages.SUCCESS,
            )
        if outcomes[UNPINNABLE]:
            self.message_user(
                request,
                f"{outcomes[UNPINNABLE]} verdict(s) do not describe the file's "
                "current content, so clearing them would have no effect. "
                "Re-scan those files first.",
                messages.WARNING,
            )
        if outcomes[NOT_BLOCKED]:
            self.message_user(
                request,
                f"{outcomes[NOT_BLOCKED]} selected verdict(s) were not "
                "blocking anything.",
                messages.INFO,
            )

    @admin.action(description="Re-scan the selected files", permissions=["view"])
    def rescan_files(self, request, queryset):
        from workspace.files.tasks import scan_file

        count = 0
        for file_uuid in queryset.values_list("file_id", flat=True):
            scan_file.delay(str(file_uuid))
            count += 1
        self.message_user(
            request,
            f"Queued {count} file(s) for re-scanning. Verdicts update as the "
            "scans complete.",
            messages.SUCCESS,
        )

    @admin.display(description="Owner", ordering="file__owner__username")
    def owner(self, obj):
        return obj.file.owner

    @admin.display(description="Up to date", boolean=True)
    def is_current(self, obj):
        """Whether the verdict describes the bytes the file holds now.

        Costs no query: list_select_related already joins the file. A blank
        hash on either side reads as out of date rather than as a match,
        which two empty strings would otherwise compare as - it means the
        bytes could not be vouched for, not that they were checked.
        """
        return bool(obj.content_hash) and obj.content_hash == obj.file.content_hash


class _QuotaAdminMixin:
    """Renders the two quota columns for both ModelAdmins and both inlines.

    ``bucket_pk`` names the attribute holding the bucket's owner; ``usage``
    reads the ``_usage`` annotation a changelist provides and falls back to
    the aggregate on a change form, where there is no queryset to annotate.
    """

    bucket_pk = None
    bucket_usage = None

    @admin.display(description="Limit")
    def limit(self, obj):
        return (
            "unlimited" if obj.quota_bytes is None else filesizeformat(obj.quota_bytes)
        )

    @admin.display(description="Current usage")
    def usage(self, obj):
        pk = None if obj is None else getattr(obj, self.bucket_pk)
        if pk is None:
            return "-"
        used = getattr(obj, "_usage", None)
        if used is None:
            used = self.bucket_usage(pk)
        if obj.quota_bytes is None:
            return f"{filesizeformat(used)} used (unlimited)"
        return f"{filesizeformat(used)} of {filesizeformat(obj.quota_bytes)}"


@admin.register(UserStorageQuota)
class UserStorageQuotaAdmin(_QuotaAdminMixin, ModelAdmin):
    """Every user whose personal limit deviates from STORAGE_QUOTA_BYTES."""

    list_display = ("user", "limit", "usage", "updated_at")
    list_select_related = ("user",)
    search_fields = ("user__username", "user__email", "note")
    autocomplete_fields = ("user",)
    readonly_fields = ("uuid", "usage", "updated_at")
    bucket_pk = "user_id"
    bucket_usage = staticmethod(personal_usage)

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_usage=personal_usage_subquery())


@admin.register(GroupStorageQuota)
class GroupStorageQuotaAdmin(_QuotaAdminMixin, ModelAdmin):
    """Every group folder with a limit. A group with no row is unlimited."""

    list_display = ("group", "limit", "usage", "updated_at")
    list_select_related = ("group",)
    search_fields = ("group__name", "note")
    autocomplete_fields = ("group",)
    readonly_fields = ("uuid", "usage", "updated_at")
    bucket_pk = "group_id"
    bucket_usage = staticmethod(group_usage)

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_usage=group_usage_subquery())


class UserStorageQuotaInline(_QuotaAdminMixin, StackedInline):
    """Set the personal quota from the user's own page."""

    model = UserStorageQuota
    extra = 0
    can_delete = True
    fields = ("quota_bytes", "usage", "note")
    readonly_fields = ("usage",)
    bucket_pk = "user_id"
    bucket_usage = staticmethod(personal_usage)


class GroupStorageQuotaInline(_QuotaAdminMixin, StackedInline):
    """Set the group folder's quota from the group's own page."""

    model = GroupStorageQuota
    extra = 0
    can_delete = True
    fields = ("quota_bytes", "usage", "note")
    readonly_fields = ("usage",)
    bucket_pk = "group_id"
    bucket_usage = staticmethod(group_usage)
