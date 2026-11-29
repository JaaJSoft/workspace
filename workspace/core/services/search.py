"""Unified search over the module registry.

`registry.search` fans out to every registered provider and knows nothing
about per-user module visibility, so a raw call can surface hits from modules
the user is not allowed to see. Everything user-facing (the search API, the
assistant's `search_everything` tool) must go through the helpers here.
"""

from collections import defaultdict

from ..module_registry import SearchScope, registry
from .module_visibility import filter_visible_commands, is_module_slug_visible

MIN_QUERY_LENGTH = 2
DEFAULT_LIMIT = 10
MAX_LIMIT = 50


def _drop_refined(hits: list[dict]) -> list[dict]:
    """Keep a single row per entity when several providers answer with it.

    A provider naming another in its ``refines`` supersedes it for the uuids
    they both return: a markdown note is a File row, so `files` and `notes`
    both find it, and the notes row is the useful one (its url opens the
    editor rather than the file viewer).

    Only declared pairs are ever collapsed, so two providers colliding on a
    uuid without saying they overlap keep both rows.
    """
    refinements = registry.refinements()
    if not refinements:
        return hits

    providers_by_uuid = defaultdict(set)
    for hit in hits:
        providers_by_uuid[hit["uuid"]].add(hit["provider_slug"])

    def is_superseded(hit):
        rivals = providers_by_uuid[hit["uuid"]] - {hit["provider_slug"]}
        return any(hit["provider_slug"] in refinements.get(r, ()) for r in rivals)

    return [hit for hit in hits if not is_superseded(hit)]


def search_types(user) -> list[str]:
    """The kinds of result a search can answer *user* with: the slugs of the
    providers whose module they can see."""
    return [
        provider.slug
        for provider in registry.search_providers()
        if is_module_slug_visible(user, provider.module_slug)
    ]


def search_modules(
    query, user, limit=DEFAULT_LIMIT, scope=SearchScope.ALL, types=None
) -> list[dict]:
    """Provider hits for *query*, restricted to modules *user* can see.

    *scope* narrows the providers that support it (``SearchScope.MINE``
    drops what the user reaches through someone else); the others ignore it.
    *types* keeps the hits of those providers only.

    *limit* is per provider, so the returned list holds up to
    ``limit * <number of registered providers>`` entries - fewer once
    duplicates of the same entity are collapsed.

    Deduplication runs after the visibility filter on purpose: a user who
    cannot see the notes module must still get the files row for a note,
    which collapsing first would have dropped in favour of a notes row that
    is then filtered out.
    """
    query = (query or "").strip()
    if len(query) < MIN_QUERY_LENGTH:
        return []
    visible = [
        hit
        for hit in registry.search(query, user, limit, scope=scope, types=types)
        if is_module_slug_visible(user, hit["module_slug"])
    ]
    return _drop_refined(visible)


def list_commands(user, query="") -> list:
    """The palette's commands *user* can run: every one in palette order, or
    with *query* the matches on a name then the matches on a keyword."""
    query = (query or "").strip()
    found = registry.search_commands(query) if query else registry.get_active_commands()
    return filter_visible_commands(user, found)
