import json

import regex
from django import template
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from workspace.common.prefetch import speculation_rules as site_speculation_rules

register = template.Library()

_ITEM_SEP = regex.compile(r"^\s*---\s*$", regex.MULTILINE)


class HelpItemsNode(template.Node):
    """
    Parse a block of help item definitions into a list of dicts stored in the
    template context under ``var_name``.

    Usage::

        {% help_items as items %}
        icon-name | Item Title [| checked]
        <p>Arbitrary HTML content…</p>
        ---
        another-icon | Another Title
        <ul>…</ul>
        {% endhelp_items %}

    Each item block starts with a header line ``icon | title [| checked]``
    followed by HTML content. Blocks are separated by a line containing only
    ``---``. The rendered list can then be passed to the help_dialog partial::

        {% include "ui/partials/help_dialog.html" with dialog_id="…" accent_color="…" items=items %}
    """

    def __init__(self, nodelist, var_name):
        self.nodelist = nodelist
        self.var_name = var_name

    def render(self, context):
        rendered = self.nodelist.render(context)
        items = []
        for block in _ITEM_SEP.split(rendered):
            lines = block.strip().splitlines()
            # Find first non-empty line as the item header
            header_line = None
            header_idx = 0
            for i, line in enumerate(lines):
                if line.strip():
                    header_line = line
                    header_idx = i
                    break
            if header_line is None:
                continue
            parts = [p.strip() for p in header_line.split("|")]
            icon = parts[0]
            title = parts[1] if len(parts) > 1 else ""
            checked = len(parts) > 2 and parts[2].lower() in (
                "checked",
                "true",
                "1",
                "yes",
            )
            content = mark_safe("\n".join(lines[header_idx + 1 :]).strip())
            items.append(
                {"icon": icon, "title": title, "checked": checked, "content": content}
            )
        context[self.var_name] = items
        return ""


@register.tag("help_items")
def do_help_items(parser, token):
    bits = token.split_contents()
    if len(bits) != 3 or bits[1] != "as":
        raise template.TemplateSyntaxError(
            "'help_items' tag requires: {% help_items as variable_name %}"
        )
    var_name = bits[2]
    nodelist = parser.parse(("endhelp_items",))
    parser.delete_first_token()
    return HelpItemsNode(nodelist, var_name)


class CaptureNode(template.Node):
    """
    Render a block and keep the HTML in the context under ``var_name``.

    For a partial that wraps markup of the caller's (a bar's buttons, a
    sheet's rows): ``{% include %}`` takes values, not blocks::

        {% capture as rows %}
          {% include "ui/partials/bottom_sheet_row.html" with ... %}
        {% endcapture %}
        {% include "ui/partials/bottom_sheet.html" with id="..." rows=rows %}

    The block is escaped like any template as it renders, so the result is
    safe as it stands.
    """

    def __init__(self, nodelist, var_name):
        self.nodelist = nodelist
        self.var_name = var_name

    def render(self, context):
        context[self.var_name] = mark_safe(self.nodelist.render(context))
        return ""


@register.tag("capture")
def do_capture(parser, token):
    bits = token.split_contents()
    if len(bits) != 3 or bits[1] != "as":
        raise template.TemplateSyntaxError(
            "'capture' tag requires: {% capture as variable_name %}"
        )
    nodelist = parser.parse(("endcapture",))
    parser.delete_first_token()
    return CaptureNode(nodelist, bits[2])


_JSON_SCRIPT_ESCAPES = {ord("<"): "\\u003C", ord(">"): "\\u003E", ord("&"): "\\u0026"}


@register.simple_tag
def speculation_rules():
    """The ``<script type="speculationrules">`` of the views marked ``@prefetchable``."""
    rules = site_speculation_rules()
    if rules is None:
        return ""
    return format_html(
        '<script type="speculationrules">{}</script>',
        mark_safe(json.dumps(rules).translate(_JSON_SCRIPT_ESCAPES)),
    )
