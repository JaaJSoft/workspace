import logging
import time

import orjson
from django.conf import settings
from django.contrib.auth import HASH_SESSION_KEY, SESSION_KEY, get_user_model
from django.db import close_old_connections
from django.http import HttpResponse, StreamingHttpResponse
from django.utils import timezone, translation
from django.utils.crypto import constant_time_compare
from django.views.decorators.http import require_GET

from workspace.common.metrics import safe_counter, safe_gauge, safe_histogram

from ..event_log import parse_position
from ..module_guard import is_hidden_from
from ..sse_hub import get_hub
from ..sse_registry import log_head, read_events, sse_registry

logger = logging.getLogger(__name__)

# All metric names in this file MUST start with "sse_".
_P = "sse"

SSE_CONNECTIONS = safe_gauge(
    f"{_P}_active_connections",
    "Number of active global SSE connections",
    multiprocess_mode="livesum",
)

SSE_EVENTS_EMITTED = safe_counter(
    f"{_P}_events_emitted_total",
    "SSE events sent to clients, by provider and event name",
    ["provider", "event"],
)

SSE_PROVIDER_POLL_DURATION = safe_histogram(
    f"{_P}_provider_poll_duration_seconds",
    "Time spent inside provider.poll() during a single call",
    ["provider"],
)

SSE_FORCED_RECONNECTS = safe_counter(
    f"{_P}_forced_reconnects_total",
    "Streams closed because the server-side connection budget was reached",
    ["transport"],
)

SSE_ACCESS_ENDED = safe_counter(
    f"{_P}_access_ended_total",
    "Streams closed because the session or the account they were opened with "
    "no longer lets them in",
)

SSE_PUBSUB_MESSAGES = safe_counter(
    f"{_P}_pubsub_messages_total",
    "Provider notifications acted on by a stream, several for one provider "
    "counting once",
)

# Ends a stream on purpose: the next request is authenticated again, its
# providers start afresh, and every page re-syncs, catching up what was missed.
# No proxy read timeout bounds it: a keepalive is written every 15 seconds.
_MAX_CONNECTION_SECONDS = 1800

# Seconds a stream waits for a notification before it looks by itself: what
# the timers of its providers are checked on, and the most a notification that
# got lost delays an event.
_TICK_SECONDS = 5

# Seconds between two looks at whether a stream may still run: the longest
# a sign-out or a disabled account goes on being sent events.
_ACCESS_CHECK_SECONDS = 60

# What a failed read of the log is named in ``UserStream.failed``.
_LOG = "log"


def _format_sse(event, event_id=None):
    """Format an SSE event string.

    Uses a single SSE event name 'sse': the event's type is in its envelope.
    """
    lines = ["event: sse"]
    if event_id:
        lines.append(f"id: {event_id}")
    lines.append(f"data: {orjson.dumps(event).decode()}")
    lines.append("")
    lines.append("")
    return "\n".join(lines)


def _shows_another_user(request):
    """Whether the page asking was rendered for someone else than the session.

    A tab outlives its session, and a shared worker reconnects its stream for
    as long as one of its pages is open: after another account signed in, the
    browser sends that account's cookie. The page says who it shows (``user``)
    and is refused what belongs to anyone else.
    """
    shown = request.GET.get("user")
    return shown is not None and shown != str(request.user.pk)


def global_stream(request):
    """Global SSE endpoint that aggregates events from all registered providers."""
    # Ahead of any answer: PresenceMiddleware reads it after the view, and a
    # refusal a worker keeps running into is no more someone's activity than
    # the stream is.
    request._is_sse_stream = True

    if not request.user.is_authenticated or _shows_another_user(request):
        return StreamingHttpResponse("", status=403)

    response = StreamingHttpResponse(
        _event_stream(request),
        content_type="text/event-stream",
    )
    response["Cache-Control"] = "no-cache, no-transform"
    response["X-Accel-Buffering"] = "no"
    response.streaming = True
    response["Content-Encoding"] = "identity"
    return response


def _incoming_cursor(request):
    """The position in the user's log the client says it stood at, or None.

    ``EventSource`` replays the last id in a header on its own reconnects, but
    a stream the page reopens itself (visibility change, bfcache restore)
    starts a brand new ``EventSource`` with no header at all - so sse.js passes
    the same value as a query parameter. The header wins when both are there.

    Anything that is not a position - a truncated header, an id minted before
    the log, a hand-crafted query parameter - starts the stream afresh rather
    than failing the connection.
    """
    raw = request.META.get("HTTP_LAST_EVENT_ID") or request.GET.get("last_event_id")
    position = parse_position(raw)
    if position is None:
        return None
    # Rebuilt from the numbers: the stream writes it back in its ``id:``
    # lines, which never echo the request's own text.
    milliseconds, sequence = position
    return f"{milliseconds}-{sequence}"


