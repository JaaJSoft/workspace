"""The scripts the registered person sections need, for the page that hosts
the contact panel (see people/sections.py)."""

from django import template
from django.templatetags.static import static
from django.utils.html import format_html_join

from workspace.people.sections import section_registry

register = template.Library()


@register.simple_tag
def person_section_scripts():
    paths = dict.fromkeys(
        path for section in section_registry.all() for path in section.scripts
    )
    return format_html_join(
        "\n", '<script src="{}"></script>', [(static(path),) for path in paths]
    )
