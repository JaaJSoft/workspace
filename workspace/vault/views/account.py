"""The vault account: the caller's one :class:`AccountIdentity`.

The server generates the KDF salt - the only random material it owns, and it
is public - then stores opaque text it can never open.

The rule every view here obeys: the identity row is created once and updated
in place, forever. Its sealed private keys are the only path back to every
VaultKeyWrap the account holds, so deleting the row, recreating it, or
regenerating its salt destroys every vault the user has. Nothing reports it;
the failure surfaces the next time they try to unlock.

Only the read answers the sealed private keys, behind its own rate limits.
An action answers nothing, so none of them is a second way to fetch them.
"""

import secrets

from django.db.models import Case, F, Q, When
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables
from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from workspace.common.exceptions import Conflict

from ..models import AccountIdentity
from ..serializers import (
    AccountConfirmSerializer,
    AccountFinalizeSerializer,
    AccountRotateSerializer,
    AccountSerializer,
)
from ..services.attestation import AttestationError, verify_kex_pub_attestation
from ..throttling import (
    AccountConfirmUserThrottle,
    AccountEnvelopeBurstThrottle,
    AccountEnvelopeIpThrottle,
    AccountEnvelopeUserThrottle,
    AccountFinalizeIpThrottle,
    AccountInitIpThrottle,
    AccountInitUserThrottle,
    AccountRotateUserThrottle,
)
from .context import VaultApiMixin

SALT_LENGTH = 32


def _new_salt() -> str:
    return secrets.token_urlsafe(SALT_LENGTH)


def _account(user):
    identity = AccountIdentity.objects.filter(user=user).first()
    if identity is None:
        raise NotFound(_("You have no vault account."))
    return identity


def _active_account(user):
    """The caller's finished account, as a queryset of that one row."""
    if _account(user).state != AccountIdentity.State.ACTIVE:
        raise Conflict(_("Set up your vault account first."))
    return AccountIdentity.objects.filter(user=user, state=AccountIdentity.State.ACTIVE)


def _already_set_up():
    return Conflict(_("Your vault account is already set up."))


