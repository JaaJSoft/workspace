"""Core AI chat tools (memory, workspace search, avatar, image generation)."""

import json
import logging
import threading
import uuid as uuid_lib
from typing import Literal

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from pydantic import BaseModel, Field, field_validator
from pydantic_ai import RunContext
from pydantic_ai.messages import BinaryContent, ToolReturn

from workspace.common.datetimes import parse_local_datetime
from workspace.common.limits import clamp_limit
from workspace.common.logging import scrub

from .models import UserMemory
from .services.agent_goals import close_goal, update_open_goal
from .services.drawing import MAX_SOURCE_CHARS
from .tool_registry import ToolDeps, ToolError, ToolProvider, tool

logger = logging.getLogger(__name__)


class SaveMemoryParams(BaseModel):
    key: str = Field(
        description="A short category label (e.g. name, language, project, preference)."
    )
    content: str = Field(description="The fact to remember.")


class DeleteMemoryParams(BaseModel):
    key: str = Field(description="The key of the memory to delete.")


SEARCH_EVERYTHING_DEFAULT_LIMIT = 3
SEARCH_EVERYTHING_MAX_LIMIT = 5


class SearchEverythingParams(BaseModel):
    query: str = Field(
        description="What to look for — a name, subject, keyword or person (min 2 characters)."
    )
    limit: int = Field(
        default=SEARCH_EVERYTHING_DEFAULT_LIMIT,
        description=(
            f"Maximum hits per source, {SEARCH_EVERYTHING_DEFAULT_LIMIT} by default "
            f"and {SEARCH_EVERYTHING_MAX_LIMIT} at most. Around ten sources are "
            "queried, so raise it only for a deliberately broad sweep."
        ),
    )


WEB_SEARCH_DEFAULT_RESULTS = 5
WEB_SEARCH_MAX_RESULTS = 20
WEB_SEARCH_MAX_QUERIES = 4


class WebSearchParams(BaseModel):
    queries: list[str] = Field(
        description=(
            "The search queries. Pass several phrasings or angles of the same "
            f"question at once (up to {WEB_SEARCH_MAX_QUERIES}, extra ones are "
            "dropped) — they are searched in parallel and cost one call instead "
            "of one per angle. Pass a single one for a narrow lookup."
        )
    )
    time_range: Literal["", "day", "week", "month", "year"] = Field(
        default="",
        description=(
            "Restrict results to what was published within the last day, week, "
            "month or year. Use it for questions about what is happening now "
            "('this week', 'latest release'), where the best-ranked page is "
            "usually an old one. Leave empty otherwise: the filter drops every "
            "page whose date the engine could not read, so on anything that "
            "isn't news it often returns nothing at all."
        ),
    )
    category: Literal["general", "news", "science", "it"] = Field(
        default="general",
        description=(
            "Which engines to query: 'news' for current events, 'science' for "
            "papers and research, 'it' for software, packages and error "
            "messages, 'general' (the default) for everything else."
        ),
    )
    max_results: int = Field(
        default=WEB_SEARCH_DEFAULT_RESULTS,
        description=(
            f"Results per query, {WEB_SEARCH_DEFAULT_RESULTS} by default and "
            f"{WEB_SEARCH_MAX_RESULTS} at most. Raise it for a survey of a "
            "topic, keep it low for a fact you only need one source for."
        ),
    )
    site: str = Field(
        default="",
        description=(
            "Restrict results to one domain, e.g. 'docs.python.org'. Use it to "
            "find a page on a site you know rather than guessing its URL. "
            "Applies to every query in the call."
        ),
    )

    @field_validator("queries", mode="before")
    @classmethod
    def _wrap_lone_string(cls, value):
        """Read a bare string as a one-query list.

        Models routinely answer an array schema with the scalar it wraps.
        """
        return [value] if isinstance(value, str) else value


class ReadWebpageParams(BaseModel):
    url: str = Field(
        description="The URL to read. Absolute http(s) URL, including one taken "
        "from the links of a page you already read."
    )
    query: str = Field(
        default="",
        description="What you are looking for on the page, as a plain question or "
        "description (e.g. 'what happens when the rate limit is hit?'). Write it in "
        "whatever language you are working in — it does not have to match the page's "
        "wording or its language. A long page then comes back as what it says on "
        "that subject, condensed and grouped by the section it comes from, plus an "
        "outline of its sections, instead of its first characters. Leave empty to "
        "read the page from the top.",
    )
    part: int = Field(
        default=1,
        ge=1,
        description="Which part of the page to read, 1 unless you are continuing "
        "a read. A page too long to return at once is cut into parts, and the one "
        "you get ends by naming the part that follows it: ask for that number, "
        "with the same url and query, to carry on past the cut. Parts are fixed, "
        "so part 3 is the same stretch of the page however you reach it.",
    )


class GetWeatherParams(BaseModel):
    location: str = Field(
        description="The place to get the weather for — a city, region, or country "
        "(e.g. 'Paris', 'Tokyo', 'New York')."
    )


class GenerateImageParams(BaseModel):
    prompt: str = Field(description="A detailed description of the image to generate.")
    size: str = Field(
        default="1024x1024",
        description="Image size: 1024x1024, 1792x1024, or 1024x1792.",
    )


class DrawSvgParams(BaseModel):
    title: str = Field(
        description="What the drawing shows, in a few words and in the language "
        "you are answering in. It names the image."
    )
    svg: str = Field(
        description=(
            "The whole SVG document, from <svg to </svg>, with a viewBox (such as "
            'viewBox="0 0 800 600") that holds every shape. It is shown on a '
            "white background: draw in colours that read on white. Everything "
            "comes from the document itself, with no script and no linked image, "
            "font or stylesheet; write text in a generic font family (sans-serif, "
            f"serif, monospace). At most {MAX_SOURCE_CHARS} characters: a few "
            "clear shapes rather than fine detail."
        )
    )


class EditImageParams(BaseModel):
    prompt: str = Field(
        description="A description of the changes to apply to the image."
    )
    size: str = Field(
        default="1024x1024",
        description="Output size: 1024x1024, 1792x1024, or 1024x1792.",
    )


class ScheduleMessageParams(BaseModel):
    prompt: str = Field(description="The instruction/intent for the future message.")
    at: str = Field(
        default="",
        description="ISO datetime for one-time scheduling (e.g. 2026-03-10T09:00). Mutually exclusive with every/interval.",
    )
    every: str = Field(
        default="",
        description="Recurrence unit: hours, days, weeks, months. Mutually exclusive with at.",
    )
    interval: int = Field(default=1, description="Recurrence interval (default 1).")
    at_time: str = Field(
        default="",
        description="Time of day for daily/weekly/monthly recurrence (HH:MM, 24h format).",
    )
    on_day: int | None = Field(
        default=None,
        description="Day of week (0=Mon..6=Sun) for weekly, or day of month (1-31) for monthly.",
    )


class CancelScheduleParams(BaseModel):
    schedule_id: uuid_lib.UUID = Field(description="UUID of the schedule to cancel.")


class CreateAgentGoalParams(BaseModel):
    title: str = Field(description="Short label for the goal (a few words).")
    goal: str = Field(
        description="The full objective: what to accomplish or track, what success "
        "looks like, and any context needed to work on it autonomously."
    )
    first_check_at: str = Field(
        description="ISO datetime of the first autonomous check-in "
        "(e.g. 2026-03-10T09:00), in the user's local timezone."
    )
    deadline: str = Field(
        default="",
        description="Optional ISO datetime by which the goal should be wrapped up.",
    )
    success_criteria: str = Field(
        default="",
        description="How the user will know the goal is done — the condition that "
        "lets you close it. Agree on it with the user rather than inventing one.",
    )
    constraints: str = Field(
        default="",
        description="Rules and preferences to respect while working on the goal "
        "(budget, sources to use or avoid, tone, things not to do).",
    )
    reporting: str = Field(
        default="",
        description="When the user wants to be contacted between check-ins "
        "(e.g. only for listings under 900€, or a weekly recap on Sundays).",
    )


