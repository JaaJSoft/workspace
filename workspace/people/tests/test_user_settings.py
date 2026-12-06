from workspace.users.tests.settings_api import SettingsApiTestCase


class PeopleSettingsTests(SettingsApiTestCase):
    module = "people"

    def test_sort(self):
        self.assertAccepts("sort", ["name", "recently_added", "most_contacted"])
        self.assertRefuses("sort", ["", "created_at", "Name", 1])

    def test_sidebar_collapsed(self):
        self.assertAccepts("sidebar_collapsed", [True, False])
