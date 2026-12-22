"""Middleware stack."""

from .base import DEBUG, TESTING

MIDDLEWARE = [
    "django_prometheus.middleware.PrometheusBeforeMiddleware",
    "django.middleware.security.SecurityMiddleware",
    # No project-wide CONTENT_SECURITY_POLICY setting, so this emits nothing
    # until a view declares its own policy with csp.decorators.csp.
    "csp.middleware.CSPMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    # Outside the conditional GET: the ETag hashes the page whatever coding it
    # travels in, and a 304 is never compressed first. WhiteNoise, further
    # out, serves the static files it compressed when they were collected.
    "django_http_compression.middleware.HttpCompressionMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    # HTTP conditional GET support (ETags & Last-Modified headers for browser caching)
    "workspace.common.middleware.ConditionalGetMiddleware",
    # Below ConditionalGetMiddleware so the header is set before the ETag/304
    # is computed (the 304 copies Cache-Control from the full response)
    "workspace.common.middleware.CacheControlMiddleware",
    "django.middleware.common.CommonMiddleware",
    # Ahead of every other view hook: a refused prefetch must not reach the
    # view, nor anything that runs on its behalf.
    "workspace.common.middleware.PrefetchGateMiddleware",
    # Ahead of everything that reads the session: a refused request does nothing.
    "workspace.core.middleware.ApiFragmentGateMiddleware",
    # A preview module refuses users outside its audience, as an absent URL
    # would: ahead of the CSRF check, which an absent URL never reaches. The
    # session user it reads is set by AuthenticationMiddleware below, whose
    # request pass runs before any view hook.
    "workspace.core.module_guard.PreviewModuleMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Inside CsrfViewMiddleware, which sets the cookie this asks for.
    "workspace.common.middleware.CsrfCookieMiddleware",
    "workspace.users.middleware.SettingsReadOnceMiddleware",
    "workspace.users.middleware.TimezoneMiddleware",
    "workspace.users.middleware.LanguageMiddleware",
    "workspace.users.middleware.AjaxLoginRedirectMiddleware",
    "workspace.users.middleware.PresenceMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "django_prometheus.middleware.PrometheusAfterMiddleware",
]

# Add Debug Toolbar middleware only in DEBUG mode and not during tests. Inside
# the compression, as it requires, and inside the conditional GET: the toolbar
# it injects is part of the ETag, so a page never comes back as a 304 with the
# toolbar of another request.
if DEBUG and not TESTING:
    conditional_get_idx = MIDDLEWARE.index(
        "workspace.common.middleware.ConditionalGetMiddleware"
    )
    MIDDLEWARE.insert(
        conditional_get_idx + 1, "debug_toolbar.middleware.DebugToolbarMiddleware"
    )
