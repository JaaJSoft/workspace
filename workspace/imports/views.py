from contextlib import contextmanager

from django.http import Http404
from drf_spectacular.utils import extend_schema, extend_schema_view
from rest_framework import status
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.generics import (
    GenericAPIView,
    ListAPIView,
    ListCreateAPIView,
    RetrieveAPIView,
    RetrieveDestroyAPIView,
    RetrieveUpdateDestroyAPIView,
)
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.exceptions import Conflict

from .errors import REPORTED_ERRORS
from .filters import JobFilter, JobItemFilter
from .models import ImportConnection, ImportJob, ImportJobItem, ImportLoginFlow
from .providers.registry import provider_registry
from .queries import user_connections_qs, user_jobs_qs, user_login_flows_qs
from .serializers import (
    AddressBookSerializer,
    ConnectionSerializer,
    EntriesQuerySerializer,
    JobItemSerializer,
    JobSerializer,
    LoginFlowSerializer,
    ProviderSerializer,
    RemoteEntrySerializer,
)
from .services import connections as connections_service
from .services import jobs as jobs_service
from .services import login_flows as login_flows_service


class RemoteRefused(APIException):
    """The remote could not be used, or the server will not call its address."""

    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "remote_refused"


@contextmanager
def remote_errors_reported():
    """What the remote answered is the request's to hear: 400, with the
    message the module wrote for it."""
    try:
        yield
    except REPORTED_ERRORS as exc:
        raise RemoteRefused(exc.user_message) from exc


@contextmanager
def job_errors_reported():
    """Each refusal of a job under the field, or the status, it is about."""
    try:
        yield
    except jobs_service.InvalidJobOptions as exc:
        raise ValidationError({"options": exc.errors}) from exc
    except jobs_service.InvalidKinds as exc:
        raise ValidationError({"types": [exc.user_message]}) from exc
    except jobs_service.InvalidJob as exc:
        # The connection, which was the caller's, went away meanwhile.
        raise ValidationError({"connection": [exc.user_message]}) from exc
    except (jobs_service.JobAlreadyRunning, jobs_service.JobStatusRefuses) as exc:
        raise Conflict(exc.user_message) from exc
    except REPORTED_ERRORS as exc:
        raise RemoteRefused(exc.user_message) from exc


@extend_schema(tags=["Imports"])
class ProviderListView(APIView):
    """The entries of a registry, not rows: a handful, listed whole."""

    @extend_schema(
        summary="List the import providers this server offers",
        responses=ProviderSerializer(many=True),
    )
    def get(self, request):
        providers = provider_registry.available()
        return Response(ProviderSerializer(providers, many=True).data)


class ConnectionRowsMixin:
    """The connections of the caller: the only ones they can see or use."""

    queryset = ImportConnection.objects.none()
    serializer_class = ConnectionSerializer
    lookup_field = "uuid"

    def get_queryset(self):
        return user_connections_qs(self.request.user)


@extend_schema(tags=["Imports"])
@extend_schema_view(
    get=extend_schema(summary="List import connections"),
    post=extend_schema(
        summary="Create an import connection",
        description=(
            "The remote is asked first: a connection is only saved once it "
            "answered with these credentials."
        ),
    ),
)
class ConnectionListView(ConnectionRowsMixin, ListCreateAPIView):
    # A person's connections, listed whole.
    pagination_class = None

    def perform_create(self, serializer):
        with remote_errors_reported():
            serializer.instance = connections_service.create_connection(
                self.request.user, **serializer.validated_data
            )


@extend_schema(tags=["Imports"])
@extend_schema_view(
    get=extend_schema(summary="Get an import connection"),
    patch=extend_schema(
        summary="Update an import connection",
        description=(
            "A change to the address, the username or the secret is checked "
            "against the remote before it is saved."
        ),
    ),
    delete=extend_schema(
        summary="Delete an import connection and its job history",
        description="Refused with 409 while one of its jobs is running.",
    ),
)
class ConnectionDetailView(ConnectionRowsMixin, RetrieveUpdateDestroyAPIView):
    http_method_names = ["get", "patch", "delete", "head", "options"]

    def perform_update(self, serializer):
        fields = dict(serializer.validated_data)
        fields.pop("provider", None)
        with remote_errors_reported():
            connections_service.update_connection(serializer.instance, **fields)

    def perform_destroy(self, instance):
        try:
            connections_service.delete_connection(instance)
        except connections_service.ConnectionBusy as exc:
            raise Conflict(exc.user_message) from exc


@extend_schema(tags=["Imports"])
class ConnectionTestView(ConnectionRowsMixin, GenericAPIView):
    @extend_schema(
        summary="Check a connection again and refresh its capabilities",
        description=(
            "Answers the connection as the check left it. A check the remote "
            "fails is read in `last_error`, not in the status code."
        ),
        request=None,
        responses=ConnectionSerializer,
    )
    def post(self, request, *args, **kwargs):
        try:
            connection = connections_service.test_connection(self.get_object())
        except ImportConnection.DoesNotExist:
            # Deleted while the remote answered: the 404 a request sent now gets.
            connection = self.get_object()
        return Response(self.get_serializer(connection).data)


class RemoteListingView(APIView):
    """A list read from the remote of one connection, whole: the remote is
    asked once per request, and has no page to hand out."""

    serializer_class = None

    def listed(self, connection):
        raise NotImplementedError

    def get(self, request, connection_uuid):
        connection = (
            user_connections_qs(request.user).filter(uuid=connection_uuid).first()
        )
        if connection is None:
            raise Http404
        with remote_errors_reported():
            rows = self.listed(connection)
        return Response(self.serializer_class(rows, many=True).data)