def _init_providers(user, resumed, failed=None):
    """Instantiate one provider per registered app the user may see.

    The stream is served here, in core, so the preview-module guard never
    judges it: a provider whose module is hidden from the user is skipped, and
    with it the events queued under its slug. ``failed`` collects the slugs
    of the providers that could not start.
    """
    providers = {}
    for slug, info in sse_registry.get_all().items():
        if is_hidden_from(user, info.provider_cls.__module__):
            continue
        try:
            providers[slug] = info.provider_cls(user, resumed)
        except Exception:
            logger.exception("Failed to instantiate SSE provider '%s'", slug)
            if failed is not None:
                failed.append(slug)
    return providers


class UserStream:
    """What one connection reads: the user's log from where the page stood,
    and what each provider adds to it.

    Every event comes out as ``(slug, event, position)``. The position is the
    place in the log a page that applied the event resumes from: the event's
    own for one read from the log, where the stream has read up to for one a
    provider made.
    """

    def __init__(self, user, cursor=None):
        self.user = user
        self.resumed = cursor is not None
        # Read before the providers describe the state: what is queued from
        # here on is news to them.
        head = log_head(user.id)
        self._opened_at = parse_position(head)
        # A page that has just rendered from the database already reflects
        # everything queued before it opened the stream.
        self.cursor = cursor if self.resumed else head
        # Slugs of what could not be read: the answer is short of it.
        self.failed = []
        self.providers = _init_providers(user, self.resumed, self.failed)

    def open(self):
        """The events a connection starts with: the state as each provider
        describes it, then what the log holds past the page's position."""
        events = []
        for slug, provider in self.providers.items():
            try:
                made = list(provider.get_initial_events())
            except Exception:
                logger.exception(
                    "Failed to get initial events from SSE provider '%s' for user %s",
                    slug,
                    self.user.id,
                )
                self.failed.append(slug)
                continue
            events.extend((slug, event, self.cursor) for event in made)
        try:
            events.extend(self._relay())
        except Exception:
            logger.exception("Failed to read the events of user %s", self.user.id)
            self.failed.append(_LOG)
        return events

    def advance(self, notified=None, *, tick=False):
        """What happened since the last look.

        ``notified`` is ``{slug: dirty}`` for the providers a notification
        named. On a ``tick``, and whenever none was named, every other
        provider is polled too, clean.
        """
        try:
            events = self._relay()
        except Exception:
            # The cursor has not moved: the next look reads the same events.
            logger.exception("Failed to read the events of user %s", self.user.id)
            events = []
        polled = notified or {}
        if tick or not polled:
            polled = dict.fromkeys(self.providers, False) | polled
        for slug, dirty in polled.items():
            provider = self.providers.get(slug)
            if provider is None:
                continue
            try:
                with SSE_PROVIDER_POLL_DURATION.labels(provider=slug).time():
                    made = list(provider.poll(dirty))
            except Exception:
                logger.exception(
                    "SSE provider '%s' poll failed for user %s", slug, self.user.id
                )
                continue
            events.extend((slug, event, self.cursor) for event in made)
        return events

    def _relay(self):
        """The events queued past the cursor, for the providers that run."""
        entries, position = read_events(self.user.id, self.cursor)
        events = []
        for at, slug, event in entries:
            provider = self.providers.get(slug)
            if provider is None:
                continue
            replayed = parse_position(at) <= self._opened_at
            try:
                wanted = provider.relay(event, replayed=replayed)
            except Exception:
                # A provider holds an event back by saying so. One that fails
                # to look at it has not: the event goes out, or the page
                # would miss it for good, the cursor moving past it.
                logger.exception(
                    "SSE provider '%s' could not look at %s", slug, event.get("type")
                )
                wanted = True
            if wanted:
                events.append((slug, event, at))
        self.cursor = position
        return events


def _open_stream(request):
    """The stream of the request's user, None when where their log ends
    cannot be read.

    A stream that does not know where it starts can promise nothing about
    what it sends: the page is told to ask again rather than handed a part.
    """
    try:
        return UserStream(request.user, _incoming_cursor(request))
    except Exception:
        logger.exception(
            "Failed to read where the log of user %s ends", request.user.id
        )
        return None


