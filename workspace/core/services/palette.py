"""The command palette as every page embeds it."""

import threading

from django.utils.translation import get_language

from ..module_registry import registry
from ..serializers import CommandSerializer
from .search import list_commands

# One palette per language and set of commands seen, a handful on a server.
# The bound is for what tests that replace commands or modules leave behind.
_MAX_PALETTES = 32

_palettes = {}
_lock = threading.Lock()


def command_palette(user) -> list[dict]:
    """The commands *user* can run, as ``CommandSerializer`` reads them.

    Every page draws the palette, and readers who see the same commands in the
    same language see the same one: it is read once, then shared, so treat
    what this returns as read-only. Commands and modules are frozen objects
    that the registry may replace but never changes, so a palette is filed
    under their identities, and a replaced one gets a palette of its own. The
    entry keeps them alive, so that no other object can be given their ids.
    """
    commands = list_commands(user)
    modules = [registry.get(command.module_slug) for command in commands]
    key = (get_language(), *map(id, commands), *map(id, modules))
    entry = _palettes.get(key)
    if entry is None:
        palette = list(CommandSerializer(commands, many=True).data)
        entry = (commands, modules, palette)
        with _lock:
            if len(_palettes) >= _MAX_PALETTES:
                _palettes.clear()
            _palettes[key] = entry
    return entry[2]
