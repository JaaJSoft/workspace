from django.conf import settings
from django.db import models
from django.utils.translation import pgettext_lazy

from workspace.common.uuids import uuid_v7_or_v4


class ImportConnection(models.Model):
    """A remote source a user can import from: a WebDAV/Nextcloud account, later
    an OAuth-connected drive. Stateless providers read it to talk to the remote."""

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="import_connections",
    )
    provider = models.CharField(max_length=50)
    name = models.CharField(max_length=255)

    base_url = models.URLField(max_length=2000, blank=True, default="")
    username = models.CharField(max_length=255, blank=True, default="")
    secret_encrypted = models.BinaryField(null=True, blank=True)
    oauth2_data_encrypted = models.BinaryField(null=True, blank=True)

    # Cached result of the provider's discovery (kinds offered, quota, server
    # version) - refreshed on every connection test, never authoritative.
    capabilities = models.JSONField(default=dict, blank=True)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(
                fields=["owner", "-created_at"], name="importconn_owner_created"
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.provider})"

    def set_secret(self, plaintext):
        from workspace.common.encryption import encrypt

        self.secret_encrypted = encrypt(plaintext)

    def get_secret(self):
        from workspace.common.encryption import decrypt

        if not self.secret_encrypted:
            return ""
        return decrypt(bytes(self.secret_encrypted))

    def set_oauth2_data(self, data):
        import orjson

        from workspace.common.encryption import encrypt

        self.oauth2_data_encrypted = encrypt(orjson.dumps(data).decode())

    def get_oauth2_data(self):
        import orjson

        from workspace.common.encryption import decrypt

        if not self.oauth2_data_encrypted:
            return None
        return orjson.loads(decrypt(bytes(self.oauth2_data_encrypted)))


class ImportJob(models.Model):
    """One import run: a connection and the data kinds to pull from it."""

    class Status(models.TextChoices):
        PENDING = "pending", pgettext_lazy("import status", "pending")
        RUNNING = "running", pgettext_lazy("import status", "running")
        COMPLETED = "completed", pgettext_lazy("import status", "completed")
        FAILED = "failed", pgettext_lazy("import status", "failed")
        CANCELLED = "cancelled", pgettext_lazy("import status", "cancelled")

    TERMINAL_STATUSES = frozenset({Status.COMPLETED, Status.FAILED, Status.CANCELLED})

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    # Ownership is the connection's: a job never outlives or outreaches it.
    connection = models.ForeignKey(
        ImportConnection, on_delete=models.CASCADE, related_name="jobs"
    )

    kinds = models.JSONField(default=list)
    options = models.JSONField(default=dict, blank=True)

    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )

    stats = models.JSONField(default=dict, blank=True)
    error = models.TextField(blank=True, default="")
    cancel_requested_at = models.DateTimeField(null=True, blank=True)
    # Stamped by the worker as it makes progress; a running job whose stamp
    # goes stale has lost its worker and is picked up again by the beat.
    heartbeat_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            # One live job per connection; the service turns the violation
            # into JobAlreadyRunning.
            models.UniqueConstraint(
                fields=["connection"],
                condition=models.Q(status__in=["pending", "running"]),
                name="importjob_one_active_per_conn",
            ),
        ]
        indexes = [
            models.Index(
                fields=["connection", "status", "-created_at"],
                name="importjob_conn_status",
            ),
            # Serves the retention purge (terminal jobs by finished_at, no owner).
            models.Index(
                fields=["status", "finished_at"], name="importjob_status_finished"
            ),
        ]

    def __str__(self):
        return f"ImportJob {self.uuid} ({self.status})"

    @property
    def is_terminal(self):
        return self.status in self.TERMINAL_STATUSES


class ImportJobItem(models.Model):
    """One remote entry handled by a job. The rows make a job resumable across
    time slices, retryable (only failed entries) and re-runnable incrementally
    (an entry already done with the same etag is skipped)."""

    class Status(models.TextChoices):
        DONE = "done"
        SKIPPED = "skipped"
        FAILED = "failed"

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    job = models.ForeignKey(ImportJob, on_delete=models.CASCADE, related_name="items")
    kind = models.CharField(max_length=30)
    remote_id = models.TextField()
    # Where the entry was on the remote, when its id is not already that
    # (a Nextcloud file id). Empty on rows written before ids and paths were
    # told apart: their id is the path.
    remote_path = models.TextField(blank=True, default="")
    remote_etag = models.TextField(blank=True, default="")
    status = models.CharField(max_length=10, choices=Status.choices)
    # The local object created for this entry (a File, later an Event, ...).
    # Not a FK: the target model depends on the kind.
    target_uuid = models.UUIDField(null=True, blank=True)
    # Where the job left the target - the folder it put it in and the name it
    # gave it - so a later run can tell whether the user moved it since.
    # ``target_name`` is empty when nothing was recorded.
    target_parent = models.UUIDField(null=True, blank=True)
    target_name = models.TextField(blank=True, default="")
    # Where a step of a move the job is making is about to put the target,
    # written before the step: a worker lost between the step and its record
    # leaves the target there, and the next run knows who put it there.
    # ``pending_name`` is empty when no step is under way.
    pending_parent = models.UUIDField(null=True, blank=True)
    pending_name = models.TextField(blank=True, default="")
    error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["job", "kind", "remote_id"], name="importjobitem_unique_entry"
            ),
        ]
        indexes = [
            models.Index(fields=["job", "status"], name="importjobitem_job_status"),
            # The items endpoint pages a job's entries in creation order.
            models.Index(
                fields=["job", "created_at"], name="importjobitem_job_created"
            ),
        ]

    def __str__(self):
        return f"{self.kind}:{self.remote_id} ({self.status})"

    @property
    def path(self):
        """Where the entry was on the remote."""
        return self.remote_path or self.remote_id


class ImportLoginFlow(models.Model):
    """A sign-in started on a remote that hands out its own credentials once
    the user approves Workspace there (Nextcloud Login Flow v2).

    Lives as long as the remote keeps the flow open. The poll token is dropped
    when the flow ends or expires, and the row an hour later, by the purge.
    """

    class Status(models.TextChoices):
        PENDING = "pending", pgettext_lazy("sign-in status", "pending")
        COMPLETED = "completed", pgettext_lazy("sign-in status", "completed")
        FAILED = "failed", pgettext_lazy("sign-in status", "failed")

    uuid = models.UUIDField(primary_key=True, default=uuid_v7_or_v4, editable=False)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="import_login_flows",
    )
    provider = models.CharField(max_length=50)
    name = models.CharField(max_length=255)
    base_url = models.URLField(max_length=2000)
    login_url = models.URLField(max_length=2000)
    poll_endpoint = models.URLField(max_length=2000)
    poll_token_encrypted = models.BinaryField(null=True, blank=True)

    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.PENDING
    )
    error = models.TextField(blank=True, default="")
    connection = models.ForeignKey(
        ImportConnection,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    # Claimed by whoever polls the remote, so two reads never ask it at once.
    polled_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["expires_at"], name="importloginflow_expires"),
        ]

    def __str__(self):
        return f"ImportLoginFlow {self.uuid} ({self.status})"

    def set_poll_token(self, plaintext):
        from workspace.common.encryption import encrypt

        self.poll_token_encrypted = encrypt(plaintext)

    def get_poll_token(self):
        from workspace.common.encryption import decrypt

        if not self.poll_token_encrypted:
            return ""
        return decrypt(bytes(self.poll_token_encrypted))
