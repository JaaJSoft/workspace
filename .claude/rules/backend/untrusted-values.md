---
paths:
  - "workspace/*/views.py"
  - "workspace/*/views/**"
  - "workspace/*/ui/views.py"
  - "workspace/*/ai_tools.py"
  - "workspace/ai/tools.py"
  - "workspace/common/{logging,redaction,uuids,booleans}.py"
---

# Values from outside

## Logging - sanitize user-controlled values with `scrub()`

Any value taken from request data, request headers, URL path/query, filenames, DB rows that originated in user input (a stored push-subscription endpoint, a free-text title, an email/domain, etc.), or third-party API responses **must** pass through `scrub()` before reaching a `logger.X(...)` call. This prevents log injection (CWE-117): without it, `\r\n` in user input forges fake log lines and breaks SIEM parsers.

```python
from workspace.common.logging import scrub

logger.info("Autodiscover failed for domain %s", scrub(domain))
logger.warning("Push failed for %s: %s", scrub(sub.endpoint[:60]), e)
logger.exception("Activity provider '%s' failed", scrub(source))
```

**Rules:**

- Sanitize at the logger call site even when the value looks "safe" (a validated UUID, an enum slug, an email that passed `EmailField`). Validation runs at the view boundary, but the same value flows through Celery tasks, signals, and services to loggers far from where it was checked. CodeQL traces taint, not validation - the `py/log-injection` alert fires regardless.
- Never log full request bodies or headers. If you must, scrub them.
- Internal/system values that never touched user input (settings keys, hard-coded enum members, `__name__`, computed counts) don't need `scrub()`. Apply it to the *tainted* fields, not the whole format string.
- The helper lives in `workspace/common/logging.py`. The `str(...).replace('\r','').replace('\n','')` chain inside is the exact form CodeQL recognizes as a sanitizer for `py/log-injection` - do not refactor the replaces away or wrap them in another helper.

**Secrets are a separate concern.** `scrub()` stops log injection; it hides nothing. Fields whose
*name* marks them secret - `password`, `secret_key`, `session_key`, anything prefixed `wrapped_` or
`encrypted_`, anything suffixed `token` or `_encrypted` - are redacted by
`workspace/common/redaction.py`, on the console log handler and on
`DEFAULT_EXCEPTION_REPORTER_FILTER`. Extend that catalogue rather than remembering not to log a
field. Names that describe a secret without holding one (`has_password`, `password_verified`,
`claim_token`) and public key material (`sig_public`) are deliberately left legible. It does not
reach access logs (`django.server` and gunicorn own theirs), so never put a secret in a URL.

Name matching cannot reach a frame's locals either - the local holding a wrapped key is called
`data`, not `wrapped_kex_priv` - so **a view handling secrets must declare it**. On a JSON API that
means `@sensitive_variables()`: `@sensitive_post_parameters` cleanses `request.POST`, which a JSON
body leaves empty. It is still worth keeping, because the default parser list also accepts a
form-encoded body, and on that request it is the only thing standing between the field and the
technical 500 page. `workspace/vault/views/account.py` is the worked example.

## Query parameter parsing - never trust raw values from `request.query_params` or `request.data`

Two recurring bugs land here, both because Python's loose typing or Django's deep-cleaning layer surface as confusing 500s instead of clean 4xxs:

**UUID parameters - validate at the boundary.** Passing a raw string straight to `Model.objects.get(uuid=...)`, `filter(uuid=...)`, or `Q(...uuid=...)` lets `UUIDField.to_python` raise `ValidationError` deep inside Django's cleaning layer. The surrounding `except Model.DoesNotExist` does **not** catch it - the exception escapes the view as a 500. Use `workspace.common.uuids.parse_uuid_or_none` instead:

```python
from workspace.common.uuids import parse_uuid_or_none

account_id = request.query_params.get('account')
if account_id:
    account_uuid = parse_uuid_or_none(account_id)
    if account_uuid is None:
        return Response(status=status.HTTP_404_NOT_FOUND)  # or 400 for collection filters
    try:
        account = MailAccount.objects.get(uuid=account_uuid, owner=request.user)
    except MailAccount.DoesNotExist:
        return Response(status=status.HTTP_404_NOT_FOUND)
```

When the UUID identifies a single resource (folder, account, label by id), map malformed input to **404** - the resource doesn't exist either way and 404 avoids leaking "format invalid" vs "not found". When it's a collection filter (e.g. `?account_id=` on a search endpoint), prefer **400** so the client sees the bug. URL kwargs declared with the `<uuid:>` path converter (e.g. `path('.../<uuid:uuid>', ...)`) are validated by Django at routing time, so they don't need this helper.

**Boolean parameters - never use Python truthiness on a string.** `if request.query_params.get('unread'):` is wrong: a non-empty string like `'false'` or `'0'` is truthy in Python, so a URL like `?unread=false` *enables* the filter the user is trying to disable. Use `workspace.common.booleans.is_truthy`, which mirrors DRF's `BooleanField.TRUE_VALUES`:

```python
from workspace.common.booleans import is_truthy

if is_truthy(request.query_params.get('unread')):
    qs = qs.filter(is_read=False)
```

Accepted true values: `true`, `1`, `yes`, `on`, `t`, `y` (case-insensitive). Everything else - including unknown strings, empty, `None`, and the false values - yields `False`. That is for a flag read outside a list filter. A boolean list filter is a `BooleanFilter` of the module's `FilterSet`: three states, and a malformed value answers 400 (see `backend/api.md`).

**Rules:**

- Every `objects.get(uuid=<request_value>)` or `filter(uuid=<request_value>)` in a view, AI tool args, or SSE handler must validate via `parse_uuid_or_none` first - unless the value is already typed (DRF serializer `UUIDField`, Pydantic `UUID`, URL `<uuid:>` converter).
- Every `if request.query_params.get('<flag>'):` that gates a filter or feature must use `is_truthy(...)` instead.
- For Pydantic-backed AI tool args, type the field as `uuid.UUID` rather than `str` so Pydantic rejects garbage at the tool-call boundary with a diagnostic error.

## UUID patterns - the shared helpers, never a hand-written regex

Each language has one definition of what a UUID looks like. Never spell the format into a regex (`[0-9a-f-]{36}`, `[0-9a-f]{8}-...`): every copy accepts a slightly different set of strings, so the same id parses in one place and not in the next.

- **Python, a value on its own** (a query param, a body field): `parse_uuid_or_none` from `workspace/common/uuids.py` - see the section above.
- **Python, a UUID inside a longer string** (a URL, a note's text, a cursor, a DRF `lookup_value_regex`): `UUID_PATTERN` from the same module, interpolated into the regex - `re.compile(rf"/files/({UUID_PATTERN})/content")`, `lookup_value_regex = UUID_PATTERN`.
- **JS**: `isValidUuid(s)` from `common/static/ui/js/uuid.js`. Capture the segment loosely, then check it: `/^\/chat\/([^/]+)\/?$/` and `window.isValidUuid(match[1])`. `base.html` loads `uuid.js` on every page; a page that does not extend it (`files/ui/shared_base.html`) loads it itself, and a JS test loads it next to the script under test (`loadScripts([...uuid.js, ...])`).
