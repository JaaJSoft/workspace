---
paths:
  - "**/*.py"
  - "workspace/**/*.js"
---

# Regular expressions

## Regular expressions - the last resort, after a library

A regex is fragile and hard to read: it answers the inputs its author had in mind, says nothing about the ones it gets wrong, and the next reader has to run it in their head. Reach for one only when nothing else does the job. In Python and in JS alike, in this order:

1. A string method: `startswith`, `removeprefix`, `partition`, `split`, `rstrip`, `replaceAll`, `endsWith`.
2. The standard library, Django or the browser: `datetime.fromisoformat`, `email.utils`, `urllib.parse`, Django's validators and `urlize`, `URL`, `URLSearchParams`, the DOM.
3. A library the project already depends on, or a helper that wraps one.
4. A new library, under `project/dependency-licenses.md`.
5. A regex.

**One exception puts the regex first: a real performance gain, measured.** Reading the links of a 1 MB note takes 3.4 ms with a pattern and 499 ms through mistune's syntax tree (`files/services/links.py`). The numbers, the size they were taken on and what the pattern misses next to the library go in a comment above it. "A regex is faster" without a figure is not a reason, and neither is a gain nobody would notice on the sizes the code really sees.

**Outside that exception, a structured format is never read with a regex**, not even "just one attribute of it":

| To read | Use |
|---|---|
| HTML | `nh3` to clean it, `html_to_text` (`common/html_text.py`) or `trafilatura` for its text, `lxml` for its elements. In JS, the DOM |
| XML | `parse_xml` (`common/safe_xml.py`), which refuses a DTD whatever the encoding; `lxml` for a document that is not all there or not well formed |
| Markdown | `mistune`: `common/markdown.py` reads the links, the headings and the text off its syntax tree |
| CSS | `tinycss2` |
| A URL, its query, its host | `urllib.parse`, `DomainNameValidator`. In JS, `URL` and `URLSearchParams` |
| iCalendar, vCard | `icalendar` (`Contentline` for a single line), `parse_vcards` (`people/services/vcard.py`) |
| Email addresses and headers | `email.utils`, `email.policy.default` |
| Dates, UTC offsets | `datetime.fromisoformat`, `strptime`, `parse_local_datetime` |
| Phone numbers | `phonenumbers` |

What two such shortcuts cost us:

```python
# ❌ Quadratic: 1.6 s of a request for a chat message whose URL holds 20,000 dots
regex.sub(r"[.,;:!?)]+$", "", url)
# ✅ Same answer, no measurable time
url.rstrip(".,;:!?)")

# ❌ Scans bytes for a DTD: the same body in UTF-16 goes through, a CDATA quoting one is refused
regex.search(rb"<!\s*(?:DOCTYPE|ENTITY)", body, regex.IGNORECASE)
# ✅ The parser knows what a DTD is
parse_xml(body)
```

**A regex that stays** is there for the performance case above, or for a short token no library reads: a marker or a reference of our own (`WEB-12`), the prefix of a file name. Then:

- **It has a name and one definition.** A module-level constant named after what it matches. A second module that needs it imports it, and a frontend that needs the answer gets it from the server (see *Static lists* in `backend/python.md`).
- **It says why it is there**: one comment line naming what was ruled out, when the name does not make it obvious. In Python, one that takes more than a glance to read is written with `regex.VERBOSE`, a comment per part.
- **It validates with `fullmatch`**, never `match` with `$`, which lets a trailing newline through.
- **It is linear on hostile input.** `x+$` handed to `search` or `sub` is quadratic on a long run of `x`, and so is an opening delimiter whose closing one never comes (`\[[^\]]*\]`). Time it on a long run of the repeated character, at the largest size the caller lets through.
- **Case is ignored with `regex.IGNORECASE`**, never by lowercasing the pattern: `\S` becomes `\s` and the pattern means the opposite.
- **Its tests hold what breaks it**: the delimiter inside a value, an empty match, accents, a trailing newline, not only the example it was written for.

## The engine - `regex` in application code, `re` around it

Application code matches with the `regex` package (`import regex`, `regex.compile`), never with the standard library's `re`. The syntax and the methods are the same, and the calls that match take a `timeout`. Two classes do not hold the same characters, which shows on names and words in other scripts:

| | `re` | `regex` |
|---|---|---|
| `\w` | no combining mark (an `é` typed as two characters, the vowel signs of Hindi), the numbers written as signs (`²`, `½`, `①`) | the combining marks and the joiners, not those numbers |
| `\s` | U+001C to U+001F too | not those four |

- Spell the class out with `\p{...}` when it has to agree with a pattern somebody else runs on `re`: Django's validators do. `USERNAME_CHARACTERS` (`common/services/mentions.py`) is what a username may hold.
- Add `\x1c-\x1f` next to `\s` where a space is what ends a value and missing one has a cost: the filter that keeps secrets out of the logs (`common/redaction.py`) would read on, past the name of the next one.
- **`re` stays in tests, migrations and `scripts/`.** Playwright only takes a `re.Pattern`, and a migration does not change once it has run.
- **A pattern a user wrote** is measured before it is compiled and searched with a `timeout` (`pattern_within_bounds`, `mail/services/rules/patterns.py`): `regex` writes the copies of a `{n}` out when it compiles, which `re` does not, so a few characters can take the memory of the process.
