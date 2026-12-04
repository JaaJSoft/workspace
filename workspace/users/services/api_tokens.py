"""API tokens: Knox makes and checks them, the app names them."""

from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from knox.models import AuthToken

from ..models import APITokenLabel


def create_token(user, *, name="", expires_at=None):
    """A new token for *user*. Answers its label and the token itself, which
    is kept nowhere: Knox only stores what it is checked against."""
    with transaction.atomic():
        instance, token = AuthToken.objects.create(user=user, expiry=None)
        if expires_at is not None:
            instance.expiry = expires_at
            instance.save(update_fields=["expiry"])
        label = APITokenLabel.objects.create(auth_token=instance, name=name)
    return label, token


def token_stands(auth_token):
    """Whether *auth_token* still works: not revoked, not past its expiry."""
    return (
        AuthToken.objects.filter(pk=auth_token.pk)
        .filter(Q(expiry__isnull=True) | Q(expiry__gt=timezone.now()))
        .exists()
    )


def revoke_token(label):
    """Stop the token working. Its label goes with it."""
    label.auth_token.delete()
