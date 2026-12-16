"""Nothing a person reads or taps sits under the bars a phone draws.

A page asks for `viewport-fit=cover`, so it spans the whole screen, and
`env(safe-area-inset-*)` says how far in the status bar and the gesture bar
reach. The shell keeps clear of those bands in a handful of rules (Safe areas,
scripts/frontend/input.css), and each has a way to go wrong that no desktop
shows, where every inset is 0. So the insets are set here, through the
DevTools protocol, and the assertions are on computed geometry.

Chat and Files are the vehicles, not the subject: the shell is shared.

Skipped unless E2E=1 is set.
"""

from __future__ import annotations

from workspace.chat.models import Conversation, ConversationMember, Message
from workspace.chat.services.rendering import render_message_body
from workspace.common.tests.e2e.base import TOUCH_CONTEXT, PlaywrightTestCase

STATUS_BAR = 44
GESTURE_BAR = 30
# A phone held sideways has its notch and its gesture bar on the sides.
SIDE_BAR = 40

BOX = """(selector) => {
  const box = document.querySelector(selector).getBoundingClientRect();
  return { top: Math.round(box.top), bottom: Math.round(box.bottom) };
}"""

EDGES = """(selector) => {
  const box = document.querySelector(selector).getBoundingClientRect();
  return {
    top: Math.round(box.top), bottom: Math.round(box.bottom),
    left: Math.round(box.left), right: Math.round(box.right),
  };
}"""

# A right-click at a point of the screen, on the message that is there or not:
# the menu opens where the pointer says, whatever is under it.
OPEN_MESSAGE_MENU = """([x, y]) => {
  document.querySelector('[data-message-uuid]').dispatchEvent(
    new MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: x, clientY: y }),
  );
}"""

# A panel with more rows than any screen holds, opened at the pointer.
OPEN_TALL_PANEL = """([x, y]) => {
  const panel = document.createElement('div');
  panel.id = 'safe-area-panel';
  panel.className = 'floating-panel fixed w-56';
  panel.style.setProperty('--panel-x', x + 'px');
  panel.style.setProperty('--panel-y', y + 'px');
  panel.innerHTML = '<div style="height: 3000px"></div>';
  document.body.appendChild(panel);
}"""

# The way a thread panel borrows the page's one picker: a trigger is whatever
# says where it is.
OPEN_EMOJI_PICKER = """(rect) => window.dispatchEvent(new CustomEvent('chat:open-emoji-picker', {
  detail: { mode: 'reaction', anchor: { getBoundingClientRect: () => rect }, msgUuid: null, requester: null },
}))"""

# A hover card as the engine leaves it once shown: hung from a point over or
# under its trigger, then filled with more than that side has room for.
OPEN_HOVER_CARD = """([placement, top]) => {
  document.getElementById('safe-area-card')?.remove();
  const card = document.createElement('div');
  card.id = 'safe-area-card';
  card.className = 'hover-card fixed w-64';
  card.dataset.placement = placement;
  card.style.left = '200px';
  card.style.top = top + 'px';
  card.style.setProperty('--card-top', top + 'px');
  card.style.transform = 'translateX(-50%)' + (placement === 'top' ? ' translateY(-100%)' : '');
  card.innerHTML = '<div style="height: 400px"></div>';
  document.body.appendChild(card);
}"""

FOCUSED_BOX = """() => {
  const box = document.activeElement.getBoundingClientRect();
  return { top: Math.round(box.top), bottom: Math.round(box.bottom) };
}"""

# Opened by hand so the case holds whatever dialogs the pages have: the box
# is as tall as the dialog lets it be.
OPEN_DIALOG = """(boxHtml) => {
  const dialog = document.createElement('dialog');
  dialog.className = 'modal';
  dialog.id = 'safe-area-dialog';
  dialog.innerHTML = boxHtml;
  document.body.appendChild(dialog);
  dialog.showModal();
}"""


