from dataclasses import asdict

from django.conf import settings
from django.utils.functional import SimpleLazyObject

from workspace.core import changelog
from workspace.core.module_registry import SearchScope
from workspace.core.services.module_visibility import current_module, visible_modules
from workspace.core.services.palette import command_palette
from workspace.core.services.translations import catalog_version
from workspace.core.setting_keys import (
    CHANGELOG_LAST_SEEN_VERSION,
    MODULE,
    ONBOARDING_COMPLETED,
    REVEAL_SENSITIVE_IN_VIEWER,
    REVEAL_SENSITIVE_ON_HOVER,
    SEARCH_SCOPE,
    SENSITIVE_BLUR,
    SIDEBAR_COLLAPSED,
)
from workspace.dashboard.services.modules import switcher_modules_for
from workspace.files.sensitivity import DEFAULT_BLUR, blur_from, parse_blur_preference
from workspace.users.services.settings import get_module_settings, get_setting

# iPadOS asks for the desktop site with a Macintosh user agent.
_APPLE_AGENTS = ("Macintosh", "iPhone", "iPad")


def apple_keyboard(request):
    """Whether the shortcut hints name ⌘ (Apple keyboards) rather than Ctrl."""
    agent = request.headers.get("User-Agent", "")
    return any(name in agent for name in _APPLE_AGENTS)


def workspace_modules(request):
    onboarding_pending = False
    changelog_unread = False
    search_scope = SearchScope.ALL
    # A page nobody is signed in to has no preference to change it.
    blur_preference = DEFAULT_BLUR
    reveal_sensitive_on_hover = False
    reveal_sensitive_in_viewer = False
    if request.user.is_authenticated:
        # Both keys live in the core module; fetch them in a single query
        # (shared with the user_preferences context processor via the cache).
        core_settings = get_module_settings(request.user, MODULE)
        onboarding_pending = not core_settings.get(ONBOARDING_COMPLETED, False)
        if core_settings.get(SEARCH_SCOPE) == SearchScope.MINE:
            search_scope = SearchScope.MINE
        blur_preference = parse_blur_preference(core_settings.get(SENSITIVE_BLUR))
        reveal_sensitive_on_hover = core_settings.get(REVEAL_SENSITIVE_ON_HOVER) is True
        reveal_sensitive_in_viewer = (
            core_settings.get(REVEAL_SENSITIVE_IN_VIEWER) is True
        )
        if not onboarding_pending:
            latest = changelog.get_latest_version()
            if latest:
                last_seen = core_settings.get(CHANGELOG_LAST_SEEN_VERSION)
                changelog_unread = last_seen != latest

    modules = visible_modules(request.user)
    current = current_module(modules, request.path)
    # Goes into the <aside>'s class attribute: Alpine binds only after the
    # parse, so the first paint needs the sidebar's final width in the HTML.
    sidebar_collapsed = False
    if current and request.user.is_authenticated:
        sidebar_collapsed = (
            get_setting(request.user, current.slug, SIDEBAR_COLLAPSED, default=False)
            is True
        )
    # Rendered with the page (no fetch on open); lazy so the unread-badge
    # query only runs when a template actually iterates the switcher, never
    # on a fragment render that draws no navbar.
    switcher_modules = []
    if request.user.is_authenticated:
        switcher_modules = SimpleLazyObject(
            lambda: switcher_modules_for(request.user, current)
        )

    # A template calls a callable when it reads it, so only a page drawing
    # the palette builds it. A lazy object would not get through json_script,
    # whose encoder needs a real list.
    def palette_commands():
        return command_palette(request.user)

    return {
        "workspace_blur_from": blur_from(blur_preference),
        "workspace_reveal_sensitive_on_hover": reveal_sensitive_on_hover,
        "workspace_reveal_sensitive_in_viewer": reveal_sensitive_in_viewer,
        "workspace_active_modules": [asdict(m) for m in modules],
        "workspace_current_module": asdict(current) if current else None,
        "workspace_sidebar_collapsed": sidebar_collapsed,
        "workspace_search_scope": search_scope,
        "workspace_apple_keyboard": apple_keyboard(request),
        "workspace_switcher_modules": switcher_modules,
        "workspace_commands": palette_commands,
        "APP_VERSION": settings.APP_VERSION,
        "CATALOG_VERSION": catalog_version(),
        "CHANGELOG_UNREAD": changelog_unread,
        "ONBOARDING_PENDING": onboarding_pending,
    }