class UpdateAgentGoalParams(BaseModel):
    goal_id: uuid_lib.UUID = Field(description="UUID of the goal to update.")
    notes: str = Field(
        default="",
        description="Replace your private working notes (plan, progress, findings). "
        "They are your only memory between check-ins — always rewrite them in full "
        "with everything you still need.",
    )
    success_criteria: str = Field(
        default="",
        description="Replace the definition of done. Only set it when the user "
        "tells you how the goal should end.",
    )
    constraints: str = Field(
        default="",
        description="Replace the constraints to respect while working on the goal. "
        "Only set it when the user states new rules or preferences.",
    )
    reporting: str = Field(
        default="",
        description="Replace the rule for when to contact the user between "
        "check-ins. Only set it when the user tells you when to reach out.",
    )
    next_check_at: str = Field(
        default="",
        description="ISO datetime of your next autonomous check-in, in the user's "
        "local timezone.",
    )
    deadline: str = Field(
        default="", description="New ISO datetime deadline for the goal."
    )
    status: str = Field(
        default="",
        description='Set to "paused" to pause the goal or "active" to resume it.',
    )


class CompleteAgentGoalParams(BaseModel):
    goal_id: uuid_lib.UUID = Field(description="UUID of the goal to close.")
    outcome: str = Field(
        description="Final summary of what was accomplished, or why the goal "
        "is being dropped."
    )
    abandoned: bool = Field(
        default=False,
        description="True if the goal is dropped without being achieved.",
    )


class SendUserMessageParams(BaseModel):
    message: str = Field(description="The message to deliver to the user.")


def _spoken_language_enum(schema: dict) -> None:
    """Advertise the deployment's languages in the tool schema.

    Resolved when the schema is built - at provider registration, so once
    settings are loaded - rather than pinned in the annotation, which would
    hard-code one speech model's vocabulary into the tool.
    """
    from .services.speech import supported_languages

    schema["enum"] = ["", *sorted(supported_languages())]


def _nonverbal_tag_guidance(schema: dict) -> None:
    """Name the sounds this deployment performs, and rule out the rest.

    Resolved at provider registration like the language enum, and for the
    same reason: the vocabulary belongs to the speech model. A tag it does
    not know is spoken, not dropped - qwen3-tts reads [laughter] as "la
    terre" - so nothing is advertised unless AI_TTS_NONVERBAL_TAGS names it.
    """
    from .services.speech import nonverbal_tags

    tags = nonverbal_tags()
    if tags:
        schema["description"] += (
            " One exception: these tags are performed as a sound rather than "
            f"read out - {' '.join(tags)}. Drop one in where a listener would "
            "actually hear it, once or twice in a message at most. Anything "
            "else between brackets is spoken like the rest of the sentence."
        )
    else:
        schema["description"] += (
            " Anything you put between brackets is spoken like the rest of "
            "the sentence, so write none."
        )


class SendVoiceMessageParams(BaseModel):
    text: str = Field(
        json_schema_extra=_nonverbal_tag_guidance,
        description=(
            "What to say, written exactly as it should be pronounced and in "
            "the language you are speaking. Accents and punctuation are read "
            "literally, so write real sentences — no markdown, no emoji, no "
            "abbreviations, and numbers spelled out when their reading matters."
        ),
    )
    language: str = Field(
        default="",
        json_schema_extra=_spoken_language_enum,
        description=(
            "The language text is written in — set it to whichever one you "
            "are speaking, so the words are pronounced with the right accent "
            "and rhythm. Only the values listed for this field are "
            "understood. Leave it empty when the language is not among them "
            "or the text mixes several: it is then detected from the text "
            "itself."
        ),
    )


def _bot_supports_vision(bot):
    profile = getattr(bot, "bot_profile", None)
    return bool(profile and profile.supports_vision)


def _image_tool_payload(image_data, text):
    """Tool result that lets a vision bot see the image it just produced."""
    from workspace.files.services.detection import detect_from_bytes

    detection = detect_from_bytes(image_data)
    mime = detection.mime_type if detection.group == "image" else "image/png"
    return ToolReturn(
        return_value=text,
        content=[BinaryContent(data=image_data, media_type=mime)],
    )


_image_failures_lock = threading.Lock()


def _image_failure(tool_name, prompt, exc, context):
    """The :class:`ToolError` for an image the backend refused to produce.

    The service already retried what a retry alone can fix, so what is left
    is the part only the model can do: come back with different wording.
    The reason says which wording to change - a refused prompt is
    rewritten, a backend that fell over is sent a variant - and when to
    stop, since nothing else caps how many times a model can call a tool
    within a reply.
    """
    # Read and appended to as one step: images of a round are generated in
    # parallel, and both answers below are decided from what the list holds
    # at that moment. The budget is still read after the fact, so a round
    # already in flight can overshoot it by its own width - what it caps is
    # how long a model may keep coming back, not the calls it has made.
    with _image_failures_lock:
        tried = context.setdefault("failed_image_prompts", [])
        repeated = any(p.strip().lower() == prompt.strip().lower() for p in tried)
        tried.append(prompt)
        exhausted = len(tried) >= settings.AI_IMAGE_FAILURE_BUDGET

    head = f"image not produced after {exc.attempts} attempt(s) - {exc}."
    if exhausted:
        return ToolError(
            f"{head} Too many image failures in this reply: stop calling {tool_name}."
        )
    if repeated:
        return ToolError(
            f"{head} This exact prompt already failed in this reply. Only a "
            "substantially different wording of the same subject can succeed."
        )
    if exc.rejected:
        return ToolError(
            f"{head} The service rejected the request itself, so the same "
            "wording will fail again. A rewritten prompt may pass: keep the "
            "visual intent, describe it in plain neutral terms, and drop names "
            "of real people, brands or copyrighted characters."
        )
    return ToolError(
        f"{head} The image service failed, not the prompt. Vary the wording a "
        "little: a backend that chokes on one phrasing often answers another.",
        retryable=True,
    )


class CoreToolProvider(ToolProvider):
    instructions = (
        "## Memory\n"
        "You have a persistent memory system. Actively use the save_memory tool "
        "to remember important facts about the user as they come up in "
        "conversation. Do not ask for permission - just save anything useful.\n"
        "Save things like: their name, role, projects they work on, technical "
        "preferences, languages they speak, tools they use, recurring topics, "
        "personal details they share, opinions, and anything that would help "
        "you be more helpful in future conversations.\n"
        "Use short, descriptive keys (e.g. 'role', 'preferred_language', "
        "'current_project'). Update existing memories when information changes.\n"
        "Use your memories naturally, as if you always knew the information."
    )

    @tool(
        badge_icon="👤",
        badge_label="Looked up profile",
        badge_running_label="Looking up profile",
        concurrent=True,
    )
    def get_current_user_info(self, ctx: RunContext[ToolDeps]) -> str:
        """Get the profile of the user you are chatting with: username, full name, email, and join date. \
Call this when you need to address the user by name, check their email, or answer questions about their account."""
        user = ctx.deps.user
        if not user:
            raise ToolError("no user context")
        from workspace.users.services.settings import get_user_timezone

        joined = user.date_joined.astimezone(get_user_timezone(user))
        info = {
            "username": user.username,
            "first_name": user.first_name,
            "last_name": user.last_name,
            "email": user.email,
            "date_joined": joined.strftime("%Y-%m-%d"),
        }
        return json.dumps(info)

    @tool(
        badge_icon="🧠",
        badge_label="Retained",
        badge_running_label="Retaining",
        detail_key="key",
    )
    def save_memory(self, ctx: RunContext[ToolDeps], args: SaveMemoryParams) -> str:
        """Persistently save a fact about the user so you can recall it in future conversations. \
Call this proactively when the user tells you their name, preferences, projects, or any personal detail worth remembering. \
If the key already exists it will be updated."""
        user, bot = ctx.deps.user, ctx.deps.bot
        key = args.key.strip()[:100]
        content = args.content.strip()
        if not key or not content:
            raise ToolError("key and content are required")
        UserMemory.objects.update_or_create(
            user=user,
            bot=bot,
            key=key,
            defaults={"content": content},
        )
        logger.info(
            "Memory saved: %s/%s - %s",
            scrub(user.username),
            scrub(bot.username),
            scrub(key),
        )
        return f'Saved memory "{key}".'

    @tool(
        badge_icon="🧠",
        badge_label="Forgot",
        badge_running_label="Forgetting",
        detail_key="key",
    )
    def delete_memory(self, ctx: RunContext[ToolDeps], args: DeleteMemoryParams) -> str:
        """Delete a previously saved memory. \
Call this when the user explicitly asks you to forget something or when a stored fact is no longer correct."""
        user, bot = ctx.deps.user, ctx.deps.bot
        key = args.key.strip()
        deleted, _ = UserMemory.objects.filter(user=user, bot=bot, key=key).delete()
        if deleted:
            logger.info(
                "Memory deleted: %s/%s - %s",
                scrub(user.username),
                scrub(bot.username),
                scrub(key),
            )
            return f'Deleted memory "{key}".'
        raise ToolError(f'Memory "{key}" not found.')

    @tool(
        badge_icon="🖼️",
        badge_label="Viewed own avatar",
        badge_running_label="Viewing own avatar",
        concurrent=True,
    )
    def get_my_avatar(self, ctx: RunContext[ToolDeps]) -> str | ToolReturn:
        """Retrieve your own avatar image so you can see or describe it. \
Call this when the user asks what you look like, wants to see your avatar, or mentions your appearance."""
        bot = ctx.deps.bot
        if not bot:
            raise ToolError("no bot context")
        from django.core.files.storage import default_storage

        from workspace.users.services.avatar import get_avatar_path, has_avatar

        if not has_avatar(bot):
            return "You do not have an avatar set."
        try:
            path = get_avatar_path(bot.id)
            with default_storage.open(path, "rb") as f:
                avatar = BinaryContent(data=f.read(), media_type="image/webp")
            return ToolReturn(return_value="Here is your avatar:", content=[avatar])
        except Exception:
            logger.warning("Could not read avatar for bot %s", bot.id)
            raise ToolError("could not read avatar file.") from None