def _access_stands(request):
    """Whether whoever opened this stream would still be let in.

    Access is checked when a stream opens, and a stream runs for half an
    hour: what vouched for its user is asked again, read afresh. The account
    must still be active, and the session must still exist and still be this
    user's, as Django judges it on each request: gone on a sign-out, void
    once the password changes.

    Read only. ``django.contrib.auth.get_user`` flushes a session it refuses
    and re-keys one signed with a former secret, which is a request's to do,
    with a response to carry the new cookie.
    """
    user = get_user_model().objects.filter(pk=request.user.pk, is_active=True).first()
    if user is None:
        return False
    session = getattr(request, "session", None)
    if session is None or not session.session_key:
        # Nothing but the account vouched for this request.
        return True
    stored = type(session)(session.session_key)
    if stored.get(SESSION_KEY) != str(user.pk):
        return False
    signed = stored.get(HASH_SESSION_KEY)
    return bool(signed) and any(
        constant_time_compare(signed, valid)
        for valid in (
            user.get_session_auth_hash(),
            *user.get_session_auth_fallback_hash(),
        )
    )


def _may_go_on(request):
    """``_access_stands``, a failure to tell counting as no: the browser
    opens the stream again, and that request is judged like any other."""
    try:
        return _access_stands(request)
    except Exception:
        logger.exception(
            "Could not tell whether the stream of user %s may go on", request.user.pk
        )
        return False


def _emit(slug, event, position):
    """Format one event of provider *slug*, naming where a page resumes."""
    SSE_EVENTS_EMITTED.labels(provider=slug, event=event["type"]).inc()
    return _format_sse(event, position)


@require_GET
def stream_snapshot(request):
    """The events a stream opens with, for a page that opens none.

    A shared worker holds one stream for all the tabs of a browser (sse.js).
    A tab that joins it later was not there for the initial events - the unread
    counts, the generations under way - and nothing sends them again, so it
    asks for them here. A tab coming back to a stream it had left (bfcache,
    frozen tab) sends the cursor it stopped at and is given what was queued
    since, as a stream of its own reopened there would have given it.

    ``complete`` is false when a provider or the log could not be read, with
    no event at all when it is where the log ends that could not be. The
    page then keeps its cursor and asks again: taking the stream's position
    for its own would skip what was not read.
    """
    if not request.user.is_authenticated or _shows_another_user(request):
        return HttpResponse(status=403)

    # A stream builds its events once the middlewares have left: in UTC and in
    # the instance's language. The same here, or a tab joining late would read
    # other values than the stream sent the others.
    events, complete = [], False
    with timezone.override(None), translation.override(settings.LANGUAGE_CODE):
        stream = _open_stream(request)
        if stream is not None:
            events = [event for _slug, event, _position in stream.open()]
            complete = not stream.failed

    response = HttpResponse(
        orjson.dumps({"events": events, "complete": complete}),
        content_type="application/json",
    )
    response["Cache-Control"] = "private, no-cache"
    return response


def _event_stream(request):
    """The body of a stream: what it opens with, then each event as it comes."""
    hub = get_hub()
    user = request.user
    stream = _open_stream(request)
    if stream is None:
        # An empty body: the browser opens the stream again by itself.
        return

    # Subscribed before the initial events are built: a notification sent
    # meanwhile is then looked at right after them instead of being missed.
    subscription = hub.subscribe(user.id)
    SSE_CONNECTIONS.inc()
    try:
        for slug, event, position in stream.open():
            yield _emit(slug, event, position)

        start_time = time.monotonic()
        last_keepalive = start_time
        next_tick = start_time + _TICK_SECONDS
        next_access_check = start_time + _ACCESS_CHECK_SECONDS

        while True:
            now = time.monotonic()
            if now - start_time > _MAX_CONNECTION_SECONDS:
                SSE_FORCED_RECONNECTS.labels(transport=hub.transport).inc()
                return

            # A stream spends most of its life waiting here: its database
            # connection goes back to the pool first, or a handful of open
            # tabs would hold every connection of the worker.
            close_old_connections()
            # Blocks until a notification comes (gevent-friendly).
            notified = subscription.wait(timeout=max(0.0, next_tick - now))
            now = time.monotonic()

            # Before anything more is sent: a stream outlives the sign-out or
            # the disabling of its account by a minute at most.
            if now >= next_access_check:
                if not _may_go_on(request):
                    SSE_ACCESS_ENDED.inc()
                    return
                next_access_check = now + _ACCESS_CHECK_SECONDS

            if now - last_keepalive >= 15:
                yield ":keepalive\n\n"
                last_keepalive = now

            # A tick is due on its own time, however often notifications
            # come: a busy conversation would otherwise keep the providers
            # that follow the clock (presence) from ever being looked at.
            tick = not notified or now >= next_tick
            if tick:
                next_tick = now + _TICK_SECONDS

            SSE_PUBSUB_MESSAGES.inc(len(notified))
            for slug, event, position in stream.advance(notified, tick=tick):
                yield _emit(slug, event, position)
    finally:
        subscription.close()
        SSE_CONNECTIONS.dec()
