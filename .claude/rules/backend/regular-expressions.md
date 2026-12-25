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

**One exception puts the regex first: a real performance gain, measured.** Reading the links of a 1 MB note takes 12 ms with a pattern and 895 ms through mistune's syntax tree (`files/services/links.py`). The numbers, the size they were taken on and what the pattern misses next to the library go in a comment above it. "A regex is faster" without a figure is not a reason, and neither is a gain nobody would notice on the sizes the code really sees.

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
re.sub(r"[.,;:!?)]+$", "", url)
# ✅ Same answer, no measurable time
url.rstrip(".,;:!?)")

# ❌ Scans bytes for a DTD: the same body in UTF-16 goes through, a CDATA quoting one is refused
re.search(rb"<!\s*(?:DOCTYPE|ENTITY)", body, re.IGNORECASE)
# ✅ The parser knows what a DTD is
parse_xml(body)
```

**A regex that stays** is there for the performance case above, or for a short token no library reads: a marker or a reference of our own (`WEB-12`), the prefix of a file name. Then:

- **It has a name and one definition.** A module-level constant named after what it matches. A second module that needs it imports it, and a frontend that needs the answer gets it from the server (see *Static lists* in `backend/python.md`).
- **It says why it is there**: one comment line naming what was ruled out, when the name does not make it obvious. In Python, one that takes more than a glance to read is written with `re.VERBOSE`, a comment per part.
- **It validates with `fullmatch`**, never `match` with `$`, which lets a trailing newline through.
- **It is linear on hostile input.** `x+$` handed to `search` or `sub` is quadratic on a long run of `x`, and so is an opening delimiter whose closing one never comes (`\[[^\]]*\]`). Time it on a long run of the repeated character, at the largest size the caller lets through.
- **Case is ignored with `re.IGNORECASE`**, never by lowercasing the pattern: `\S` becomes `\s` and the pattern means the opposite.
- **Its tests hold what breaks it**: the delimiter inside a value, an empty match, accents, a trailing newline, not only the example it was written for.