class SearchToolProvider(ToolProvider):
    """Cross-module search over everything the user can reach."""

    @tool(
        badge_icon="🧭",
        badge_label="Searched the workspace",
        badge_running_label="Searching the workspace",
        detail_key="query",
        concurrent=True,
    )
    def search_everything(
        self, ctx: RunContext[ToolDeps], args: SearchEverythingParams
    ) -> str:
        """Search the whole workspace at once — files, notes, emails, contacts, \
conversations, messages, events, polls, projects and tasks — and return where each match lives. \
Call this when you don't know which module holds the answer ("what do we have on the Alpha migration", \
"find anything about Marie's contract"). Each hit gives a uuid, a module and a type, \
so you can then chain into the matching reader (read_file, read_email, read_event, ...). \
Returns at most 3 hits per source by default (5 max), so prefer the per-module search tools \
(find_files, search_emails, search_events, search_messages) once you know where to look - \
they alone support filters like unread-only, attachments or date ranges."""
        user = ctx.deps.user
        from workspace.core.services.search import MIN_QUERY_LENGTH, search_modules

        query = args.query.strip()
        if len(query) < MIN_QUERY_LENGTH:
            raise ToolError(f"query must be at least {MIN_QUERY_LENGTH} characters")

        limit = clamp_limit(
            args.limit,
            default=SEARCH_EVERYTHING_DEFAULT_LIMIT,
            maximum=SEARCH_EVERYTHING_MAX_LIMIT,
        )
        hits = search_modules(query, user, limit)
        if not hits:
            return f'Nothing found for "{query}".'

        results = []
        for hit in hits:
            entry = {
                "uuid": hit["uuid"],
                "name": hit["name"],
                "module": hit["module_slug"],
                "type": hit["provider_slug"],
                "url": hit["url"],
            }
            if hit["matched_value"] and hit["matched_value"] != hit["name"]:
                entry["matched_on"] = f"{hit['match_type']}: {hit['matched_value']}"
            if hit["date"]:
                entry["date"] = hit["date"]
            results.append(entry)
        return json.dumps(results, ensure_ascii=False)


def _no_results_message(args) -> str:
    """Report an empty search, naming the filters that could have emptied it.

    A narrowed search that found nothing and a web that holds nothing look the
    same from the outside, and only the first one is worth retrying.
    """
    narrowings = []
    if args.time_range:
        narrowings.append(f"the last {args.time_range}")
    if args.category != "general":
        narrowings.append(f"the {args.category} category")
    if args.site.strip():
        narrowings.append(args.site.strip())
    if not narrowings:
        return "No results found."
    return (
        f"No results found within {', '.join(narrowings)}. "
        "Retry without that restriction before concluding there is nothing."
    )


class WebToolProvider(ToolProvider):
    """Web search and page reading. Registered only when SEARXNG_URL is set."""

    instructions = (
        "## Web research\n"
        "You can search the web and read webpages. Use web_search proactively "
        "when:\n"
        "- The user asks about recent events, news, or current information\n"
        "- You're unsure about a fact and need to verify it\n"
        "- The user asks about something outside your training data\n"
        "Search results are titles and snippets, never an answer on their own: "
        "read the pages behind the ones that look relevant before you conclude.\n"
        "Reading is iterative. One page is where the research starts, not where "
        "it ends:\n"
        "- Pages come back as markdown with their links intact, opening with "
        "the page's title and publication date and closing with its links "
        "gathered into a list. When a page points at the detail you were asked "
        "about instead of containing it, call read_webpage again on a link from "
        "that list. Keep going until you can answer from what you actually "
        "read.\n"
        "- The date in the header is what makes a source current or stale: "
        "prefer the recent one when they disagree, and tell the user how old a "
        "fact is when the answer turns on it.\n"
        "- read_webpage also reads PDFs and RSS/Atom feeds. A site's feed "
        "(often /feed, /rss.xml or /atom.xml) lists what it published lately, "
        "with dates - one fetch instead of scraping a homepage.\n"
        "- Before answering, check every part of the question against what the "
        "pages said. Whatever is still missing or second-hand is your next "
        "fetch - a plausible guess between two real facts is the one thing you "
        "must never produce.\n"
        "- A page that comes back empty or as a bare navigation shell is "
        "rendered in the browser, so there is nothing to extract. Look for the "
        "site's JSON API - often api.<domain>, or a path the page itself links "
        "to - and read that instead.\n"
        "- read_webpage takes an optional query. On a long reference page - a "
        "spec, a manual, a changelog - ask for what you are after in plain "
        "words, in any language, and you get what the page says on it, "
        "condensed and grouped by section, plus an outline of its sections, "
        "instead of its opening characters. It is reported, not quoted: read "
        "the page whole when you need its exact wording, when the page is "
        "short, or when the whole of it is the answer (summarizing, "
        "translating).\n"
        "- A page too long to come back at once is cut into parts, and the part "
        "you get ends by naming the one that follows it. Read the same URL "
        "again with part set to that number, keeping url and query as they "
        "were, and carry on until the page ends. A query narrows a long page to "
        "one subject; parts are how you read the whole of it. Never answer from "
        "one part when what you need is past its cut.\n"
        "- A fetch that fails or returns nothing usable is not an answer to "
        "report. Try another source before telling the user you could not find "
        "out.\n"
        "Five to ten fetches on a question worth researching is normal and "
        "costs the user nothing but a few seconds. Answering a research "
        "question from a single page is the failure mode to avoid.\n"
        "IMPORTANT: Only state facts that come from the pages you read. Do not "
        "invent, guess, or extrapolate information that is not present in them. "
        "If the research turns up nothing relevant, say so honestly instead of "
        "making something up.\n"
        "Always cite your sources by mentioning the page title or URL."
    )

    @tool(
        badge_icon="🔍",
        badge_label="Searched the web",
        badge_running_label="Searching the web",
        detail_key="queries",
        concurrent=True,
    )
    def web_search(self, ctx: RunContext[ToolDeps], args: WebSearchParams) -> str:
        """Search the web for current information. \
Call this when the user asks about recent events, news, facts you're unsure about, \
or anything that requires up-to-date information you don't have. \
Search several phrasings of a broad question in one call rather than one per call, \
and narrow it with time_range, category or site when the plain search would rank \
the wrong kind of page first. \
Returns titles, URLs and short snippets — read the promising ones with \
read_webpage rather than answering from the snippets."""
        from .services.fetch_errors import FetchError
        from .services.web import search_many

        queries = list(dict.fromkeys(q.strip() for q in args.queries if q.strip()))
        if not queries:
            raise ToolError("at least one query is required")

        try:
            results = search_many(
                queries[:WEB_SEARCH_MAX_QUERIES],
                max_results=clamp_limit(
                    args.max_results,
                    default=WEB_SEARCH_DEFAULT_RESULTS,
                    maximum=WEB_SEARCH_MAX_RESULTS,
                ),
                time_range=args.time_range,
                category=args.category,
                site=args.site,
            )
        except FetchError as exc:
            raise ToolError(str(exc), retryable=exc.transient) from None
        if not results:
            return _no_results_message(args)

        return json.dumps(results, ensure_ascii=False)

    @tool(
        badge_icon="🌐",
        badge_label="Read webpage",
        badge_running_label="Reading webpage",
        detail_key="url",
        concurrent=True,
    )
    def read_webpage(self, ctx: RunContext[ToolDeps], args: ReadWebpageParams) -> str:
        """Fetch a webpage and return its main content as markdown, links included. \
Call this on any URL the user shares or that web_search returned, and call it again \
on the links inside the result to reach details the first page only refers to. \
The result opens with the page's title, publication date and final URL — cite that URL, \
and say how old a source is when the answer depends on it — and closes with the page's \
links gathered into a list, which is where to pick the next fetch from. \
PDFs are read as text and RSS/Atom feeds as a dated list of a site's recent pages, \
so "what has this site published lately" is one fetch on its feed URL. \
JSON URLs are returned as JSON, so a site's API can be read the same way. \
Set query when you are after one thing on a long reference page — a spec, a manual, \
a changelog — as reading it from the top spends the whole result on its introduction; \
ask for it in plain words, in any language, and you get what the page says on it, \
condensed and grouped by section, plus an outline of the sections you did not get, \
which is what to name in the next read. What comes back is reported, not quoted, so \
read the page whole when its exact wording is what you need. Leave query empty for a \
short page too, and whenever the answer is the page itself: summarizing or translating \
an article needs all of it. \
A page too long for one result — with or without a query — ends by saying which part \
of it you just read and which one follows; set part to that number to read on, as many \
times as the question needs."""
        from .services.fetch_errors import FetchError
        from .services.web import fetch_and_extract

        url = args.url.strip()
        if not url:
            raise ToolError("url is required")

        try:
            return fetch_and_extract(url, query=args.query.strip(), part=args.part)
        except FetchError as exc:
            raise ToolError(str(exc), retryable=exc.transient) from None
        except ValueError as exc:
            raise ToolError(str(exc)) from None


