from workspace.users.tests.settings_api import SettingsApiTestCase


class CallsSettingsTests(SettingsApiTestCase):
    module = "calls"

    def test_sounds_are_on_or_off(self):
        self.assertAccepts("sounds", [False, True])
        self.assertRefuses("sounds", ["loud", 11])
