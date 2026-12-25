import mistune

from workspace.common.markdown import balanced_url

from .reference_links import link_task_references

# escape=True: raw HTML in the description is escaped, so user input can
# never inject markup into the panel.
_markdown = mistune.create_markdown(
    escape=True,
    plugins=["strikethrough", balanced_url, "table", "task_lists"],
)


def render_task_description(text, reader=None):
    """Render a task description (markdown) to safe HTML, the task references
    *reader* can open linked."""
    if not text:
        return ""
    return link_task_references(reader, _markdown(text), text)
