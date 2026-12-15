"""E2E cover for ``drawLucideIcons`` (ui/js/lucide.js) against Lucide itself.

The helper clones a per-icon template instead of letting Lucide rebuild
every svg, so its output has to stay what ``lucide.createIcons`` draws:
same attributes in the same order, same classes, same paths. Only a real
browser builds the svg elements both sides produce, so the comparison
runs in one, on the markup itself.
"""

from __future__ import annotations

from django.conf import settings

from workspace.common.tests.e2e.base import PlaywrightTestCase

STATIC = settings.BASE_DIR / "workspace" / "common" / "static" / "ui" / "js"

# The gettext() the JavaScript catalog defines, in the source language.
UNTRANSLATED_CATALOG = "window.gettext = (msgid) => msgid;"

PLACEHOLDERS = [
    '<i data-lucide="star" class="w-4 h-4 opacity-40"></i>',
    # An alias of ellipsis-vertical.
    '<i data-lucide="more-vertical" class="w-4 h-4"></i>',
    '<i class="w-5 h-5 text-info" data-lucide="file-text"></i>',
    '<i data-lucide="bell"></i>',
    '<i data-lucide="x" aria-label="Close" class="w-4"></i>',
    '<i data-lucide="info" title="Details"></i>',
    '<i data-lucide="check" role="img"></i>',
    '<i data-lucide="check" class="lucide  w-4 w-4 lucide-check "></i>',
    '<i data-lucide="search" width="16" class="a" x-show="open" height="16"></i>',
    '<i data-lucide="arrow_right" class="w-4"></i>',
    '<i data-lucide="no-such-icon" class="w-4"></i>',
]


class LucideDrawTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.page.set_content("<!doctype html><html><body></body></html>")
        self.page.add_script_tag(path=str(STATIC / "vendor" / "lucide" / "lucide.js"))
        self.page.add_script_tag(path=str(STATIC / "lucide.js"))

    def draw_both(self, markup, then=None):
        return self.page.evaluate(
            """([markup, then]) => {
              const make = () => {
                const el = document.createElement('div');
                el.innerHTML = markup;
                document.body.appendChild(el);
                return el;
              };
              const theirs = make();
              const ours = make();
              lucide.createIcons({ root: theirs });
              drawLucideIcons(ours);
              if (then) {
                for (const root of [theirs, ours]) {
                  root.querySelectorAll('svg[data-lucide]').forEach((svg) => svg.setAttribute('data-lucide', then));
                }
                lucide.createIcons({ root: theirs });
                drawLucideIcons(ours);
              }
              return [theirs.innerHTML, ours.innerHTML];
            }""",
            [markup, then],
        )

    def test_draws_the_markup_lucide_draws(self):
        for placeholder in PLACEHOLDERS:
            with self.subTest(placeholder=placeholder):
                theirs, ours = self.draw_both(placeholder)
                self.assertEqual(ours, theirs)

    def test_every_known_icon_is_drawn(self):
        theirs, _ = self.draw_both("".join(PLACEHOLDERS))
        self.assertEqual(theirs.count("<svg"), len(PLACEHOLDERS) - 1)

    def test_redraws_an_svg_whose_icon_changed_like_lucide(self):
        theirs, ours = self.draw_both(
            '<i data-lucide="bell" class="w-4" x-show="open"></i>', "inbox"
        )
        self.assertEqual(ours, theirs)
        self.assertIn('data-lucide="inbox"', ours)

    def test_builds_each_icon_once_and_hands_back_the_svgs_carrying_directives(self):
        result = self.page.evaluate(
            """() => {
              let built = 0;
              const createElement = lucide.createElement;
              lucide.createElement = (...args) => { built += 1; return createElement(...args); };
              const root = document.createElement('div');
              root.innerHTML = '<i data-lucide="star"></i>'.repeat(50)
                + '<i data-lucide="bell" class="w-4"></i>'.repeat(50)
                + '<i data-lucide="bell" x-show="open"></i><i data-lucide="star" :class="{ on: open }"></i>';
              document.body.appendChild(root);
              const bound = drawLucideIcons(root);
              const svgs = root.querySelectorAll('svg');
              // Clones, not one node moved around: editing one leaves the rest.
              svgs[0].firstElementChild.setAttribute('d', 'M0 0');
              return {
                built,
                svgs: svgs.length,
                distinctPaths: new Set(Array.from(svgs).slice(0, 50).map((s) => s.firstElementChild.getAttribute('d'))).size,
                bound: bound.map((svg) => svg.getAttribute('data-lucide')),
              };
            }"""
        )
        self.assertEqual(result["built"], 2)
        self.assertEqual(result["svgs"], 102)
        self.assertEqual(result["distinctPaths"], 2)
        self.assertEqual(result["bound"], ["bell", "star"])

    def test_draws_a_root_that_is_itself_an_icon(self):
        theirs, _ = self.draw_both('<i data-lucide="star" class="w-4"></i>')
        ours = self.page.evaluate(
            """() => {
              const host = document.createElement('div');
              host.innerHTML = '<i data-lucide="star" class="w-4"></i>';
              document.body.appendChild(host);
              drawLucideIcons(host.firstElementChild);
              return host.innerHTML;
            }"""
        )
        self.assertEqual(ours, theirs)