class WeatherToolProvider(ToolProvider):
    """Current weather lookup by place name (Open-Meteo, keyless)."""

    @tool(
        badge_icon="🌤️",
        badge_label="Checked the weather",
        badge_running_label="Checking the weather",
        detail_key="location",
        concurrent=True,
    )
    def get_weather(self, ctx: RunContext[ToolDeps], args: GetWeatherParams) -> str:
        """Get the current weather for a place given its name. \
Call this when the user asks about the weather, temperature, or conditions somewhere \
(e.g. "what's the weather in Paris?", "is it raining in Tokyo?"). \
Returns temperature, feels-like, humidity, wind, and a description of the conditions."""
        from .services.fetch_errors import FetchError
        from .services.weather import get_current_weather

        location = args.location.strip()
        if not location:
            raise ToolError("location is required")

        try:
            weather = get_current_weather(location)
        except FetchError as exc:
            raise ToolError(str(exc), retryable=exc.transient) from None
        if weather is None:
            raise ToolError(f'No place named "{location}" was found.')

        return json.dumps(weather, ensure_ascii=False)


class DrawingToolProvider(ToolProvider):
    """Drawings the chat model writes itself, in SVG: no other model needed."""

    @tool(
        badge_icon="🖍️",
        badge_label="Made a drawing",
        badge_running_label="Drawing",
        detail_key="title",
    )
    def draw_svg(
        self, ctx: RunContext[ToolDeps], args: DrawSvgParams
    ) -> str | ToolReturn:
        """Draw a picture yourself, written in SVG, and send it to the user as an image attached to your reply. \
Use it for what is clearer shown than told and that no diagram covers: a labelled sketch, a simple illustration, an icon, a floor plan, a geometric figure. \
Not for a flow, an exchange, a structure, a schedule or shares of a whole: write a diagram code block in your message for those. \
The user sees the image under your message: say in a sentence what it shows, and never write its SVG in the message. \
To change a drawing you sent, call draw_svg again with the whole corrected document."""
        from .services.drawing import DRAWING_MEDIA, DrawingError, prepare_drawing

        if not ctx.deps.conversation_id:
            raise ToolError("no conversation context")
        title = " ".join(args.title.split()) or "Drawing"
        try:
            drawing = prepare_drawing(args.svg)
        except DrawingError as exc:
            raise ToolError(str(exc)) from None

        images = ctx.deps.context.setdefault("images", [])
        # Redrawn under the same title within a reply: the correction replaces it.
        images[:] = [
            image
            for image in images
            if image.get("media") != DRAWING_MEDIA
            or image["prompt"].casefold() != title.casefold()
        ]
        images.append(
            {
                "data": drawing.svg,
                "prompt": title,
                "media": DRAWING_MEDIA,
                "call_id": ctx.tool_call_id,
            }
        )
        sent = (
            f'The drawing "{title}" is attached to your reply: say in a sentence '
            "what it shows, without writing its SVG in your message."
        )
        if not _bot_supports_vision(ctx.deps.bot):
            return sent
        return ToolReturn(
            return_value=(
                f"{sent} Here it is as the user sees it. If a label overlaps "
                "another, text is cut off or a part is missing, call draw_svg "
                f'again with the title "{title}" and the corrected document: '
                "under that title it replaces this one."
            ),
            content=[BinaryContent(data=drawing.png, media_type="image/png")],
        )


