"""E2E: <mermaid-diagram> written in the markup of a page itself.

The chat inserts its messages after the page has loaded, so the element is
always connected with its code block already inside. A page that carries a
diagram in its own HTML is another matter: the parser connects a custom
element as soon as it has read its start tag, before the block it holds.
Only a real parser does that, hence a browser test.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

from django.templatetags.static import static
from playwright.sync_api import expect

from workspace.common.tests.e2e.base import PlaywrightTestCase

PAGE = """<!DOCTYPE html>
<html data-theme="light">
<head>
  <meta charset="utf-8">
  <link rel="stylesheet" href="{stylesheet}">
  <script>
    window.gettext = (text) => text;
    window.interpolate = (text, values) => text.replace(/%\\((\\w+)\\)s/g, (_, name) => values[name]);
  </script>
  <script src="{element}" data-bundle-url="{bundle}"></script>
</head>
<body>
  <div style="max-width: 600px">
    <mermaid-diagram><pre class="code-block" data-lang="mermaid"><code>flowchart LR
    A[Draft] --&gt; B[Published]</code></pre></mermaid-diagram>
  </div>
</body>
</html>"""


class DiagramInThePageMarkupTests(PlaywrightTestCase):
    def test_an_element_defined_before_the_parser_meets_it_is_still_drawn(self):
        page = PAGE.format(
            stylesheet=static("css/app.css"),
            element=static("ui/js/mermaid_diagram.js"),
            bundle=static("ui/js/vendor/mermaid/mermaid-diagram.js"),
        )
        url = f"{self.live_server_url}/a-page-holding-a-diagram"
        self.page.route(
            url,
            lambda route: route.fulfill(
                status=200, content_type="text/html; charset=utf-8", body=page
            ),
        )
        self.page.goto(url)

        image = self.page.locator("mermaid-diagram img")
        expect(image).to_be_visible()
        self.page.wait_for_function(
            "(img) => img.complete && img.naturalWidth > 0",
            arg=image.element_handle(),
        )
        expect(self.page.locator("mermaid-diagram pre")).to_be_hidden()