class ElementIconScopeTests(PlaywrightTestCase):
    """An element hydrating its own icons leaves the rest of the page alone.

    ``createIcons`` ignores a ``nodes`` option and falls back to the whole
    document, so an element passing one redrew every icon on the page each
    time it connected: once per tag chip of a tagged listing.
    """

    def setUp(self):
        super().setUp()
        self.page.set_content(
            '<!doctype html><html><body><i data-lucide="bell" id="bystander"></i></body></html>'
        )
        # A real page loads the JavaScript catalog before these scripts, and
        # tag_chip.js translates its palette as soon as it loads.
        self.page.add_script_tag(content=UNTRANSLATED_CATALOG)
        # In base.html's order: a tag chip draws through LucideUtils.
        for script in (
            "vendor/lucide/lucide.js",
            "lucide.js",
            "tag_chip.js",
            "inline_alert.js",
        ):
            self.page.add_script_tag(path=str(STATIC / script))
        self.page.evaluate(
            "() => { lucide.createIcons(); window.__bystander = document.getElementById('bystander'); }"
        )

    def connect(self, markup):
        return self.page.evaluate(
            """(markup) => {
              const host = document.createElement('div');
              host.innerHTML = markup;
              document.body.appendChild(host);
              return {
                drawn: host.querySelectorAll('svg[data-lucide]').length,
                bystanderKept: document.getElementById('bystander') === window.__bystander,
              };
            }""",
            markup,
        )

    def test_a_tag_chip_draws_only_its_own_icon(self):
        for markup in (
            '<tag-chip name="Urgent" icon="flame"></tag-chip>',
            '<tag-chip name="Urgent" icon="flame" compact></tag-chip>',
        ):
            with self.subTest(markup=markup):
                self.assertEqual(
                    self.connect(markup), {"drawn": 1, "bystanderKept": True}
                )

    def test_a_tag_chip_draws_its_trailing_mark_after_the_label(self):
        state = self.page.evaluate(
            """() => {
              const chip = document.createElement('tag-chip');
              chip.setAttribute('name', 'Dog');
              chip.setAttribute('trailing-icon', 'sparkles');
              chip.setAttribute('trailing-label', 'Added automatically');
              document.body.appendChild(chip);
              const marked = {
                order: Array.from(chip.children, (el) => el.tagName),
                mark: chip.querySelector('[role="img"]')?.getAttribute('aria-label'),
                drawn: chip.querySelectorAll('svg[data-lucide="sparkles"]').length,
                title: chip.title,
              };
              chip.removeAttribute('trailing-icon');
              return {
                marked,
                unmarked: {
                  drawn: chip.querySelectorAll('svg').length,
                  title: chip.getAttribute('title'),
                },
              };
            }"""
        )

        self.assertEqual(
            state["marked"],
            {
                "order": ["SPAN", "SPAN"],
                "mark": "Added automatically",
                "drawn": 1,
                "title": "Added automatically",
            },
        )
        self.assertEqual(state["unmarked"], {"drawn": 0, "title": None})

    def test_an_inline_alert_draws_only_its_own_icon(self):
        self.assertEqual(
            self.connect(
                '<inline-alert type="info" message="Heads up"></inline-alert>'
            ),
            {"drawn": 1, "bystanderKept": True},
        )