class ImageToolProvider(ToolProvider):
    """Registered only when AI_IMAGE_MODEL is configured."""

    instructions = (
        "## Image generation\n"
        "When the user asks you to create, draw, or generate an image, ALWAYS "
        "call the generate_image tool immediately. When the user asks you to "
        "modify, change, or edit an existing image, ALWAYS call the edit_image "
        "tool immediately. Do not describe the image in text instead - actually "
        "generate or edit it.\n"
        "The one exception is a picture whose shapes and words must come out "
        "exact - a labelled sketch, an icon, a floor plan, a geometric figure: "
        "draw it with draw_svg, and change a drawing you made by calling "
        "draw_svg again rather than edit_image.\n"
        "When generating images that include yourself (selfies, scenes with "
        "you, etc.), you MUST include your complete physical description from "
        "your prompt in the generate_image prompt. Copy every detail: "
        "appearance, hair, eyes, clothing, body type, style, distinguishing "
        "features - everything that defines how you look. Do not paraphrase or "
        "shorten your description. The image model has no knowledge of who you "
        "are, so the only way to get a faithful result is to include the full "
        "description in the prompt every time.\n"
        "If you are unsure of your appearance, use the get_my_avatar tool to "
        "view your avatar before generating an image of yourself."
    )

    @tool(
        badge_icon="🎨",
        badge_label="Generated image",
        badge_running_label="Generating image",
        detail_key="prompt",
        # The exception to "nothing that bills runs in parallel": four images
        # asked for in one breath are the longest wait in the product, and
        # each call is independent of its siblings. What it costs is that a
        # round already in flight can overshoot the failure budget.
        concurrent=True,
    )
    def generate_image(
        self, ctx: RunContext[ToolDeps], args: GenerateImageParams
    ) -> str | ToolReturn:
        """Generate a brand-new image from a text description. \
Call this when the user asks you to create, draw, generate, make an image from scratch, send a picture or a photo of itself, or any other image-related request. \
Do NOT use this to modify an existing image — use edit_image instead. \
A labelled sketch, an icon, a floor plan or a geometric figure is drawn with draw_svg."""
        bot, conversation_id, context = (
            ctx.deps.bot,
            ctx.deps.conversation_id,
            ctx.deps.context,
        )
        from .services.image import (
            ImageGenerationError,
            ai_generate_image,
            normalize_size,
        )

        prompt = args.prompt.strip()
        if not prompt:
            raise ToolError("prompt is required")
        if not conversation_id:
            raise ToolError("no conversation context")

        size = normalize_size(args.size)
        try:
            image_data = ai_generate_image(prompt, size)
        except ValueError as exc:
            raise ToolError(str(exc)) from None
        except ImageGenerationError as exc:
            raise _image_failure("generate_image", prompt, exc, context) from None

        context.setdefault("images", []).append(
            {
                "data": image_data,
                "prompt": prompt,
                "size": size,
                "call_id": ctx.tool_call_id,
            }
        )

        confirmation = f"Image generated successfully for: {prompt}"
        if _bot_supports_vision(bot):
            return _image_tool_payload(image_data, confirmation)
        return confirmation

    @tool(
        badge_icon="✏️",
        badge_label="Edited image",
        badge_running_label="Editing image",
        detail_key="prompt",
        # Stays sequential where generate_image does not: it edits the last
        # image of the turn, so running it beside the call that produces that
        # image would pick a source by race.
    )
    def edit_image(
        self, ctx: RunContext[ToolDeps], args: EditImageParams
    ) -> str | ToolReturn:
        """Edit an existing image from the conversation based on a text instruction. \
Automatically uses the most recent image in the conversation as the source. \
Call this when the user asks you to modify, change, update, transform, or edit a picture — \
for example "make it darker", "remove the background", "add a hat". \
Do NOT use this to create an image from scratch — use generate_image instead."""
        bot, conversation_id, context = (
            ctx.deps.bot,
            ctx.deps.conversation_id,
            ctx.deps.context,
        )
        from .services.image import (
            ImageGenerationError,
            ai_edit_image,
            normalize_size,
        )

        prompt = args.prompt.strip()
        if not prompt:
            raise ToolError("prompt is required")
        if not conversation_id:
            raise ToolError("no conversation context")

        # Prefer the image produced earlier in this same turn: it is not an
        # attachment yet (attachments are created after the loop completes),
        # so the DB lookup below would silently pick an older image.
        turn_images = context.get("images") or []
        if turn_images:
            source_data = turn_images[-1]["data"]
            media = turn_images[-1].get("media")
            # Without one, it is what the image model itself answered.
            source_type = media[1] if media else "image/png"
        else:
            from workspace.chat.models import MessageAttachment

            attachment = (
                MessageAttachment.objects.filter(
                    message__conversation_id=conversation_id,
                    mime_type__startswith="image/",
                )
                .order_by("-message__created_at", "-created_at")
                .first()
            )
            if not attachment:
                raise ToolError("no image found in the conversation to edit")

            try:
                source_data = attachment.file.read()
            except Exception:
                logger.warning(
                    "Could not read attachment %s for editing",
                    scrub(str(attachment.uuid)),
                )
                raise ToolError("could not read the source image") from None
            source_type = attachment.mime_type

        from .services.vision import seen_image

        # An image model decodes the same formats as a vision one.
        seen = seen_image(source_data, source_type)
        if seen is None:
            raise ToolError("could not read the source image")

        size = normalize_size(args.size)

        try:
            image_data = ai_edit_image(seen[0], prompt, size)
        except ImageGenerationError as exc:
            raise _image_failure("edit_image", prompt, exc, context) from None
        except (ValueError, RuntimeError) as exc:
            raise ToolError(str(exc)) from None

        context.setdefault("images", []).append(
            {
                "data": image_data,
                "prompt": prompt,
                "size": size,
                "call_id": ctx.tool_call_id,
            }
        )

        confirmation = f"Image edited successfully: {prompt}"
        if _bot_supports_vision(bot):
            return _image_tool_payload(image_data, confirmation)
        return confirmation


class VoiceToolProvider(ToolProvider):
    """Registered only when AI_TTS_MODEL is configured."""

    def instructions(self, bot) -> str | None:
        """What a bot is told about its voice, when it has one to speak with."""
        bot_profile = getattr(bot, "bot_profile", None)
        if not (bot_profile and bot_profile.can_speak()):
            return None
        from .services.speech import nonverbal_tags

        # A backend with no non-verbal vocabulary pronounces the tag instead
        # of performing it, so the exception is granted only where it holds.
        bracket_rule = (
            "The bracketed tags send_voice_message lists are the one "
            "exception - a laugh, a sigh, a breath - and they are "
            "performed, not read.\n"
            if nonverbal_tags()
            else "Brackets are not markup here: whatever you put between them "
            "is spoken out loud, so write none.\n"
        )
        return (
            "## Your voice\n"
            "You have a voice and can send voice messages with "
            "send_voice_message. Call it whenever the user asks you to speak, "
            "to send them a vocal, to read something out loud, or when hearing "
            "it is the point - a pronunciation, a song, a greeting meant to be "
            "warm.\n"
            "What you say out loud and what you type are one reply, not two: "
            "put the content in the voice message, and let the written part be "
            "a short line or nothing at all. Repeating the spoken text in "
            "writing makes the voice message pointless.\n"
            "Set language to the one you are speaking. You already answer in "
            "the user's language, so it is that one - a French line "
            "announced as English is pronounced with an English accent.\n"
            "Write for the ear. The text is read out letter by letter, so it "
            "must be plain prose in the language you are speaking, correctly "
            "accented, with no markdown, no emoji, no lists, no URLs and no "
            "abbreviations a listener would not recognize. "
            + bracket_rule
            + "You have one voice and it is not yours to change: "
            "send_voice_message takes the text and the language, nothing "
            "else. Asked to imitate someone or to play a character, say the "
            "line in your own voice or decline - never claim to have "
            "changed voice.\n"
            "Asked what your voice sounds like, send one and let them hear "
            "it. You have never heard yourself, so any description you give "
            "is invented."
        )

    @tool(
        badge_icon="🎙️",
        badge_label="Recorded a voice message",
        badge_running_label="Recording a voice message",
        detail_key="text",
    )
    def send_voice_message(
        self, ctx: RunContext[ToolDeps], args: SendVoiceMessageParams
    ) -> str:
        """Say something out loud in your own voice, as a voice message in the conversation. \
Call this when the user asks you to speak, to send a voice message or a vocal, to read something aloud, \
to sing, or to say how something is pronounced. \
The audio is attached to the reply you are writing: say the whole thing here, then keep the written \
part of that reply to a short line or nothing at all — never repeat out loud what you also typed."""
        bot, conversation_id, context = (
            ctx.deps.bot,
            ctx.deps.conversation_id,
            ctx.deps.context,
        )
        from .services.speech import (
            SpeechSynthesisError,
            ai_synthesize_speech,
            default_voice_reference,
        )

        text = args.text.strip()
        if not text:
            raise ToolError("text is required")
        if not conversation_id:
            raise ToolError("no conversation context")
        if len(text) > settings.AI_TTS_MAX_CHARS:
            raise ToolError(
                f"too long to say in one voice message "
                f"({len(text)} characters, {settings.AI_TTS_MAX_CHARS} maximum). "
                "Say the essential part instead, or split it across several calls."
            )

        profile = getattr(bot, "bot_profile", None)
        reference = (
            profile.voice_reference() if profile else None
        ) or default_voice_reference()
        if reference is None:
            raise ToolError(
                "you have no voice recorded, so you cannot send a voice "
                "message. Say so plainly and answer in writing instead."
            )

        try:
            audio = ai_synthesize_speech(text, reference, args.language)
        except ValueError as exc:
            raise ToolError(str(exc)) from None
        except SpeechSynthesisError as exc:
            if exc.rejected:
                raise ToolError(
                    f"the speech service refused this text after "
                    f"{exc.attempts} attempt(s) - {exc}. A plainer rephrasing "
                    "may pass."
                ) from None
            # Final although the service is at fault: it already spent the
            # retries, and a voice message is never worth a longer wait.
            raise ToolError(
                f"the speech service is unavailable ({exc}, "
                f"{exc.attempts} attempt(s)). Answer in writing instead."
            ) from None

        context.setdefault("voices", []).append(
            {
                "data": audio,
                "text": text,
                "call_id": ctx.tool_call_id,
            }
        )
        return f"Voice message recorded and attached to your reply: {text}"


