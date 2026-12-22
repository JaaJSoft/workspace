"""The sign-in forms, of the app and of its admin site."""

from django.contrib.auth.forms import AuthenticationForm
from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _
from unfold.forms import AuthenticationForm as UnfoldAuthenticationForm

from workspace.common.password_attempts import PasswordAttempts, TooManyAttempts


class LimitedAttemptsMixin:
    """Checks no password once too many wrong ones were tried on the account."""

    def clean(self):
        username = self.cleaned_data.get("username")
        password = self.cleaned_data.get("password")
        if not username or not password:
            return super().clean()
        attempts = PasswordAttempts("sign-in", username, self.request.META)
        try:
            attempts.check()
            try:
                cleaned = super().clean()
            except ValidationError:
                attempts.failed(password)
                raise
            attempts.succeeded()
        except TooManyAttempts as refusal:
            raise ValidationError(
                _("Too many wrong passwords. Try again in %(minutes)d minutes."),
                code="too_many_attempts",
                params={"minutes": refusal.retry_after // 60},
            ) from None
        return cleaned


class SignInForm(LimitedAttemptsMixin, AuthenticationForm):
    pass


class AdminSignInForm(LimitedAttemptsMixin, UnfoldAuthenticationForm):
    pass
