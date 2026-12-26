"""E2E: the grid is drawn at its full size when the agenda gives way to it.

The agenda is not a FullCalendar view: the page hides the grid while it is on
screen, and FullCalendar measures nothing in a hidden box.
"""

from __future__ import annotations

from workspace.common.tests.e2e.base import PlaywrightTestCase

AGENDA_SHOWN = """() => {
    const box = document.querySelector('.calendar-fc-container');
    return box.querySelector('.fc-view') !== null && box.clientWidth === 0;
}"""

GRID_FILLS_ITS_BOX = """(view) => {
    const box = document.querySelector('.calendar-fc-container');
    const tables = [...box.querySelectorAll(`.fc-${view}-view table`)];
    return box.clientWidth > 0 && tables.length > 0
        && tables.every((table) => table.offsetWidth > box.clientWidth * 0.9);
}"""

SCROLL_TOP = (
    "document.querySelector('.fc-timegrid-slots').closest('.fc-scroller').scrollTop"
)

VIEWS = {
    "month": ("m", "dayGridMonth"),
    "week": ("w", "timeGridWeek"),
    "day": ("d", "timeGridDay"),
}


class GridAfterAgendaTests(PlaywrightTestCase):
    def setUp(self):
        super().setUp()
        self.login_as(self.create_user(username="planner"))

    def _land_on(self, slug):
        self.page.goto(f"{self.live_server_url}/calendar?view={slug}")
        if slug == "agenda":
            self.page.wait_for_function(AGENDA_SHOWN)
        else:
            self._wait_for_full_grid(slug)
        # An event list that arrives late makes FullCalendar measure again,
        # which would hide a grid drawn at the wrong size.
        self.page.wait_for_load_state("networkidle")

    def _wait_for_full_grid(self, slug):
        self.page.wait_for_function(
            GRID_FILLS_ITS_BOX, arg=VIEWS[slug][1], timeout=5000
        )

    def test_the_grid_left_for_the_agenda_comes_back_at_full_width(self):
        for slug, (key, _) in VIEWS.items():
            with self.subTest(view=slug):
                self._land_on("month")
                self.page.keyboard.press("a")
                self.page.wait_for_function(AGENDA_SHOWN)

                self.page.keyboard.press(key)

                self._wait_for_full_grid(slug)

    def test_the_grid_is_full_width_when_the_page_opened_on_the_agenda(self):
        for slug, (key, _) in VIEWS.items():
            with self.subTest(view=slug):
                self._land_on("agenda")

                self.page.keyboard.press(key)

                self._wait_for_full_grid(slug)

    def test_the_week_opens_at_its_usual_hour_after_the_agenda(self):
        self._land_on("week")
        self.page.wait_for_function(f"{SCROLL_TOP} > 0")
        usual = self.page.evaluate(SCROLL_TOP)
        self._land_on("agenda")

        self.page.keyboard.press("w")

        self.page.wait_for_function(
            f"(usual) => {SCROLL_TOP} === usual", arg=usual, timeout=5000
        )