@extend_schema(tags=["Vault"])
class AccountView(VaultApiMixin, APIView):
    def get_throttles(self):
        if self.request.method == "POST":
            classes = [AccountInitIpThrottle, AccountInitUserThrottle]
        else:
            classes = [
                AccountEnvelopeBurstThrottle,
                AccountEnvelopeUserThrottle,
                AccountEnvelopeIpThrottle,
            ]
        return [throttle() for throttle in classes]

    @extend_schema(
        summary="Read the vault account",
        description=(
            "The salt, the public keys and the private keys sealed under the "
            "vault password. An account still being set up reads `pending`, "
            "its keys empty."
        ),
        responses=AccountSerializer,
    )
    @sensitive_variables()
    def get(self, request):
        return Response(AccountSerializer(_account(request.user)).data)

    @extend_schema(
        summary="Start the vault account",
        description=(
            "Creates the pending account and answers it: its uuid and the KDF "
            "salt are what the browser needs to derive its keys. Answers 200 "
            "with the same account while it is still pending, and 409 once it "
            "is set up."
        ),
        request=None,
        responses={200: AccountSerializer, 201: AccountSerializer},
    )
    def post(self, request):
        # get_or_create rather than a lookup and an insert: `user` is unique,
        # so two first calls racing each other would make the loser raise
        # IntegrityError - a 500 earned by double-clicking a button.
        identity, created = AccountIdentity.objects.get_or_create(
            user=request.user, defaults={"kdf_salt": _new_salt()}
        )
        if not created and identity.state == AccountIdentity.State.ACTIVE:
            # A fresh salt would leave the sealed keys underivable.
            raise _already_set_up()
        return Response(
            AccountSerializer(identity).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


@extend_schema(tags=["Vault"])
class AccountFinalizeView(VaultApiMixin, APIView):
    throttle_classes = [AccountFinalizeIpThrottle]

    @extend_schema(
        summary="Finish setting up the vault account",
        description=(
            "Stores the account public keys, the sealed private keys and the "
            "attestation over the key exchange public key, and activates the "
            "account. Refused once it is active."
        ),
        request=AccountFinalizeSerializer,
        responses={204: None},
    )
    @sensitive_variables()
    def post(self, request):
        identity = _account(request.user)
        if identity.state == AccountIdentity.State.ACTIVE:
            raise _already_set_up()

        serializer = AccountFinalizeSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        # The server opens nothing, but it refuses to store an identity whose
        # public key nobody vouched for: every other client would reject what
        # this account signs, and only at unlock time, far from here.
        try:
            verify_kex_pub_attestation(
                identity.uuid,
                data["kex_public"],
                data["sig_public"],
                data["sig_over_kex_pub"],
            )
        except AttestationError:
            raise ValidationError(
                {"sig_over_kex_pub": [_("The account attestation does not verify.")]}
            ) from None

        # A conditional update, not a check followed by a save: the state read
        # above and the write are otherwise two steps, and a second finalize
        # slipping between them would replace the sealed private keys while
        # every key wrap already made still points at the pair they replaced.
        activated = AccountIdentity.objects.filter(
            pk=identity.pk, state=AccountIdentity.State.PENDING
        ).update(state=AccountIdentity.State.ACTIVE, updated_at=timezone.now(), **data)
        if not activated:
            raise _already_set_up()
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Vault"])
class AccountRotateView(VaultApiMixin, APIView):
    throttle_classes = [AccountRotateUserThrottle]

    @extend_schema(
        summary="Rotate the vault password envelope",
        description=(
            "Re-wraps the same account private keys under the current suite, "
            "against the envelope the client read: 409 when it changed since. "
            "The envelope it replaces is kept until an unlock proves the new "
            "one."
        ),
        request=AccountRotateSerializer,
        responses={204: None},
    )
    @sensitive_variables()
    def post(self, request):
        mine = _active_account(request.user)
        serializer = AccountRotateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        # One UPDATE, conditioned on the envelope the client read. SQL
        # evaluates every right-hand side against the row as it was before the
        # statement (PostgreSQL and SQLite alike), so the current envelope is
        # copied into the previous slot only when that slot was empty - the
        # current envelope had been proven - and an unproven one never
        # displaces the last envelope an unlock opened.
        previous_empty = Q(previous_wrapped_kex_priv__isnull=True)

        def kept_or_taken(column):
            return Case(
                When(previous_empty, then=F(column)),
                default=F(f"previous_{column}"),
                output_field=AccountIdentity._meta.get_field(f"previous_{column}"),
            )

        rotated = mine.filter(
            wrapped_kex_priv=data["expected_wrapped_kex_priv"],
        ).update(
            previous_kdf_algo=kept_or_taken("kdf_algo"),
            previous_kdf_params=kept_or_taken("kdf_params"),
            previous_wrapped_kex_priv=kept_or_taken("wrapped_kex_priv"),
            previous_wrapped_sig_priv=kept_or_taken("wrapped_sig_priv"),
            kdf_algo=data["kdf_algo"],
            kdf_params=data["kdf_params"],
            wrapped_kex_priv=data["wrapped_kex_priv"],
            wrapped_sig_priv=data["wrapped_sig_priv"],
            updated_at=timezone.now(),
        )
        if not rotated:
            raise Conflict(_("The account envelope changed since it was read."))
        return Response(status=status.HTTP_204_NO_CONTENT)


@extend_schema(tags=["Vault"])
class AccountConfirmView(VaultApiMixin, APIView):
    throttle_classes = [AccountConfirmUserThrottle]

    @extend_schema(
        summary="Confirm the current account envelope",
        description=(
            "Called after an unlock opened the current envelope. Drops the "
            "previous envelope, but only while the current one is still the "
            "envelope that was opened: 204 either way."
        ),
        request=AccountConfirmSerializer,
        responses={204: None},
    )
    @sensitive_variables()
    def post(self, request):
        serializer = AccountConfirmSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        _active_account(request.user).filter(
            wrapped_kex_priv=serializer.validated_data["wrapped_kex_priv"]
        ).update(
            previous_kdf_algo=None,
            previous_kdf_params=None,
            previous_wrapped_kex_priv=None,
            previous_wrapped_sig_priv=None,
            updated_at=timezone.now(),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)
