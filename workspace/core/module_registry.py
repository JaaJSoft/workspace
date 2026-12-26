import logging
import threading
from collections.abc import Callable
from dataclasses import asdict, dataclass

from django.utils import translation

from workspace.common.text import fold_text

logger = logging.getLogger(__name__)

# Tailwind hue names a module may claim as its identity color. The same list
# drives the `.module-<hue>` rules in scripts/frontend/module-hues.js
# (core.tests.test_module_colors keeps the two in step). `red` is reserved
# for destructive semantics and `pink` for the AI feature, so neither is here.
# `fuchsia` is taken by the page of a call, although no module registers it.
MODULE_HUES = (
    "indigo",
    "sky",
    "emerald",
    "teal",
    "amber",
    "orange",
    "purple",
    "rose",
    "cyan",
    "slate",
    "lime",
    "fuchsia",
    "yellow",
)


@dataclass(frozen=True)
class ModuleInfo:
    name: str
    slug: str
    description: str
    icon: str
    color: str  # one of MODULE_HUES
    url: str | None
    active: bool = True
    order: int = 0
    preview: bool = False
    # False for modules that are real (page, search, commands, notifications)
    # but are tools used once rather than apps lived in: they leave the home
    # dashboard and the onboarding grid and are reached from the user menu.
    show_on_dashboard: bool = True


class ModuleVisibility:
    """Audience levels for module visibility (most open to most restrictive)."""

    ALL = "all"
    STAFF = "staff"
    ADMIN = "admin"
    NONE = "none"

    CHOICES = (ALL, STAFF, ADMIN, NONE)

    @classmethod
    def normalize(cls, value, default="staff"):
        """Lowercase and validate a level string; fall back to `default`."""
        value = (value or "").strip().lower()
        return value if value in cls.CHOICES else default


class SearchScope:
    """How much of what the user can open a scoped search provider returns.

    ``MINE`` keeps what lives in the user's own space and drops whatever they
    reach through a group, a share, a subscription or someone else's project.
    """

    ALL = "all"
    MINE = "mine"

    CHOICES = (ALL, MINE)


@dataclass(frozen=True)
class SearchTag:
    label: str
    color: str = "ghost"


@dataclass(frozen=True)
class SearchResult:
    uuid: str
    name: str
    url: str
    matched_value: str
    match_type: str
    type_icon: str
    module_slug: str
    date: str | None = None
    tags: tuple[SearchTag, ...] = ()


@dataclass(frozen=True)
class SearchProviderInfo:
    slug: str
    module_slug: str
    search_fn: Callable
    # Provider slugs this one supersedes when both answer with the same entity:
    # `notes` refines `files`, so a markdown note keeps its editor url.
    refines: tuple[str, ...] = ()
    # Whether search_fn takes a ``scope`` keyword (a SearchScope value). An
    # unscoped provider has nothing reached through someone else to drop, so
    # it answers the same under either scope.
    scoped: bool = False


@dataclass(frozen=True)
class CommandInfo:
    name: str
    keywords: list[str]
    icon: str
    url: str
    kind: str  # "navigate" | "action"
    module_slug: str
    order: int = 0

    def searchable_keywords(self) -> list[str]:
        """The keywords in the reader's language, then in English: a French
        reader still types the English words they know ("inbox")."""
        translated = [str(keyword) for keyword in self.keywords]
        with translation.override(None):
            english = [str(keyword) for keyword in self.keywords]
        return list(dict.fromkeys(translated + english))


class ModuleRegistry:
    def __init__(self):
        self._modules: dict[str, ModuleInfo] = {}
        self._search_providers: dict[str, SearchProviderInfo] = {}
        self._commands: list[CommandInfo] = []
        self._lock = threading.Lock()

    def register(self, module: ModuleInfo):
        if module.color not in MODULE_HUES:
            raise ValueError(
                f"Module '{module.slug}' color '{module.color}' is not in MODULE_HUES"
            )
        with self._lock:
            if module.slug in self._modules:
                raise ValueError(
                    f"Module with slug '{module.slug}' is already registered"
                )
            self._modules[module.slug] = module

    def register_search_provider(self, provider: SearchProviderInfo):
        with self._lock:
            if provider.module_slug not in self._modules:
                raise ValueError(
                    f"Module '{provider.module_slug}' must be registered before its search provider"
                )
            if provider.slug in self._search_providers:
                raise ValueError(
                    f"Search provider '{provider.slug}' is already registered"
                )
            self._search_providers[provider.slug] = provider

    def refinements(self) -> dict[str, frozenset[str]]:
        """Provider slug -> the provider slugs whose hits it supersedes."""
        return {
            provider.slug: frozenset(provider.refines)
            for provider in self._search_providers.values()
            if provider.refines
        }

    def search_providers(self) -> list[SearchProviderInfo]:
        """The providers of the active modules, in registration order."""
        return [
            provider
            for provider in self._search_providers.values()
            if (module := self._modules.get(provider.module_slug)) and module.active
        ]

    def search(
        self,
        query: str,
        user,
        limit: int = 10,
        scope: str = SearchScope.ALL,
        types=None,
    ) -> list[dict]:
        """The hits of every provider, or of the ones whose slug is in *types*."""
        results = []
        for provider in self.search_providers():
            if types is not None and provider.slug not in types:
                continue
            module = self._modules[provider.module_slug]
            try:
                if provider.scoped:
                    hits = provider.search_fn(query, user, limit, scope=scope)
                else:
                    hits = provider.search_fn(query, user, limit)
                # provider_slug names the kind of entity ("mail-contacts",
                # "project-tasks"); module_slug alone cannot tell two
                # providers of the same module apart.
                results.extend(
                    asdict(h)
                    | {"provider_slug": provider.slug, "module_color": module.color}
                    for h in hits
                )
            except Exception:
                logger.exception("Search provider '%s' failed", provider.slug)
        return results

    def register_commands(self, commands: list[CommandInfo]):
        with self._lock:
            for cmd in commands:
                if cmd.module_slug not in self._modules:
                    raise ValueError(
                        f"Module '{cmd.module_slug}' must be registered before its commands"
                    )
            self._commands.extend(commands)

    def get_active_commands(self) -> list[CommandInfo]:
        return sorted(
            (
                cmd
                for cmd in self._commands
                if (m := self._modules.get(cmd.module_slug)) and m.active
            ),
            key=lambda c: c.order,
        )

    def search_commands(self, query: str) -> list[CommandInfo]:
        q = fold_text(query)
        name_matches = []
        keyword_matches = []
        for cmd in self._commands:
            module = self._modules.get(cmd.module_slug)
            if not module or not module.active:
                continue
            if q in fold_text(str(cmd.name)):
                name_matches.append(cmd)
            elif any(q in fold_text(kw) for kw in cmd.searchable_keywords()):
                keyword_matches.append(cmd)
        name_matches.sort(key=lambda c: c.order)
        keyword_matches.sort(key=lambda c: c.order)
        return name_matches + keyword_matches

    def get(self, slug: str) -> ModuleInfo | None:
        return self._modules.get(slug)

    def get_all(self) -> list[ModuleInfo]:
        return sorted(self._modules.values(), key=lambda m: m.order)

    def get_active(self) -> list[ModuleInfo]:
        return [m for m in self.get_all() if m.active]


registry = ModuleRegistry()