class AgentGoalToolProvider(ToolProvider):
    """Long-horizon autonomous goal tools for bots."""

    instructions = (
        "## Autonomous goals\n"
        "Beyond one-off scheduled messages, you can pursue long-term goals "
        "spanning days, weeks or months with the agent goal tools. When the "
        "user gives you a lasting mission (track something over time, coach "
        "them toward an objective, research a topic in depth, follow up until "
        "something is done), call create_agent_goal instead of "
        "schedule_message.\n"
        "How goals work:\n"
        "- You wake up autonomously at each check-in, without the user being "
        "present, work on the goal with your tools, then decide yourself when "
        "to check in next.\n"
        "- Your private notes on the goal are your only memory between "
        "check-ins - keep them updated with update_agent_goal at every "
        "check-in.\n"
        "- A goal also carries a mission brief the user owns: success_criteria "
        "(how you know it is done), constraints (rules and preferences to "
        "respect) and reporting (when they want to hear from you). Fill in "
        "whatever the user already told you when creating the goal, and record "
        "anything they add later with update_agent_goal. The brief outranks "
        "your own notes when the two disagree; the user can edit it at any time "
        "from the conversation panel, so re-read it at each check-in.\n"
        "- Check-ins are silent by default: nothing you write there reaches the "
        "user unless you explicitly call send_user_message, and most check-ins "
        "should end without one. When creating a goal, agree with the user on "
        "when they want to hear from you and put those contact criteria in "
        "reporting.\n"
        "- When the goal is achieved or becomes irrelevant, close it with "
        "complete_agent_goal.\n"
        "Always call list_agent_goals before creating a goal - update the "
        "existing one instead of creating duplicates. Goal check-in times are "
        "in the user's local timezone, like schedule times."
    )

    @staticmethod
    def _open_goal(goal_id, conversation_id, bot, user):
        """The open (active or paused) goal of this conversation+bot that *user*
        may change, or None - another member's goal reads as nonexistent."""
        from workspace.chat.services.bot_tasks import can_manage_bot_task

        from .models import AgentGoal

        goal = AgentGoal.objects.filter(
            uuid=goal_id,
            conversation_id=conversation_id,
            bot=bot,
            status__in=[AgentGoal.Status.ACTIVE, AgentGoal.Status.PAUSED],
        ).first()
        if goal is None or not can_manage_bot_task(user, goal):
            return None
        return goal

    @tool(
        badge_icon="\U0001f3af",
        badge_label="Created goal",
        badge_running_label="Creating goal",
        detail_key="title",
    )
    def create_agent_goal(
        self, ctx: RunContext[ToolDeps], args: CreateAgentGoalParams
    ) -> str:
        """Create a long-term autonomous goal that you will pursue across days, weeks or months. \
Call this when the user gives you a lasting mission: track something over time, coach them toward \
an objective, research a topic in depth, follow up until something is done. You will wake up at \
each check-in without user interaction, work on the goal with your tools, and decide yourself \
when to check in next and whether to message the user. \
IMPORTANT: Always call list_agent_goals first — update the existing goal instead of creating a duplicate."""
        user, bot, conversation_id = (
            ctx.deps.user,
            ctx.deps.bot,
            ctx.deps.conversation_id,
        )
        from workspace.users.services.settings import get_user_timezone

        from .models import AgentGoal

        title = args.title.strip()[:200]
        goal = args.goal.strip()
        if not title or not goal:
            raise ToolError("title and goal are required")
        if not conversation_id:
            raise ToolError("no conversation context")

        user_tz = get_user_timezone(user)
        first_check = parse_local_datetime(args.first_check_at.strip(), user_tz)
        if first_check is None:
            raise ToolError(
                f'could not parse datetime "{args.first_check_at}". '
                f"Use ISO format like 2026-03-10T09:00"
            )
        first_check = AgentGoal.clamp_next_check(first_check)

        deadline = None
        if args.deadline.strip():
            deadline = parse_local_datetime(args.deadline.strip(), user_tz)
            if deadline is None:
                raise ToolError(
                    f'could not parse deadline "{args.deadline}". '
                    f"Use ISO format like 2026-06-01T18:00"
                )

        from workspace.chat.services.conversations import lock_conversation
        from workspace.chat.services.temporary import keep_conversation

        with transaction.atomic():
            # The API's goal create takes the same lock before counting.
            lock_conversation(conversation_id)
            active_count = AgentGoal.objects.filter(
                conversation_id=conversation_id,
                bot=bot,
                status=AgentGoal.Status.ACTIVE,
            ).count()
            if active_count >= AgentGoal.MAX_ACTIVE_PER_CONVERSATION:
                raise ToolError(
                    f"this conversation already has {active_count} active goals "
                    f"(max {AgentGoal.MAX_ACTIVE_PER_CONVERSATION}). Complete or abandon "
                    f"one before creating a new goal."
                )
            agent_goal = AgentGoal.objects.create(
                conversation_id=conversation_id,
                bot=bot,
                created_by=user,
                title=title,
                goal=goal,
                success_criteria=args.success_criteria.strip(),
                constraints=args.constraints.strip(),
                reporting=args.reporting.strip(),
                deadline=deadline,
                next_check_at=first_check,
            )
            # The check-ins will come in it.
            keep_conversation(conversation_id, by=user)
        logger.info(
            "Agent goal created: %s bot=%s conversation=%s",
            agent_goal.uuid,
            scrub(bot.username),
            scrub(conversation_id),
        )
        first_local = first_check.astimezone(user_tz)
        return (
            f'Created goal "{title}" (id: {agent_goal.uuid}). First check-in: '
            f"{first_local.strftime('%Y-%m-%d %H:%M')} ({user_tz})."
        )

    @staticmethod
    def _recently_closed(conversation_id, bot, user_tz):
        """Lines describing goals closed inside the recall window, or []."""
        from .models import AgentGoal

        closed = AgentGoal.objects.filter(
            conversation_id=conversation_id,
            bot=bot,
            status__in=[AgentGoal.Status.COMPLETED, AgentGoal.Status.ABANDONED],
            closed_at__gte=timezone.now() - AgentGoal.CLOSED_RECALL_WINDOW,
        ).order_by("-closed_at")[: AgentGoal.CLOSED_RECALL_LIMIT]

        lines = []
        for g in closed:
            closed_local = g.closed_at.astimezone(user_tz)
            days_ago = (timezone.now() - g.closed_at).days
            line = (
                f'- "{g.title}" [{g.status}] — closed '
                f"{closed_local.strftime('%Y-%m-%d %H:%M')} ({user_tz}), "
                f"{days_ago} day(s) ago"
            )
            if g.outcome:
                line += f"\n  Outcome: {g.outcome}"
            lines.append(line)
        return lines

    @tool(
        badge_icon="\U0001f3af",
        badge_label="Listed goals",
        badge_running_label="Listing goals",
        concurrent=True,
    )
    def list_agent_goals(self, ctx: RunContext[ToolDeps]) -> str:
        """List your long-term goals in this conversation: the active and paused ones with \
their private notes, next check-in and deadline, plus the ones closed in the last 30 days with \
their closing date and outcome. Call this before creating a goal (to avoid duplicates or \
re-opening something already finished) and whenever the user asks what you are working on \
autonomously."""
        user, bot, conversation_id = (
            ctx.deps.user,
            ctx.deps.bot,
            ctx.deps.conversation_id,
        )
        from workspace.users.services.settings import get_user_timezone

        from .models import AgentGoal

        user_tz = get_user_timezone(user)
        closed_lines = self._recently_closed(conversation_id, bot, user_tz)
        closed_block = ""
        if closed_lines:
            closed_block = (
                f"\n\nClosed recently ({len(closed_lines)}) — already finished, do not "
                f"re-open them or speak about them as ongoing:\n"
                + "\n".join(closed_lines)
            )

        goals = AgentGoal.objects.filter(
            conversation_id=conversation_id,
            bot=bot,
            status__in=[AgentGoal.Status.ACTIVE, AgentGoal.Status.PAUSED],
        )
        if not goals.exists():
            return "No active goals in this conversation." + closed_block

        lines = []
        for g in goals:
            next_local = g.next_check_at.astimezone(user_tz)
            line = (
                f'- {g.uuid}: "{g.title}" [{g.status}] — '
                f"next check-in {next_local.strftime('%Y-%m-%d %H:%M')} ({user_tz}), "
                f"{g.check_count} check-in(s) so far"
            )
            if g.deadline:
                overdue = " (OVERDUE)" if g.deadline < timezone.now() else ""
                line += (
                    f", deadline "
                    f"{g.deadline.astimezone(user_tz).strftime('%Y-%m-%d %H:%M')}"
                    f"{overdue}"
                )
            line += f"\n  Objective: {g.goal}"
            if g.success_criteria:
                line += f"\n  Definition of done: {g.success_criteria}"
            if g.constraints:
                line += f"\n  Constraints: {g.constraints}"
            if g.reporting:
                line += f"\n  Report to the user: {g.reporting}"
            if g.notes:
                line += f"\n  Notes: {g.notes}"
            lines.append(line)

        return f"Goals ({len(lines)}):\n" + "\n".join(lines) + closed_block

    @tool(
        badge_icon="\U0001f4dd",
        badge_label="Updated goal",
        badge_running_label="Updating goal",
        detail_key="notes",
    )
    def update_agent_goal(
        self, ctx: RunContext[ToolDeps], args: UpdateAgentGoalParams
    ) -> str:
        """Update one of your long-term goals: rewrite your private working notes, set your \
next check-in time, change the deadline, record what the user asks of the mission (definition \
of done, constraints, when to report), or pause/resume it. A text you give replaces the previous \
one whole: start from what list_agent_goals returns, and keep what still holds. During an autonomous check-in, \
ALWAYS call this to save your updated notes and choose your next check-in time."""
        user, bot, conversation_id, context = (
            ctx.deps.user,
            ctx.deps.bot,
            ctx.deps.conversation_id,
            ctx.deps.context,
        )
        from workspace.users.services.settings import get_user_timezone

        from .models import AgentGoal

        goal = self._open_goal(args.goal_id, conversation_id, bot, user)
        if goal is None:
            raise ToolError(f"no open goal found with id {args.goal_id}")

        user_tz = get_user_timezone(user)
        update_fields = []
        changes = []

        if args.notes.strip():
            goal.notes = args.notes.strip()
            update_fields.append("notes")
            changes.append("notes saved")

        for field, label in (
            ("success_criteria", "definition of done"),
            ("constraints", "constraints"),
            ("reporting", "reporting rule"),
        ):
            value = getattr(args, field).strip()
            if value:
                setattr(goal, field, value)
                update_fields.append(field)
                changes.append(f"{label} updated")

        if args.next_check_at.strip():
            next_check = parse_local_datetime(args.next_check_at.strip(), user_tz)
            if next_check is None:
                raise ToolError(
                    f'could not parse datetime "{args.next_check_at}". '
                    f"Use ISO format like 2026-03-10T09:00"
                )
            goal.next_check_at = AgentGoal.clamp_next_check(next_check)
            update_fields.append("next_check_at")
            next_local = goal.next_check_at.astimezone(user_tz)
            changes.append(
                f"next check-in {next_local.strftime('%Y-%m-%d %H:%M')} ({user_tz})"
            )

        if args.deadline.strip():
            deadline = parse_local_datetime(args.deadline.strip(), user_tz)
            if deadline is None:
                raise ToolError(
                    f'could not parse deadline "{args.deadline}". '
                    f"Use ISO format like 2026-06-01T18:00"
                )
            goal.deadline = deadline
            update_fields.append("deadline")
            changes.append("deadline updated")

        if args.status.strip():
            status_value = args.status.strip().lower()
            if status_value not in (
                AgentGoal.Status.ACTIVE,
                AgentGoal.Status.PAUSED,
            ):
                raise ToolError(
                    'status can only be set to "active" or "paused". '
                    "Use complete_agent_goal to close a goal."
                )
            goal.status = status_value
            update_fields.append("status")
            changes.append(f"status → {status_value}")

        if not changes:
            raise ToolError(
                "nothing to update — provide notes, next_check_at, deadline or status"
            )

        if not update_open_goal(
            goal, {field: getattr(goal, field) for field in update_fields}
        ):
            raise ToolError(f"goal {args.goal_id} was closed in the meantime")
        if "status" in update_fields:
            # Lets the check-in worker distinguish a status change made by
            # the agent during its own run from one made by the user.
            context["agent_goal_changed"] = True
        return f'Updated goal "{goal.title}": ' + ", ".join(changes) + "."

    @tool(
        badge_icon="\U0001f3c1",
        badge_label="Closed goal",
        badge_running_label="Closing goal",
        detail_key="outcome",
    )
    def complete_agent_goal(
        self, ctx: RunContext[ToolDeps], args: CompleteAgentGoalParams
    ) -> str:
        """Close a long-term goal, either achieved or abandoned, with a final outcome summary. \
Call this when the goal is reached, has become irrelevant, or the user asks you to stop pursuing it."""
        user, bot, conversation_id, context = (
            ctx.deps.user,
            ctx.deps.bot,
            ctx.deps.conversation_id,
            ctx.deps.context,
        )
        from .models import AgentGoal

        goal = self._open_goal(args.goal_id, conversation_id, bot, user)
        if goal is None:
            raise ToolError(f"no open goal found with id {args.goal_id}")

        outcome = args.outcome.strip()
        if not outcome:
            raise ToolError("outcome is required")

        status = (
            AgentGoal.Status.ABANDONED if args.abandoned else AgentGoal.Status.COMPLETED
        )
        if not close_goal(goal, status, outcome):
            raise ToolError(f"goal {args.goal_id} was closed in the meantime")
        context["agent_goal_changed"] = True
        logger.info(
            "Agent goal closed (%s): %s bot=%s",
            goal.status,
            goal.uuid,
            scrub(bot.username),
        )
        verb = "abandoned" if args.abandoned else "completed"
        return f'Goal "{goal.title}" marked as {verb}.'

    @tool(
        badge_icon="\U0001f4ac",
        badge_label="Messaged the user",
        badge_running_label="Messaging the user",
        detail_key="message",
    )
    def send_user_message(
        self, ctx: RunContext[ToolDeps], args: SendUserMessageParams
    ) -> str:
        """Deliver a message to the user at the end of an autonomous goal check-in. \
During a check-in your plain replies are DISCARDED — this tool is the only way to reach the user. \
Call it only when you have something genuinely worth telling them (a result, an important change, \
a deadline at risk), never for routine progress reports. \
Outside a check-in, do not use this tool: you are already talking to the user, just write your reply."""
        context = ctx.deps.context
        if not context.get("agent_checkin"):
            raise ToolError(
                "you are chatting with the user right now — "
                "just write your reply as normal text."
            )
        message = args.message.strip()
        if not message:
            raise ToolError("message is required")
        # Taken out as it refuses: a second message goes as it is.
        is_repeat = context.get("is_repeat")
        if is_repeat and is_repeat(message):
            del context["is_repeat"]
            raise ToolError(
                "it repeats itself, or what you already told the user. When "
                "nothing is new, send nothing. Otherwise write only what is new. "
                "Send these exact words again only if they were asked for."
            )
        context.setdefault("agent_messages", []).append(message)
        return (
            "Message queued — it will be delivered to the user at the end "
            "of this check-in."
        )


