"""The body of a message, as it is shown."""

from .html_sanitizer import sanitize_mail_html
from .inline_images import InlineImages
from .remote_images import has_remote_images


def rendered_body(message):
    """What ``/body`` answers for *message*, its attachments loaded.

    The HTML is cleaned again on the way out, so a body stored before the
    allow-list last changed, or written by the composer, renders under
    today's rules; its ``cid:`` pictures point at the parts that hold them.
    """
    inline_images = InlineImages(message.attachments.all())
    html = sanitize_mail_html(message.body_html, inline_images, resolve=True)
    return {
        "text": message.body_text,
        "html": html,
        "has_remote_images": has_remote_images(message.body_html),
        "embedded_attachments": list(inline_images.embedded),
    }
