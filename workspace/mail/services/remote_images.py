"""Whether a sanitized HTML body would fetch an image from the network.

This only decides whether the message offers to show its images. What keeps
them from loading is the Content-Security-Policy of the frame the body is
rendered in, so a URL this scan misses stays blocked all the same; it just goes
without the button.
"""

from html.parser import HTMLParser

import tinycss2


def _css_image_urls(style):
    """The images a style names: every url(), and every string of an image-set().

    Background images, list markers and border images all go through one of
    them, and the candidates of an image-set() are URLs with or without url().
    """
    if "(" not in style:
        return
    pending = [(tinycss2.parse_component_value_list(style), False)]
    while pending:
        nodes, in_image_set = pending.pop()
        for node in nodes:
            if node.type == "url" or (node.type == "string" and in_image_set):
                yield node.value
            elif node.type == "function" and node.lower_name == "url":
                yield from (arg.value for arg in node.arguments if arg.type == "string")
            # type("image/avif") qualifies a candidate: its string is no URL.
            elif node.type == "function" and node.lower_name != "type":
                image_set = node.lower_name.endswith("image-set")
                pending.append((node.arguments, in_image_set or image_set))
            elif node.type.endswith("block"):
                pending.append((node.content, in_image_set))


class _RemoteImageFinder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found = False

    def handle_starttag(self, tag, attrs):
        if self.found:
            return
        for name, value in attrs:
            if not value:
                continue
            if name == "src" and tag == "img" and not _is_inline(value):
                self.found = True
            elif name == "style" and _names_remote_image(value):
                self.found = True

    handle_startendtag = handle_starttag


def _names_remote_image(style):
    try:
        return any(
            url.strip() and not _is_inline(url) for url in _css_image_urls(style)
        )
    except ValueError:
        # Python converts no number of more than 4,300 digits. The button is
        # offered for a style that cannot be read: it may do nothing, where the
        # images of the message would have no way to show without it.
        return True


def _is_inline(url):
    return url.strip().lower().startswith(("data:", "cid:"))


def has_remote_images(html):
    """True when rendering ``html`` would load at least one remote image."""
    if not html:
        return False
    finder = _RemoteImageFinder()
    finder.feed(html)
    finder.close()
    return finder.found
