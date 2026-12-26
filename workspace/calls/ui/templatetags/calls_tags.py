from django import template

from workspace.users.services.settings import get_setting

register = template.Library()


@register.inclusion_tag("calls/ui/partials/preferences.html", takes_context=True)
def call_preferences(context):
    """What the user chooses for their calls, for the preferences of the page
    that opens them. The page includes ``calls/ui/partials/diagnostic.html``
    for the test it offers."""
    user = context["request"].user
    return {"sounds": get_setting(user, "calls", "sounds", default=True)}
