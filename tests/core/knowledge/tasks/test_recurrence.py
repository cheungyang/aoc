import unittest
from datetime import date

from core.knowledge.tasks.recurrence import (
    ShiftedDates,
    UnsupportedRecurrenceError,
    extract_recurrence,
    has_recurrence_marker,
    next_occurrence_date,
    next_task_dates,
    parse_recurrence,
)


class TestExtractAndParseRecurrence(unittest.TestCase):

    def test_extract_all_vault_rule_shapes(self):
        cases = {
            "- [ ] Task 🔁 every day 📅 2026-11-30": "every day",
            "- [ ] Task 🔁 every week ⏳ 2026-11-30": "every week",
            "- [ ] Task ⏫ 🔁 every month  📅 2026-11-15 %% aoc_id abc %%": "every month",
            "- [ ] Task 🔁 every 3 months 🛫 2026-04-01 📅 2026-06-25": "every 3 months",
            "- [ ] Task 🔁 every 6 months 📅 2026-12-25": "every 6 months",
            "- [ ] Task 🔁 every year 🛫 2025-10-01 📅 2025-12-25": "every year",
            "- [ ] Task 🔁 every 2 weeks on Wednesday 📅 2026-11-18": "every 2 weeks on wednesday",
            "- [ ] Task 🔁 every month #p/money": "every month",
            "- [ ] Plain task 📅 2026-11-30": None,
            "- [ ] Bare marker 🔁 📅 2026-11-30": None,
            "- [ ] Commented %% 🔁 every day %%": None,
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertEqual(extract_recurrence(line), expected)

    def test_has_recurrence_marker_ignores_comments(self):
        self.assertTrue(has_recurrence_marker("- [ ] Stretch 🔁 every day"))
        self.assertTrue(has_recurrence_marker("- [ ] Bare 🔁 📅 2026-11-30"))
        self.assertFalse(has_recurrence_marker("- [ ] Normal %% 🔁 every day %%"))

    def test_parse_valid_rules(self):
        r = parse_recurrence("every day")
        self.assertEqual((r.interval, r.unit, r.weekday), (1, "day", None))

        r = parse_recurrence("Every  3   Months")
        self.assertEqual((r.interval, r.unit, r.weekday, r.raw), (3, "month", None, "every 3 months"))

        r = parse_recurrence("every 2 weeks on wednesday")
        self.assertEqual((r.interval, r.unit, r.weekday), (2, "week", 2))

        r = parse_recurrence("every 1 year")
        self.assertEqual((r.interval, r.unit, r.weekday), (1, "year", None))

    def test_parse_rejects_unsupported_rules(self):
        bad = [
            "",
            None,
            "every month when done",
            "every weekday",
            "every month on the 15th",
            "every month on monday",
            "every 0 days",
            "daily",
        ]
        for rule in bad:
            with self.subTest(rule=rule):
                with self.assertRaises(UnsupportedRecurrenceError):
                    parse_recurrence(rule)


class TestNextDates(unittest.TestCase):

    def test_basic_steps(self):
        today = date(2026, 11, 30)
        self.assertEqual(next_occurrence_date(date(2026, 11, 30), parse_recurrence("every day"), today), (date(2026, 12, 1), 0))
        self.assertEqual(next_occurrence_date(date(2026, 11, 30), parse_recurrence("every week"), today), (date(2026, 12, 7), 0))
        self.assertEqual(next_occurrence_date(date(2026, 11, 30), parse_recurrence("every month"), today), (date(2026, 12, 30), 0))
        self.assertEqual(next_occurrence_date(date(2026, 11, 30), parse_recurrence("every 3 months"), today), (date(2027, 2, 28), 0))
        self.assertEqual(next_occurrence_date(date(2026, 11, 30), parse_recurrence("every 6 months"), today), (date(2027, 5, 30), 0))
        self.assertEqual(next_occurrence_date(date(2026, 11, 30), parse_recurrence("every year"), today), (date(2027, 11, 30), 0))

    def test_weekday_rules(self):
        rule = parse_recurrence("every 2 weeks on wednesday")
        # Anchor already on Wednesday
        self.assertEqual(
            next_occurrence_date(date(2026, 11, 11), rule, date(2026, 11, 11)),
            (date(2026, 11, 25), 0),
        )
        # Anchor on Thursday -> Wednesday of +2 weeks
        self.assertEqual(
            next_occurrence_date(date(2026, 11, 12), rule, date(2026, 11, 12)),
            (date(2026, 11, 25), 0),
        )
        # Anchor on Tuesday -> Wednesday of same week is strictly after anchor
        self.assertEqual(
            next_occurrence_date(date(2026, 11, 10), parse_recurrence("every week on wednesday"), date(2026, 11, 10)),
            (date(2026, 11, 11), 0),
        )

    def test_late_close_skips_missed_occurrences(self):
        # Dunkin example from vault: due 2026-06-25, closed 2026-08-03 -> skips July, lands on August
        self.assertEqual(
            next_occurrence_date(date(2026, 6, 25), parse_recurrence("every month"), date(2026, 8, 3)),
            (date(2026, 8, 25), 1),
        )
        # Landing exactly on today counts as valid (0 skipped after 1 step)
        self.assertEqual(
            next_occurrence_date(date(2026, 10, 30), parse_recurrence("every month"), date(2026, 11, 30)),
            (date(2026, 11, 30), 0),
        )

    def test_month_end_clamp_without_drift(self):
        # Jan 31 + 1 month = Feb 28; skipping Feb lands on Mar 31 (not Mar 28!)
        rule = parse_recurrence("every month")
        self.assertEqual(
            next_occurrence_date(date(2026, 1, 31), rule, date(2026, 1, 31)),
            (date(2026, 2, 28), 0),
        )
        self.assertEqual(
            next_occurrence_date(date(2026, 1, 31), rule, date(2026, 3, 15)),
            (date(2026, 3, 31), 1),
        )
        # Leap year Feb 29
        self.assertEqual(
            next_occurrence_date(date(2024, 2, 29), parse_recurrence("every year"), date(2024, 2, 29)),
            (date(2025, 2, 28), 0),
        )
        self.assertEqual(
            next_occurrence_date(date(2024, 2, 29), parse_recurrence("every year"), date(2028, 1, 1)),
            (date(2028, 2, 29), 3),
        )

    def test_secondary_dates_shift_by_same_day_delta(self):
        # Real vault example: 🛫 2026-04-01 📅 2026-06-25 under every 3 months -> 🛫 2026-07-02 📅 2026-09-25
        shifted = next_task_dates(
            due=date(2026, 6, 25),
            scheduled=None,
            start=date(2026, 4, 1),
            rule=parse_recurrence("every 3 months"),
            today=date(2026, 6, 30),
        )
        self.assertEqual(shifted, ShiftedDates(due=date(2026, 9, 25), scheduled=None, start=date(2026, 7, 2), skipped=0))

        # Scheduled is reference when due is absent
        shifted_sched = next_task_dates(
            due=None,
            scheduled=date(2026, 11, 10),
            start=date(2026, 11, 5),
            rule=parse_recurrence("every month"),
            today=date(2026, 11, 10),
        )
        self.assertEqual(
            shifted_sched,
            ShiftedDates(due=None, scheduled=date(2026, 12, 10), start=date(2026, 12, 5), skipped=0),
        )

        # Start is reference when both due and scheduled are absent
        shifted_start = next_task_dates(
            due=None,
            scheduled=None,
            start=date(2027, 1, 1),
            rule=parse_recurrence("every month"),
            today=date(2026, 11, 30),
        )
        self.assertEqual(
            shifted_start,
            ShiftedDates(due=None, scheduled=None, start=date(2027, 2, 1), skipped=0),
        )

        # Dateless recurring task stays dateless
        shifted_none = next_task_dates(
            due=None,
            scheduled=None,
            start=None,
            rule=parse_recurrence("every day"),
            today=date(2026, 11, 30),
        )
        self.assertEqual(shifted_none, ShiftedDates(due=None, scheduled=None, start=None, skipped=0))


if __name__ == "__main__":
    unittest.main()