class ScheduleToolProvider(ToolProvider):
    """Scheduled message tools for bots."""

    instructions = (
        "## Scheduling\n"
        "You can schedule messages to contact the user later using the "
        "schedule_message tool. Use this proactively when appropriate:\n"
        "- When the user asks to be reminded of something\n"
        "- When you want to follow up on a task or discussion\n"
        "- When periodic check-ins would be helpful\n"
        "You can also list and cancel existing schedules with list_schedules "
        "and cancel_schedule.\n"
        "Scheduled messages should feel like natural, spontaneous interactions. "
        "When the user explicitly asked for a reminder, confirm briefly and "
        "move on. Otherwise, just schedule it silently and keep chatting.\n"
        "All schedule times are interpreted in the user's local timezone (shown "
        "in the <context> reminder). Always use the user's local time - never "
        "use UTC offsets in the 'at' parameter."
    )

    @tool(
        badge_icon="\u23f0",
        badge_label="Scheduled message",
        badge_running_label="Scheduling message",
        detail_key="prompt",
    )
    def schedule_message(
        self, ctx: RunContext[ToolDeps], args: ScheduleMessageParams
    ) -> str:
        """Schedule a message to be sent later, either once at a specific time or on a recurring basis. \
Call this when the user asks you to send a message later, set a reminder, or create a recurring message. \
IMPORTANT: Before creating a new schedule, always call list_schedules first to check for existing \
schedules with a similar prompt — update or cancel the old one instead of creating duplicates."""
        user, bot, conversation_id = (
            ctx.deps.user,
            ctx.deps.bot,
            ctx.deps.conversation_id,
        )
        from datetime import time

        from django.utils import timezone as dj_timezone

        from workspace.chat.services.temporary import keep_conversation
        from workspace.users.services.settings import get_user_timezone

        from .models import ScheduledMessage

        prompt = args.prompt.strip()
        if not prompt:
            raise ToolError("prompt is required")

        at = args.at.strip()
        every = args.every.strip()

        if at and every:
            raise ToolError(
                'provide either "at" for one-time or "every" for recurring, not both'
            )
        if not at and not every:
            raise ToolError(
                'provide either "at" (ISO datetime) for one-time or "every" (hours/days/weeks/months) for recurring'
            )

        user_tz = get_user_timezone(user)
        now = dj_timezone.now()

        if at:
            # One-time schedule
            dt = parse_local_datetime(at, user_tz)
            if dt is None:
                raise ToolError(
                    f'could not parse datetime "{at}". Use ISO format like 2026-03-10T09:00'
                )
            if dt <= now:
                raise ToolError("scheduled time must be in the future")

            # First: were it to fail, no schedule must be left behind.
            keep_conversation(conversation_id, by=user)
            schedule = ScheduledMessage.objects.create(
                conversation_id=conversation_id,
                bot=bot,
                created_by=user,
                prompt=prompt,
                kind=ScheduledMessage.Kind.ONCE,
                scheduled_at=dt,
                next_run_at=dt,
            )
            dt_local = dt.astimezone(user_tz)
            return f"Scheduled one-time message for {dt_local.strftime('%Y-%m-%d %H:%M')} ({user_tz}) (id: {schedule.uuid})"

        # Recurring schedule
        valid_units = ["hours", "days", "weeks", "months"]
        if every not in valid_units:
            raise ToolError(f'"every" must be one of {valid_units}')

        interval = args.interval
        if interval < 1:
            raise ToolError("interval must be a positive integer")

        at_time_str = args.at_time.strip()
        on_day = args.on_day
        day_range = {"weeks": (0, 6), "months": (1, 31)}.get(every)
        if (
            on_day is not None
            and day_range
            and not day_range[0] <= on_day <= day_range[1]
        ):
            raise ToolError(
                f"on_day must be between {day_range[0]} and {day_range[1]} "
                f"for a schedule in {every}"
            )

        recurrence_time = None
        if at_time_str:
            try:
                parts = at_time_str.split(":")
                recurrence_time = time(int(parts[0]), int(parts[1]))
            except ValueError, IndexError:
                raise ToolError(
                    f'could not parse time "{at_time_str}". Use HH:MM format (24h)'
                ) from None

        recurrence_day = None
        if on_day is not None:
            recurrence_day = on_day

        schedule = ScheduledMessage(
            conversation_id=conversation_id,
            bot=bot,
            created_by=user,
            prompt=prompt,
            kind=ScheduledMessage.Kind.RECURRING,
            recurrence_unit=every,
            recurrence_interval=interval,
            recurrence_time=recurrence_time,
            recurrence_day=recurrence_day,
        )
        schedule.compute_next_run(user_tz=user_tz)
        # First: were it to fail, no schedule must be left behind.
        keep_conversation(conversation_id, by=user)
        schedule.save()
        next_run = schedule.next_run_at

        detail = f"every {interval} {every}"
        if recurrence_time:
            detail += f" at {recurrence_time.strftime('%H:%M')}"
        if recurrence_day is not None:
            if every == "weeks":
                day_names = [
                    "Monday",
                    "Tuesday",
                    "Wednesday",
                    "Thursday",
                    "Friday",
                    "Saturday",
                    "Sunday",
                ]
                detail += f" on {day_names[recurrence_day]}"
            elif every == "months":
                detail += f" on day {recurrence_day}"

        next_local = next_run.astimezone(user_tz)
        return f"Scheduled recurring message ({detail}), next run: {next_local.strftime('%Y-%m-%d %H:%M')} ({user_tz}) (id: {schedule.uuid})"

    @tool(
        badge_icon="\u274c",
        badge_label="Cancelled schedule",
        badge_running_label="Cancelling schedule",
        detail_key="schedule_id",
    )
    def cancel_schedule(
        self, ctx: RunContext[ToolDeps], args: CancelScheduleParams
    ) -> str:
        """Cancel an active scheduled message by its ID. \
Call this when the user wants to stop or remove a previously scheduled message."""
        user, bot, conversation_id = (
            ctx.deps.user,
            ctx.deps.bot,
            ctx.deps.conversation_id,
        )
        from workspace.chat.services.bot_tasks import can_manage_bot_task

        from .models import ScheduledMessage

        schedule = ScheduledMessage.objects.filter(
            uuid=args.schedule_id,
            conversation_id=conversation_id,
            bot=bot,
            is_active=True,
        ).first()
        # Another member's schedule answers like a missing one.
        if schedule is None or not can_manage_bot_task(user, schedule):
            raise ToolError(f"no active schedule found with id {args.schedule_id}")

        schedule.is_active = False
        schedule.save(update_fields=["is_active", "updated_at"])
        return f"Cancelled schedule {args.schedule_id}."

    @tool(
        badge_icon="\U0001f4cb",
        badge_label="Listed schedules",
        badge_running_label="Listing schedules",
        concurrent=True,
    )
    def list_schedules(self, ctx: RunContext[ToolDeps]) -> str:
        """List all active scheduled messages in this conversation. \
Call this when the user wants to see what messages are scheduled or pending."""
        user, bot, conversation_id = (
            ctx.deps.user,
            ctx.deps.bot,
            ctx.deps.conversation_id,
        )
        from workspace.users.services.settings import get_user_timezone

        from .models import ScheduledMessage

        schedules = ScheduledMessage.objects.filter(
            conversation_id=conversation_id,
            bot=bot,
            is_active=True,
        ).select_related("created_by")

        if not schedules.exists():
            return "No active schedules in this conversation."

        user_tz = get_user_timezone(user)
        lines = []
        for s in schedules:
            next_local = s.next_run_at.astimezone(user_tz)
            if s.kind == ScheduledMessage.Kind.ONCE:
                timing = f"once at {next_local.strftime('%Y-%m-%d %H:%M')} ({user_tz})"
            else:
                timing = f"every {s.recurrence_interval} {s.recurrence_unit}"
                # Hourly schedules ignore their time of day.
                if s.recurrence_time and s.recurrence_unit != "hours":
                    # The creator's wall clock, which is what the dispatcher
                    # keeps it on - not necessarily the reader's.
                    creator_tz = get_user_timezone(s.created_by)
                    timing += (
                        f" at {s.recurrence_time.strftime('%H:%M')} ({creator_tz})"
                    )
                if s.recurrence_day is not None:
                    if s.recurrence_unit == "weeks":
                        day_names = [
                            "Monday",
                            "Tuesday",
                            "Wednesday",
                            "Thursday",
                            "Friday",
                            "Saturday",
                            "Sunday",
                        ]
                        timing += f" on {day_names[s.recurrence_day]}"
                    elif s.recurrence_unit == "months":
                        timing += f" on day {s.recurrence_day}"
                timing += (
                    f", next run: {next_local.strftime('%Y-%m-%d %H:%M')} ({user_tz})"
                )
            lines.append(f'- {s.uuid}: "{s.prompt[:60]}" — {timing}')

        return f"Active schedules ({len(lines)}):\n" + "\n".join(lines)
