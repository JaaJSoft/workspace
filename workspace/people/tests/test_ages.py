from datetime import date

from django.test import SimpleTestCase

from workspace.people.services.ages import age_in_months, age_label


class AgeInMonthsTests(SimpleTestCase):
    def test_counts_the_whole_months_lived(self):
        born = date(2023, 5, 14)

        self.assertEqual(age_in_months(born, date(2023, 5, 14)), 0)
        self.assertEqual(age_in_months(born, date(2023, 6, 13)), 0)
        self.assertEqual(age_in_months(born, date(2023, 6, 14)), 1)
        self.assertEqual(age_in_months(born, date(2026, 5, 13)), 35)
        self.assertEqual(age_in_months(born, date(2026, 5, 14)), 36)

    def test_a_month_too_short_for_the_birth_day_completes_on_its_last_day(self):
        self.assertEqual(age_in_months(date(2025, 1, 31), date(2025, 2, 27)), 0)
        self.assertEqual(age_in_months(date(2025, 1, 31), date(2025, 2, 28)), 1)
        self.assertEqual(age_in_months(date(2024, 2, 29), date(2025, 2, 28)), 12)

    def test_nothing_before_the_birth_or_without_a_date(self):
        self.assertIsNone(age_in_months(date(2023, 5, 14), date(2023, 5, 13)))
        self.assertIsNone(age_in_months(None, date(2023, 5, 14)))
        self.assertIsNone(age_in_months(date(2023, 5, 14), None))


class AgeLabelTests(SimpleTestCase):
    def test_a_baby_is_counted_in_months_then_in_years(self):
        self.assertEqual(age_label(0), "Less than a month")
        self.assertEqual(age_label(1), "1 month")
        self.assertEqual(age_label(23), "23 months")
        self.assertEqual(age_label(24), "2 years")
        self.assertEqual(age_label(47), "3 years")