class ObserverScopeTests(PlaywrightTestCase):
    """The observer draws what changed, not the container around it.

    Each case changes one icon or adds one subtree, then checks every svg
    drawn before it is still the same node: a redraw of the parent would
    have replaced the siblings too - every row of a listing for one added
    row, every icon of the page for one element added under the body.
    """

    def setUp(self):
        super().setUp()
        self.page.set_content(
            "<!doctype html><html><body>"
            '<ul id="list"><li><i data-lucide="star"></i> A</li><li><i data-lucide="star"></i> B</li></ul>'
            '<span><i data-lucide="chevron-down" id="toggle"></i><i data-lucide="x"></i></span>'
            "</body></html>"
        )
        self.page.add_script_tag(path=str(STATIC / "vendor" / "lucide" / "lucide.js"))
        self.page.add_script_tag(path=str(STATIC / "lucide.js"))
        self.page.evaluate(
            """() => {
              initLucideIcons();
              observeLucideIcons();
              window.__drawn = Array.from(document.querySelectorAll('svg[data-lucide]'));
            }"""
        )

    def change(self, script, drawn):
        """Run ``script``, wait for ``drawn`` to hold, count the svgs replaced.

        ``drawn`` is a JS predicate only the observer's redraw can satisfy:
        the redraw runs on the next animation frame, so a condition the
        change itself already meets lets the count run before it.
        """
        self.page.evaluate(script)
        self.page.wait_for_function(drawn)
        return self.page.evaluate(
            "() => window.__drawn.filter((svg) => !document.contains(svg)).length"
        )

    def test_a_row_added_to_a_list_leaves_the_other_rows_alone(self):
        replaced = self.change(
            """() => {
              const row = document.createElement('li');
              row.innerHTML = '<i data-lucide="bell"></i> C';
              document.getElementById('list').appendChild(row);
            }""",
            """() => document.querySelector('#list svg[data-lucide="bell"]')""",
        )
        self.assertEqual(replaced, 0)

    def test_an_icon_added_under_the_body_leaves_the_page_alone(self):
        replaced = self.change(
            """() => {
              const icon = document.createElement('i');
              icon.setAttribute('data-lucide', 'inbox');
              document.body.appendChild(icon);
            }""",
            """() => document.querySelector('body > svg[data-lucide="inbox"]')""",
        )
        self.assertEqual(replaced, 0)

    def test_an_icon_renamed_in_place_leaves_its_neighbours_alone(self):
        replaced = self.change(
            """() => {
              window.__renamed = document.getElementById('toggle');
              window.__renamed.setAttribute('data-lucide', 'chevron-right');
            }""",
            # The renamed svg matches svg[data-lucide="chevron-right"] before
            # any redraw: only its leaving the document proves one ran.
            "() => !document.contains(window.__renamed)",
        )
        # The renamed svg itself is the one node that had to go.
        self.assertEqual(replaced, 1)
        self.assertEqual(
            self.page.evaluate(
                "() => document.getElementById('toggle').getAttribute('class')"
            ),
            "lucide lucide-chevron-right",
        )