class SafeAreaTests(PlaywrightTestCase):
    CONTEXT_OPTIONS = TOUCH_CONTEXT

    def setUp(self):
        super().setUp()
        self.user = self.create_user(username="alice")
        peer = self.create_user(username="bob")
        self.conversation = Conversation.objects.create(
            kind=Conversation.Kind.DM, created_by=self.user
        )
        ConversationMember.objects.create(
            conversation=self.conversation, user=self.user
        )
        ConversationMember.objects.create(conversation=self.conversation, user=peer)
        self.message = Message.objects.create(
            conversation=self.conversation,
            author=peer,
            body="hello",
            body_html=render_message_body("hello"),
        )
        self.login_as(self.user)
        self.devtools = self.context.new_cdp_session(self.page)
        self._set_insets(top=STATUS_BAR, bottom=GESTURE_BAR)
        self.floor = TOUCH_CONTEXT["viewport"]["height"] - GESTURE_BAR

    def _set_insets(self, **insets):
        self.devtools.send("Emulation.setSafeAreaInsetsOverride", {"insets": insets})

    def _open(self, path, ready):
        self.page.goto(f"{self.live_server_url}{path}")
        self.page.wait_for_selector(ready, state="attached")

    def _box(self, selector):
        return self.page.evaluate(BOX, selector)

    def assertClear(self, box):
        self.assertGreaterEqual(box["top"], STATUS_BAR, box)
        self.assertLessEqual(box["bottom"], self.floor, box)

    def test_a_page_asks_for_the_insets(self):
        # A phone reports them only to a page that does, where the protocol
        # reports them to any: without this every case below holds here and
        # none does on a phone.
        self._open("/chat", ".drawer-side nav button")
        viewport = self.page.evaluate(
            "document.querySelector('meta[name=viewport]').content"
        )
        self.assertIn("viewport-fit=cover", viewport)

    def test_the_bottom_bar_of_a_list_stays_above_the_gesture_bar(self):
        self._open("/chat", ".drawer-side nav button")
        bottoms = self.page.evaluate(
            """() => Array.from(
              document.querySelectorAll('.drawer-side nav button'),
              (button) => Math.round(button.getBoundingClientRect().bottom),
            )"""
        )
        self.assertTrue(bottoms)
        self.assertLessEqual(max(bottoms), self.floor, bottoms)

    def test_a_sidebar_that_is_the_page_stays_between_the_side_bars(self):
        # Below lg the Chat list takes the whole width, which is the screen's
        # less what the body gave up on each side.
        self._set_insets(left=SIDE_BAR, right=SIDE_BAR)
        self._open("/chat", ".drawer-side nav button")
        edges = self.page.evaluate(
            """() => {
              const box = document.querySelector('.drawer-side > aside').getBoundingClientRect();
              return { left: Math.round(box.left), right: Math.round(box.right) };
            }"""
        )
        self.assertGreaterEqual(edges["left"], SIDE_BAR, edges)
        self.assertLessEqual(
            edges["right"], TOUCH_CONTEXT["viewport"]["width"] - SIDE_BAR, edges
        )

    def test_the_composer_stays_above_the_gesture_bar(self):
        self._open(f"/chat/{self.conversation.uuid}", f"#msg-{self.message.uuid}")
        # Opening a conversation ends by focusing its composer.
        self.page.wait_for_function(
            "document.activeElement && document.activeElement.tagName === 'TEXTAREA'"
        )
        self.assertClear(self.page.evaluate(FOCUSED_BOX))

    def test_the_navbar_runs_under_the_status_bar_and_its_content_below(self):
        self._open("/chat", "#navbar-brand")
        self.assertEqual(self._box(".navbar")["top"], 0)
        self.assertGreaterEqual(self._box("#navbar-brand")["top"], STATUS_BAR)

    def test_the_navbar_of_a_page_that_scrolls_stays_below_the_status_bar(self):
        # The body's padding leaves with the content here, where the body of
        # a module page does not scroll.
        self._open("/users/settings", "#navbar-brand")
        self.page.evaluate("window.scrollTo(0, 400)")
        self.page.wait_for_function("window.scrollY > 0")
        self.assertEqual(self._box(".navbar")["top"], 0)
        self.assertGreaterEqual(self._box("#navbar-brand")["top"], STATUS_BAR)

    def test_an_off_canvas_sidebar_keeps_clear_of_both_bars(self):
        self._open("/files", ".drawer-side aside")
        self.page.evaluate("document.getElementById('files-drawer').checked = true")
        self.page.wait_for_function(
            "document.querySelector('.drawer-side aside').getBoundingClientRect().left >= 0"
        )
        # Its top is under the navbar, taller by the status bar.
        self.assertGreaterEqual(
            self._box(".drawer-side aside > :first-child")["top"],
            self._box(".navbar")["bottom"],
        )
        self.assertLessEqual(
            self._box(".drawer-side aside > :last-child")["bottom"], self.floor
        )

    def test_a_toast_keeps_clear_of_both_bars(self):
        self._open("/chat", "#app-alerts-container")
        for position in ("bottom-right", "top-right"):
            with self.subTest(position=position):
                self.page.evaluate(
                    "(position) => AppAlert.show({ message: 'Saved', position, duration: 0 })",
                    position,
                )
                self.assertClear(self._box("#app-alerts-container"))

    def test_a_context_menu_opened_in_a_corner_stays_between_the_bars(self):
        # The panel places itself: its script hands it the pointer and no more.
        self._set_insets(
            top=STATUS_BAR, bottom=GESTURE_BAR, left=SIDE_BAR, right=SIDE_BAR
        )
        width = TOUCH_CONTEXT["viewport"]["width"]
        height = TOUCH_CONTEXT["viewport"]["height"]
        self._open(f"/chat/{self.conversation.uuid}", f"#msg-{self.message.uuid}")
        for corner, point in {
            "top left": [0, 0],
            "bottom right": [width, height],
        }.items():
            with self.subTest(corner=corner):
                self.page.evaluate(OPEN_MESSAGE_MENU, point)
                self.page.wait_for_selector("#message-context-menu", state="visible")
                edges = self.page.evaluate(EDGES, "#message-context-menu")
                self.assertClear(edges)
                self.assertGreaterEqual(edges["left"], SIDE_BAR, edges)
                self.assertLessEqual(edges["right"], width - SIDE_BAR, edges)
                self.page.keyboard.press("Escape")
                self.page.wait_for_selector("#message-context-menu", state="hidden")

    def test_a_panel_taller_than_the_screen_scrolls_between_the_bars(self):
        # Pinned by its top alone it would run off the bottom, its last rows
        # out of reach.
        self._open("/chat", "#navbar-brand")
        self.page.evaluate(OPEN_TALL_PANEL, [200, 400])
        self.assertClear(self._box("#safe-area-panel"))
        self.assertTrue(
            self.page.evaluate(
                """() => {
                  const panel = document.getElementById('safe-area-panel');
                  return panel.scrollHeight > panel.clientHeight;
                }"""
            )
        )

    def test_the_emoji_picker_stays_between_the_bars(self):
        # It picks a side of its trigger from a script, then is a panel like
        # the others. This trigger leaves it room on neither side, and no room
        # to its right.
        self._open(f"/chat/{self.conversation.uuid}", f"#msg-{self.message.uuid}")
        self.page.evaluate(OPEN_EMOJI_PICKER, {"left": 300, "top": 200, "bottom": 700})
        self.page.wait_for_selector("emoji-picker", state="visible")
        edges = self.page.evaluate(
            """() => {
              const box = document.querySelector('emoji-picker').parentElement.getBoundingClientRect();
              return {
                top: Math.round(box.top), bottom: Math.round(box.bottom), right: Math.round(box.right),
              };
            }"""
        )
        self.assertClear(edges)
        self.assertLessEqual(edges["right"], TOUCH_CONTEXT["viewport"]["width"], edges)

    def test_a_hover_card_taller_than_its_side_stays_between_the_bars(self):
        # Its side is picked before its content is in: a contact with many
        # rows outgrows it.
        self._open("/chat", "#navbar-brand")
        for placement, top in {"top": 262, "bottom": 700}.items():
            with self.subTest(placement=placement):
                self.page.evaluate(OPEN_HOVER_CARD, [placement, top])
                self.assertClear(self._box("#safe-area-card"))

    def test_a_script_is_told_the_room_the_bars_leave(self):
        # What a hover card and the emoji picker pick their side from. The
        # insets reach the script through the stylesheet, which a unit test
        # of the script stubs.
        self._open("/chat", "#navbar-brand")
        self.assertEqual(
            self.page.evaluate("safeViewport()"),
            {
                "top": STATUS_BAR,
                "left": 0,
                "right": TOUCH_CONTEXT["viewport"]["width"],
                "bottom": self.floor,
            },
        )

    def test_a_dialog_is_laid_out_between_the_bars(self):
        boxes = {
            "as tall as the dialog": '<div class="modal-box w-full h-full max-w-none"></div>',
            "taller than the screen": (
                '<div class="modal-box"><div style="height: 3000px"></div></div>'
            ),
        }
        for name, box_html in boxes.items():
            with self.subTest(box=name):
                self._open("/chat", "#navbar-brand")
                self.page.evaluate(OPEN_DIALOG, box_html)
                # The box opens through a scale transition, which the measure includes.
                self.page.wait_for_timeout(500)
                self.assertClear(self._box("#safe-area-dialog .modal-box"))