@extend_schema(tags=["Imports"])
@extend_schema_view(
    get=extend_schema(
        summary="List one level of the remote file tree",
        description="Folders first, then by name.",
        parameters=[EntriesQuerySerializer],
        responses=RemoteEntrySerializer(many=True),
    )
)
class ConnectionEntriesView(RemoteListingView):
    serializer_class = RemoteEntrySerializer

    def listed(self, connection):
        query = EntriesQuerySerializer(data=self.request.query_params)
        query.is_valid(raise_exception=True)
        return connections_service.browse_files(
            connection, query.validated_data["path"]
        )


@extend_schema(tags=["Imports"])
@extend_schema_view(
    get=extend_schema(
        summary="List the address books of the remote, by name",
        responses=AddressBookSerializer(many=True),
    )
)
class ConnectionAddressBooksView(RemoteListingView):
    serializer_class = AddressBookSerializer

    def listed(self, connection):
        return connections_service.browse_address_books(connection)


@extend_schema(tags=["Imports"])
class LoginFlowListView(GenericAPIView):
    serializer_class = LoginFlowSerializer

    @extend_schema(
        summary="Start signing in to a remote that hands out its own credentials",
        description=(
            "Open the returned login_url for the user to approve Workspace, then "
            "read the flow until it is completed (its connection is saved) or "
            "failed. The flow expires after 20 minutes."
        ),
        responses={202: LoginFlowSerializer},
    )
    def post(self, request):
        ser = self.get_serializer(data=request.data)
        ser.is_valid(raise_exception=True)
        with remote_errors_reported():
            flow = login_flows_service.start_login_flow(
                request.user, **ser.validated_data
            )
        return Response(self.get_serializer(flow).data, status=status.HTTP_202_ACCEPTED)


@extend_schema(tags=["Imports"])
@extend_schema_view(delete=extend_schema(summary="Give up on a sign-in flow"))
class LoginFlowDetailView(RetrieveDestroyAPIView):
    serializer_class = LoginFlowSerializer
    queryset = ImportLoginFlow.objects.none()
    lookup_field = "uuid"

    def get_queryset(self):
        return user_login_flows_qs(self.request.user).select_related("connection")

    @extend_schema(
        summary="Read a sign-in flow; while pending, the remote is asked whether "
        "the user approved it"
    )
    def get(self, request, *args, **kwargs):
        flow = login_flows_service.advance_login_flow(self.get_object())
        return Response(self.get_serializer(flow).data)

    def perform_destroy(self, instance):
        login_flows_service.discard_login_flow(instance)


class JobRowsMixin:
    """The jobs of the caller's connections."""

    queryset = ImportJob.objects.none()
    serializer_class = JobSerializer
    lookup_field = "uuid"

    def get_queryset(self):
        return (
            user_jobs_qs(self.request.user)
            .select_related("connection")
            .order_by("-created_at", "-uuid")
        )

    def get_serializer_context(self):
        # The options of each type are checked for the person the job runs as.
        return {**super().get_serializer_context(), "owner": self.request.user}


@extend_schema(tags=["Imports"])
@extend_schema_view(
    get=extend_schema(summary="List import jobs, newest first"),
    post=extend_schema(
        summary="Create and start an import job",
        description=(
            "Answers 202 with the job, to read again until its status is "
            "`completed`, `failed` or `cancelled`. A connection runs one job "
            "at a time: a second one is refused with 409."
        ),
        responses={202: JobSerializer},
    ),
)
class JobListView(JobRowsMixin, ListCreateAPIView):
    filterset_class = JobFilter

    def create(self, request, *args, **kwargs):
        response = super().create(request, *args, **kwargs)
        response.status_code = status.HTTP_202_ACCEPTED
        return response

    def perform_create(self, serializer):
        fields = serializer.validated_data
        with job_errors_reported():
            serializer.instance = jobs_service.create_job(
                self.request.user,
                fields["connection"],
                fields["kinds"],
                fields.get("options") or {},
            )


@extend_schema(tags=["Imports"])
@extend_schema_view(get=extend_schema(summary="Get an import job with its progress"))
class JobDetailView(JobRowsMixin, RetrieveAPIView):
    pass


@extend_schema(tags=["Imports"])
@extend_schema_view(
    get=extend_schema(
        summary="List the entries a job processed",
        description="In the order they were dealt with. `status=failed` is the error report.",
    )
)
class JobItemsView(ListAPIView):
    queryset = ImportJobItem.objects.none()
    serializer_class = JobItemSerializer
    filterset_class = JobItemFilter

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        self.job = user_jobs_qs(request.user).filter(uuid=kwargs["job_uuid"]).first()
        if self.job is None:
            raise Http404

    def get_queryset(self):
        return self.job.items.order_by("created_at", "uuid")


@extend_schema(tags=["Imports"])
class JobCancelView(JobRowsMixin, GenericAPIView):
    @extend_schema(
        summary="Ask a job to stop",
        description=(
            "What is already imported stays. Refused with 409 once the job is finished."
        ),
        request=None,
        responses=JobSerializer,
    )
    def post(self, request, *args, **kwargs):
        with job_errors_reported():
            job = jobs_service.cancel_job(self.get_object())
        return Response(self.get_serializer(job).data)


@extend_schema(tags=["Imports"])
class JobRetryView(JobRowsMixin, GenericAPIView):
    @extend_schema(
        summary="Start a new job with the same settings",
        description=(
            "Skips what is already imported. Answers 202 with the new job; "
            "refused with 409 unless the job failed or was cancelled."
        ),
        request=None,
        responses={202: JobSerializer},
    )
    def post(self, request, *args, **kwargs):
        with job_errors_reported():
            job = jobs_service.retry_job(self.get_object())
        return Response(self.get_serializer(job).data, status=status.HTTP_202_ACCEPTED)