class AlpineIconTests(PlaywrightTestCase):
    """Icons Alpine binds and clones, against the vendored Alpine bundle.

    The helper loads ahead of Alpine, as every page loads it, and the page's
    own first draw and observer start once Alpine has, as lucide_boot.js
    starts them on DOMContentLoaded.
    """

    ROW = (
        '<li><i data-lucide="star" class="w-4" x-show="open"></i>'
        '<template x-if="open"><span><i data-lucide="bell" :class="{ on: open }"></i></span></template>'
        '<span x-text="row"></span></li>'
    )

    def start(self, body, observe=True):
        self.page.set_content(f"<!doctype html><html><body>{body}</body></html>")
        self.page.add_script_tag(path=str(STATIC / "vendor" / "lucide" / "lucide.js"))
        self.page.add_script_tag(path=str(STATIC / "lucide.js"))
        self.page.add_script_tag(path=str(STATIC / "vendor" / "alpine" / "alpine.js"))
        if observe:
            self.page.evaluate("() => { initLucideIcons(); observeLucideIcons(); }")

    def listing(self, observe=True):
        self.start(
            '<div x-data="{ open: true, rows: [] }">'
            f'<ul><template x-for="row in rows" :key="row">{self.ROW}</template></ul></div>',
            observe=observe,
        )

    def test_an_x_for_row_is_drawn_and_bound(self):
        self.listing()
        state = self.page.evaluate(
            """async () => {
              const frames = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
              const scope = Alpine.$data(document.querySelector('[x-data]'));
              const read = () => Array.from(document.querySelectorAll('li'), (li) => ({
                star: li.querySelector('svg[data-lucide="star"]')?.style.display ?? null,
                bell: li.querySelector('svg[data-lucide="bell"]')?.getAttribute('class') ?? null,
                placeholders: li.querySelectorAll('[data-lucide]:not(svg)').length,
              }));
              scope.rows = ['a', 'b'];
              await frames();
              const open = read();
              scope.open = false;
              await frames();
              return { open, closed: read() };
            }"""
        )
        drawn = {"star": "", "bell": "lucide lucide-bell on", "placeholders": 0}
        self.assertEqual(state["open"], [drawn, drawn])
        closed = {"star": "none", "bell": None, "placeholders": 0}
        self.assertEqual(state["closed"], [closed, closed])

    def test_an_x_for_row_comes_out_drawn_without_the_observer(self):
        # Drawn in the template, before Alpine clones it: nothing is left for
        # the observer to swap on the next frame.
        self.listing(observe=False)
        rows = self.page.evaluate(
            """async () => {
              Alpine.$data(document.querySelector('[x-data]')).rows = ['a', 'b'];
              await Alpine.nextTick();
              return Array.from(document.querySelectorAll('li'), (li) => ({
                drawn: Array.from(li.querySelectorAll('svg[data-lucide]'), (svg) => svg.getAttribute('data-lucide')),
                placeholders: li.querySelectorAll('[data-lucide]:not(svg)').length,
              }));
            }"""
        )
        row = {"drawn": ["star", "bell"], "placeholders": 0}
        self.assertEqual(rows, [row, row])

    def test_an_icon_named_by_a_binding_follows_it(self):
        # Alpine names these as it starts, before the observer is there: an
        # svg drawn under the name the markup gives would keep its paths.
        self.start(
            "<div x-data=\"{ icon: 'star', rows: [{ id: 1, icon: 'star' }] }\">"
            '<i data-lucide="bell" class="page" :data-lucide="icon"></i><ul>'
            '<template x-for="row in rows" :key="row.id"><li>'
            '<i data-lucide="bell" class="named" :data-lucide="row.icon"></i>'
            '<i class="bound" :data-lucide="row.icon"></i>'
            "</li></template></ul></div>"
        )
        state = self.page.evaluate(
            """async () => {
              const frames = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
              const read = () => Array.from(document.querySelectorAll('svg'), (svg) => svg.getAttribute('class'));
              await frames();
              const first = read();
              const scope = Alpine.$data(document.querySelector('[x-data]'));
              scope.icon = 'inbox';
              scope.rows[0].icon = 'inbox';
              await frames();
              return { first, then: read() };
            }"""
        )
        self.assertEqual(
            state,
            {
                "first": [
                    "lucide lucide-star page",
                    "lucide lucide-star named",
                    "lucide lucide-star bound",
                ],
                "then": [
                    "lucide lucide-inbox page",
                    "lucide lucide-inbox named",
                    "lucide lucide-inbox bound",
                ],
            },
        )

    def test_an_icon_named_by_an_object_binding_is_drawn_under_that_name(self):
        self.start(
            "<div x-data=\"{ icon: 'star', rows: [{ id: 1, icon: 'star' }] }\">"
            '<i data-lucide="bell" class="page" x-bind="{ \'data-lucide\': icon }"></i><ul>'
            '<template x-for="row in rows" :key="row.id"><li>'
            '<i data-lucide="bell" class="row" x-bind="{ \'data-lucide\': row.icon }"></i>'
            "</li></template></ul></div>"
        )
        drawn = self.page.evaluate(
            """async () => {
              await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
              return Array.from(document.querySelectorAll('svg'), (svg) => svg.getAttribute('class'));
            }"""
        )
        self.assertEqual(drawn, ["lucide lucide-star page", "lucide lucide-star row"])

    def test_the_page_icons_are_drawn_before_alpine_binds_them(self):
        self.start(
            '<div x-data="{ open: true, seen: null,'
            " init() { this.seen = this.$el.querySelector('[data-lucide]').tagName.toLowerCase() } }\">"
            '<i data-lucide="star" x-show="open"></i></div>',
            observe=False,
        )
        state = self.page.evaluate(
            """async () => {
              const scope = Alpine.$data(document.querySelector('[x-data]'));
              const svg = document.querySelector('svg[data-lucide="star"]');
              scope.open = false;
              // x-show hides on a nextTick of its own.
              await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
              return { seen: scope.seen, hidden: svg?.style.display === 'none' };
            }"""
        )
        self.assertEqual(state, {"seen": "svg", "hidden": True})

    def test_drawing_the_page_again_leaves_its_drawn_icons_alone(self):
        self.start(
            '<div x-data="{}"><i data-lucide="star"></i></div><i data-lucide="bell"></i>'
        )
        kept = self.page.evaluate(
            """() => {
              const before = Array.from(document.querySelectorAll('svg[data-lucide]'));
              initLucideIcons();
              return before.length === 2 && before.every((svg) => svg.isConnected);
            }"""
        )
        self.assertTrue(kept)
