---
paths:
  - "workspace/**/templates/**/*.html"
  - "workspace/*/ui/static/**/*.js"
  - "workspace/*/static/**/*.js"
  - "workspace/*/locale/**"
  - "workspace/common/vocabulary.py"
  - "docs/guides/translations.md"
  - "workspace/core/tests/test_translation_catalogs.py"
---

# Translations

## Translations - every new user-facing string is marked

The interface is translated one module at a time (docs/guides/translations.md). In a module that has a `locale/` directory, every new or changed user-facing string is marked and its French `msgstr` filled in the same PR; in the others, marking is welcome and never required.

- Templates: `{% load i18n %}`, `{% translate %}`, `{% blocktranslate trimmed count %}` for anything with a number. A translated string that lands in JavaScript goes through `{% translate "..." as var %}` and `'{{ var|escapejs }}'`.
- Python: `gettext` at request time, `gettext_lazy` at import time (`verbose_name`, `choices`, action labels), named placeholders.
- `.js` files: `gettext('literal')`, `ngettext`, `interpolate(..., true)` - only literals, which is all extraction can see. Dates and numbers take `window.getUserLocale()`, never `undefined`.
- Work outside a request (tasks, push, mail) wraps its text in `translation.override(get_user_language(recipient))`.
- Never commit a `.po` without its recompiled `.mo`: `core.tests.test_translation_catalogs` fails on the drift.
- Translate whole sentences, never fragments glued together: word order differs between languages. A greeting built in JS is one translated sentence with a `%(name)s` placeholder, not a translated word followed by `, {{ name }}`.
- **A translation stays about as long as its source, judged by where it renders.** French runs 20-30% longer than English. That is fine in a paragraph that wraps, not in a fixed-width slot: a module tile, a tab, a button, a badge, a table header, a rail item, a `truncate`d title or a toast. There, the extra characters are cut and the label reads "Tableau d…". Before filling a `msgstr`, open the template the `#:` comment points to and pick the wording that fits the slot: a shorter synonym, no article ("Fichiers récents", not "Les fichiers récents"), a verb without its object when the context carries it. When the string sits in such a slot, look at the French page at the narrowest width it supports (the mobile capture of the PR). A string shared through `common` must fit the narrowest of the places that use it.
- A plural entry fills **every** form the language's `Plural-Forms` declares (three in French). `makemessages` only writes two `msgstr[]` slots; the missing one compiles fine and falls back to English for every count that selects it. The catalog test fails on it.
- Dates go through a translatable format, not a hard-coded English one: `{% translate "M j" context "short due date format" as fmt %}` then `|date:fmt`, with a `{# Translators: ... #}` comment on the line above.
- **Workspace is the product name and is never translated** - "Workspace usage" is "Utilisation de Workspace", not "de l'espace de travail".
- **Words every module uses are translated once, in `common`** - along with the text of `common`'s UI kit. Generic words ("Cancel", "Save", "Name", "Tags") that no `common` template or script uses live in `workspace/common/vocabulary.py`, a `gettext_noop` list that exists only for extraction. `common`'s server-side catalog is merged into the JavaScript catalog, so the same msgid serves templates, Python and `.js` files. `manage.py translations <module>` leaves out every msgid `common` already holds (a `djangojs.po` leaves out both of `common`'s catalogs), and `core.tests.test_translation_catalogs` fails on a catalog that repeats one. Before translating a generic word in a module, add it to the vocabulary instead. `common`, not `core`: a word that names no module is toolbox material (see *core vs common*). A word whose meaning depends on the page takes a context at its call site (`{% translate "Back" context "history navigation" %}`, `pgettext('table column', 'Select')`). An adjective whose French agrees with its noun ("Created", "New", "All") stays in the module that knows the noun.
