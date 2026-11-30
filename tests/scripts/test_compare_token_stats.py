"""The reports in scripts/compare_token_stats.py: the voice baseline, agent health, and the weekly trend."""
import io
import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import contextmanager, redirect_stdout
from datetime import datetime
from unittest import mock
from zoneinfo import ZoneInfo

from core.channel.chunks import safe_chunks
from core.config.models import FLASH, FLASH_LITE, PRO
from core.scheduler.script_runner import check_script, resolve_script_path, write_reason
from core.storage.sessions import SessionStore
from scripts.compare_token_stats import (MIN_SAMPLES, NO_MODEL, NO_SURFACE, _agent_for_table, _percentile,
                                         complete_weeks, get_health_stats, get_stats, get_voice_stats,
                                         get_weekly_stats, has_work, main, print_voice_stats, weekly_text)

LA = ZoneInfo("America/Los_Angeles")


def at(month, day, hour=12, minute=0):
    """A moment in 2026 on the Los Angeles clock, as epoch seconds."""
    return datetime(2026, month, day, hour, minute, tzinfo=LA).timestamp()


# A Monday morning, when the schedule runs: the last complete week began Nov 23.
NOW = at(11, 30, 9, 5)


@contextmanager
def written_at(ts):
    """Rows the session store writes inside are stamped `ts`."""
    with mock.patch("core.storage.sessions.time.time", return_value=ts):
        yield


class TestVoiceStats(unittest.TestCase):

    def test_voice_tokens_and_turn_traces(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "memory.db")
            store = SessionStore(db)
            session = "main:discord:general"
            store.append_token_usage(session, "m", 1000, 50, 0.0, surface="voice")
            store.append_token_usage(session, "m", 900, 40, 0.0, surface="text")
            store.append_token_usage("day-planner:tool:day-planning", "m", 2000, 80, 0.0, surface="voice")
            store.append_turn_trace(session, {
                "ttfa_ms": 4000, "deltas": {"stt_done": 1500, "first_token": 2000},
                "events": [{"kind": "model_call"}, {"kind": "tool_start"}, {"kind": "model_call"}],
            })
            store.append_turn_trace(session, {"ttfa_ms": None, "outcome": "cancelled", "deltas": {}, "events": []})

            stats = get_voice_stats(db_path=db)

        self.assertEqual(stats["calls"], 2, "text-surface rows are not voice")
        self.assertEqual((stats["in_tokens"], stats["out_tokens"]), (3000, 130))
        self.assertEqual(stats["agents"]["day-planner"], [1, 2000, 80])
        self.assertEqual(stats["turns"], 2)
        self.assertEqual(dict(stats["outcomes"]), {"answered": 1, "cancelled": 1})
        self.assertEqual(stats["ttfa"], [4000])
        self.assertEqual(stats["stages"]["stt_done"], [1500])
        self.assertEqual(sorted(stats["model_calls"]), [0, 2])

    def test_a_voice_window_can_end_before_now(self):
        """The first_token check: the weeks before shadow mode, against the weeks in it."""
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "memory.db")
            store = SessionStore(db)
            for at, ms in ((1000.0, 1800), (2000.0, 2600)):
                with mock.patch("core.storage.sessions.time.time", return_value=at):
                    store.append_turn_trace("main:discord:general",
                                            {"ttfa_ms": ms, "deltas": {"first_token": ms}, "events": []})

            before = get_voice_stats(db_path=db, since_ts=0, until_ts=1500)
            during = get_voice_stats(db_path=db, since_ts=1500)

        self.assertEqual(before["stages"]["first_token"], [1800])
        self.assertEqual(during["stages"]["first_token"], [2600])

    LIGHT, AGENT = {"kind": "model_call", "light": True}, {"kind": "model_call"}
    LIGHT_TURNS = [
        [LIGHT, {"kind": "handover", "agent": "main"}, AGENT, AGENT],
        [LIGHT, {"kind": "handover", "depth": "low", "marker": "found"}, AGENT],   # traced before the light call
                                                                                   # only said the first line
        [LIGHT, {"kind": "light_fallback", "reason": "deadline", "ms": 1500}, AGENT],
        [LIGHT, {"kind": "light_fallback", "reason": "refused", "ms": 80}, AGENT, AGENT],
        [LIGHT],                                                    # answered on the light call, before it couldn't
        [AGENT],                                                    # on the agent's own model only
        [],                                                         # a voice hook: no model call
    ]

    def _light_turns_db(self, tmp):
        db = os.path.join(tmp, "memory.db")
        store = SessionStore(db)
        for events in self.LIGHT_TURNS:
            store.append_turn_trace("main:discord:general", {"ttfa_ms": 900, "deltas": {}, "events": events})
        return db

    def test_light_first_calls_their_hand_overs_and_fallbacks(self):
        """Whether the light first call is live: the turns that made one, how many
        handed over, and how many fell back to the agent's model, and why."""
        with tempfile.TemporaryDirectory() as tmp:
            stats = get_voice_stats(db_path=self._light_turns_db(tmp))

        self.assertEqual(stats["light_turns"], 5)
        self.assertEqual(stats["handovers"], 2)
        self.assertEqual(dict(stats["fallbacks"]), {"deadline": 1, "refused": 1})
        self.assertEqual(sorted(stats["model_calls"]), [0, 1, 1, 2, 2, 3, 3])

    def test_the_report_says_whether_the_light_call_is_live(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(out):
            print_voice_stats(db_path=self._light_turns_db(tmp))

        printed = out.getvalue()
        self.assertRegex(printed, r"Light first calls +\| +5   of 6 voice turns that called a model\n")
        self.assertRegex(printed, r"Handed over +\| +2   fell back 2 \{'deadline': 1, 'refused': 1\}\n")

    def test_health_counts_round_trips_and_dead_ends(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "memory.db")
            store = SessionStore(db)
            session = "home-steward:discord:home-automation"
            store.append_message(session, "user", "lights off")
            for _ in range(3):
                store.append_token_usage(session, "m", 100, 10, 0.0, surface="voice")
            store.append_message(session, "system", "Tool Output [0.1s]: <errors>Error: Agent home-steward "
                                                    "does not have permission to perform 'read' on path pkm/x</errors>")
            store.append_message(session, "user", "thanks")
            store.append_token_usage(session, "m", 100, 10, 0.0, surface="voice")
            store.append_message(session, "system", "Tool Output [0.0s]: <load_skill_response><errors>"
                                                    "Error loading skill: nope</errors></load_skill_response>")
            store.append_message(session, "user", "never answered")  # no model call: not a turn

            stats = get_health_stats(db_path=db)

        self.assertEqual(stats["calls"][("home-steward", "voice")], [3, 1])
        self.assertEqual(len(stats["denied"]["home-steward"]), 1)
        self.assertEqual(len(stats["skill_failures"]["home-steward"]), 1)

    def test_token_periods_include_archived_tables(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "memory.db")
            store = SessionStore(db)
            store.append_token_usage("day-planner:tool:day-planning", "m", 100, 10, 50.0, execution_time=2.0)
            store.archive_session("day-planner:tool:day-planning")
            store.append_token_usage("main:discord:general", "m", 300, 30, 0.0)

            historical, current = get_stats(db_path=db, cutoff_ts=0)

        self.assertEqual(historical["calls"], 0)
        self.assertEqual((current["calls"], current["in_tokens"], current["out_tokens"]), (2, 400, 40))
        self.assertEqual(current["cached_weighted"], 50.0)
        self.assertEqual((current["exec_time"], current["exec_calls"]), (2.0, 1))
        self.assertEqual(dict(current["agents"]), {"day-planner": [110, 1, 100, 50.0], "main": [330, 1, 300, 0.0]})

    def test_the_reports_read_the_tables_moved_to_archive_db(self):
        """Startup moves archived sessions to archive.db beside memory.db (SessionStore.archive_inactive)."""
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "memory.db")
            store = SessionStore(db)
            session = "home-steward:discord:home-automation"
            store.append_message(session, "user", "lights off")
            store.append_token_usage(session, "m", 100, 10, 0.0, surface="voice")
            store.append_turn_trace(session, {"ttfa_ms": 1200, "deltas": {}, "events": []})
            store.archive_session(session)
            self.assertEqual(store.archive_inactive([]), (1, 3))
            store.append_token_usage("main:discord:general", "m", 300, 30, 0.0, surface="voice")

            _, current = get_stats(db_path=db, cutoff_ts=0)
            voice = get_voice_stats(db_path=db)
            health = get_health_stats(db_path=db)

        self.assertEqual((current["calls"], current["in_tokens"]), (2, 400))
        self.assertEqual((voice["calls"], voice["turns"], voice["ttfa"]), (2, 1, [1200]))
        self.assertEqual(health["calls"][("home-steward", "voice")], [1])

    def test_a_missing_db_is_reported_not_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = os.path.join(tmp, "memory.db")
            self.assertEqual(get_stats(db_path=db), (None, None))
            self.assertIsNone(get_voice_stats(db_path=db))
            self.assertIsNone(get_health_stats(db_path=db))
            self.assertIsNone(get_weekly_stats(db_path=db, now=NOW, tz=LA))
            self.assertFalse(os.path.exists(db))

    def test_helpers(self):
        self.assertEqual(_agent_for_table("ctx_day_planner_tool_day_planning", ["day-planner", "main"]), "day-planner")
        self.assertEqual(_percentile([5, 1, 3], 50), 3)
        self.assertIsNone(_percentile([], 90))


class TestTheCommandLine(unittest.TestCase):

    def test_days_looks_back_for_the_voice_report_too(self):
        """`!python compare_token_stats.py --voice --days 1`: the last day's voice turns."""
        with mock.patch("scripts.compare_token_stats.print_voice_stats") as voice:
            self.assertEqual(main(["--voice", "--days", "1"]), 0)
        self.assertAlmostEqual(voice.call_args.kwargs["since_ts"], time.time() - 86400, delta=60)
        self.assertIsNone(voice.call_args.kwargs["until_ts"])

    def test_otherwise_the_voice_report_reads_all_of_it_or_since_until(self):
        """--since wins over --days."""
        with mock.patch("scripts.compare_token_stats.print_voice_stats") as voice:
            main(["--voice"])
            main(["--voice", "--since", "1000", "--until", "2000"])
            main(["--voice", "--since", "1000", "--days", "1"])
        self.assertEqual([c.kwargs for c in voice.call_args_list], [{"since_ts": 0, "until_ts": None},
                                                                    {"since_ts": 1000, "until_ts": 2000},
                                                                    {"since_ts": 1000, "until_ts": None}])

    def test_the_health_report_still_looks_back_a_week(self):
        with mock.patch("scripts.compare_token_stats.print_health_stats") as health:
            self.assertEqual(main(["--health"]), 0)
            main(["--health", "--days", "2"])
        week, two_days = (c.kwargs["since_ts"] for c in health.call_args_list)
        self.assertAlmostEqual(week, time.time() - 7 * 86400, delta=60)
        self.assertAlmostEqual(two_days, time.time() - 2 * 86400, delta=60)

    def test_weekly_reads_eight_weeks_unless_told_and_prints_what_it_gets(self):
        """`!python compare_token_stats.py --weekly`, and the schedule's `--weekly 8 --discord`."""
        out = io.StringIO()
        with mock.patch("scripts.compare_token_stats.get_weekly_stats", return_value="stats") as stats, \
                mock.patch("scripts.compare_token_stats.weekly_text", return_value="the trend") as text, \
                redirect_stdout(out):
            self.assertEqual(main(["--weekly"]), 0)
            main(["--weekly", "4", "--discord"])
        self.assertEqual([c.kwargs for c in stats.call_args_list], [{"weeks": 8}, {"weeks": 4}])
        self.assertEqual([c.kwargs for c in text.call_args_list], [{"discord": False}, {"discord": True}])
        self.assertEqual(out.getvalue(), "the trend\nthe trend\n")


class TestWeeks(unittest.TestCase):
    """Weeks run Monday to Monday on your clock, and only whole ones are reported."""

    def test_a_week_starts_on_monday_at_midnight(self):
        monday = (at(11, 23, 0), at(11, 30, 0))
        self.assertEqual(complete_weeks(at(11, 30, 0), 1, LA), [monday], "Monday 00:00 starts the next week")
        self.assertEqual(complete_weeks(at(12, 6, 23, 59), 1, LA), [monday], "Sunday night is still that week")
        self.assertEqual(complete_weeks(at(12, 7, 0), 1, LA), [(at(11, 30, 0), at(12, 7, 0))])

    def test_the_week_now_is_in_is_not_one_of_them(self):
        self.assertEqual(complete_weeks(NOW, 3, LA),
                         [(at(11, 9, 0), at(11, 16, 0)), (at(11, 16, 0), at(11, 23, 0)), (at(11, 23, 0), at(11, 30, 0))])

    def test_the_week_the_clocks_go_back_is_an_hour_longer(self):
        """Sun Nov 1 2026 has 25 hours in Los Angeles."""
        hours = [(end - start) / 3600 for start, end in complete_weeks(NOW, 6, LA)]
        self.assertEqual(hours, [168, 169, 168, 168, 168, 168])


class TestWeeklyTrend(unittest.TestCase):
    """`--weekly`: token use and voice latency, week by week."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = os.path.join(tmp.name, "memory.db")
        self.store = SessionStore(self.db)

    def token(self, ts, session="main:discord:general", tokens_in=1000, tokens_out=100, cached=0.0, seconds=0.0,
              surface="text"):
        with written_at(ts):
            self.store.append_token_usage(session, "m", tokens_in, tokens_out, cached, execution_time=seconds,
                                          surface=surface)

    def said(self, ts, session="main:discord:general"):
        with written_at(ts):
            self.store.append_message(session, "user", "hello")

    def trace(self, ts, ttfa_ms=1000, events=(), **fields):
        with written_at(ts):
            self.store.append_turn_trace("main:discord:general",
                                         {"ttfa_ms": ttfa_ms, "deltas": {}, "events": list(events), **fields})

    def weeks(self, n=2):
        return get_weekly_stats(db_path=self.db, weeks=n, now=NOW, tz=LA)["weeks"]

    def text(self, n=2, discord=False):
        return weekly_text(get_weekly_stats(db_path=self.db, weeks=n, now=NOW, tz=LA), discord=discord)

    # -- which week a row belongs to ---------------------------------------------------

    def test_rows_land_in_the_week_they_were_made(self):
        self.token(at(10, 1))                    # before the first week asked for
        self.token(at(11, 16, 0), tokens_in=10)  # the first moment of its week
        self.token(at(11, 22, 23, 59), tokens_in=20)
        self.token(at(11, 24), tokens_in=300)
        self.token(at(11, 30, 8))                # this week, which hasn't ended

        first, second = self.weeks()

        self.assertEqual((first["start"], first["end"]), (at(11, 16, 0), at(11, 23, 0)))
        self.assertEqual((first["calls"], first["in_tokens"]), (2, 30))
        self.assertEqual((second["calls"], second["in_tokens"]), (1, 300))

    def test_archived_sessions_are_read_in_memory_db_and_in_archive_db(self):
        self.token(at(11, 17), session="day-planner:tool:day-planning", tokens_in=100)
        self.token(at(11, 18), session="home-steward:discord:home-automation", tokens_in=200)
        with written_at(at(11, 19)):
            self.store.archive_session("day-planner:tool:day-planning")
            self.assertEqual(self.store.archive_inactive([]), (1, 1))  # moved to archive.db
            self.store.archive_session("home-steward:discord:home-automation")  # still in memory.db

        first, _ = self.weeks()

        self.assertEqual((first["calls"], first["in_tokens"]), (2, 300))
        self.assertEqual(dict(first["agents"]), {"day-planner": [1, 100], "home-steward": [1, 200]})

    def test_a_table_archived_before_the_first_week_is_not_opened(self):
        """Its name says when it was archived, and nothing in it can be newer than that."""
        self.token(at(11, 17), session="day-planner:tool:day-planning")
        with written_at(at(10, 1)):
            self.store.archive_session("day-planner:tool:day-planning")
        self.token(at(11, 17), tokens_in=5)

        first, _ = self.weeks()

        self.assertEqual((first["calls"], first["in_tokens"]), (1, 5))

    # -- tokens ------------------------------------------------------------------------

    def test_a_week_holds_its_calls_tokens_cache_and_seconds(self):
        session = "day-planner:tool:day-planning"
        self.token(at(11, 17), session, tokens_in=1000, tokens_out=50, cached=50.0, seconds=2.0, surface="voice")
        self.token(at(11, 17), session, tokens_in=3000, tokens_out=150, cached=0.0, seconds=0.0, surface="voice")
        self.token(at(11, 18), tokens_in=500, tokens_out=10, cached=100.0, seconds=4.0)

        week = self.weeks()[0]

        self.assertEqual((week["calls"], week["in_tokens"], week["out_tokens"]), (3, 4500, 210))
        self.assertEqual(week["cached_weighted"], 1000.0, "half of 1,000 and all of 500")
        self.assertEqual(week["seconds"], [2.0, 4.0], "a call that wasn't timed isn't a zero")
        self.assertEqual({name: list(row) for name, row in week["surfaces"].items()},
                         {"voice": [2, 4000, 500.0], "text": [1, 500, 500.0]})
        self.assertEqual(dict(week["agents"]), {"day-planner": [2, 4000], "main": [1, 500]})

    def test_a_turn_is_a_user_message_and_the_calls_up_to_the_next(self):
        self.said(at(11, 17, 9))
        for _ in range(3):
            self.token(at(11, 17, 9, 1))
        self.said(at(11, 17, 10))
        self.token(at(11, 17, 10, 1))
        self.said(at(11, 17, 11))  # never answered: no call, so no turn
        self.said(at(11, 22, 23, 59))
        self.token(at(11, 23, 0, 1))  # a turn across midnight belongs to the week its message is in

        first, second = self.weeks()

        self.assertEqual(first["turn_calls"], [3, 1, 1])
        self.assertEqual((second["turn_calls"], second["calls"]), ([], 1))

    def test_a_table_from_before_surface_and_timing_were_recorded_is_still_counted(self):
        """Live tables differ: 19 of 88 on the host had no prompt_version column."""
        self.token(at(11, 17), tokens_in=7)
        with sqlite3.connect(self.db) as conn:
            conn.execute('CREATE TABLE "ctx_main_discord_old" (id INTEGER PRIMARY KEY AUTOINCREMENT, '
                         "entry_type TEXT NOT NULL, from_role TEXT, message TEXT, model TEXT, input_tokens INTEGER, "
                         "output_tokens INTEGER, cached_tokens REAL, created_at REAL NOT NULL)")
            conn.execute('INSERT INTO "ctx_main_discord_old" (entry_type, input_tokens, output_tokens, cached_tokens, '
                         "created_at) VALUES ('token', 900, 30, 0.0, ?)", (at(11, 17),))
            conn.execute('CREATE TABLE "ctx_someone_elses" (id INTEGER, created_at REAL)')  # not a session table
        conn.close()

        week = self.weeks()[0]

        self.assertEqual((week["calls"], week["in_tokens"]), (2, 907))
        self.assertEqual(list(week["surfaces"][NO_SURFACE]), [1, 900, 0.0])

    # -- voice -------------------------------------------------------------------------

    LIGHT = {"kind": "model_call", "model": FLASH_LITE, "light": True}

    def test_voice_latency_is_split_by_the_tier_that_answered(self):
        """A week's one figure mostly says which agents you talked to: PRO is several times slower."""
        day = at(11, 17)
        self.trace(day, 9000, [{"kind": "model_call", "model": PRO}], deltas={"first_token": 8000})
        self.trace(day, 2000, [{"kind": "model_call", "model": f"models/{FLASH}"}, {"kind": "model_call", "model": PRO}])
        self.trace(day, 500)                                               # a voice hook answered
        self.trace(day, 4000, [{"kind": "model_call", "model": "gemini-2.5-pro"}])  # what PRO was, once

        week = self.weeks()[0]

        self.assertEqual(week["ttfa"], [9000, 2000, 500, 4000])
        self.assertEqual(dict(week["ttfa_by_tier"]),
                         {"PRO": [9000], "FLASH": [2000], NO_MODEL: [500], "gemini-2.5-pro": [4000]})
        self.assertEqual(week["first_token"], [8000])

    def test_the_light_first_call_is_not_the_model_that_answered(self):
        """It only says the opening line; the agent's own model answers (graphs/voice)."""
        day = at(11, 17)
        self.trace(day, 3000, [self.LIGHT, {"kind": "handover"}, {"kind": "model_call", "model": PRO}])
        self.trace(day, 2500, [self.LIGHT, {"kind": "light_fallback", "reason": "deadline"},
                               {"kind": "model_call", "model": FLASH}])
        self.trace(day, 1500, [{"kind": "model_call", "model": FLASH}])

        week = self.weeks()[0]

        self.assertEqual(dict(week["ttfa_by_tier"]), {"PRO": [3000], "FLASH": [2500, 1500]})
        self.assertEqual((week["light_turns"], week["fallbacks"]), (2, 1))

    def test_turns_with_no_audio_are_counted_since_the_percentile_leaves_them_out(self):
        day = at(11, 17)
        self.trace(day, 1000, [{"kind": "model_call", "model": PRO}])
        self.trace(day, None, [{"kind": "model_call", "model": PRO}], outcome="cancelled")
        self.trace(day, None, outcome="cancelled")

        week = self.weeks()[0]

        self.assertEqual((week["voice_turns"], week["no_audio"], week["ttfa"]), (3, 2, [1000]))
        self.assertRegex(self.text(), r"\| +2 \(67%\) \|")

    # -- the text ----------------------------------------------------------------------

    def test_the_tables_oldest_week_first(self):
        self.said(at(11, 17, 9))
        self.token(at(11, 17, 9, 1), tokens_in=16000, tokens_out=700, cached=50.0, seconds=5.0, surface="voice")
        self.said(at(11, 24, 9))
        self.token(at(11, 24, 9, 1), tokens_in=20000, tokens_out=800)
        for _ in range(MIN_SAMPLES):
            self.trace(at(11, 17), 3000, [{"kind": "model_call", "model": PRO}], deltas={"first_token": 2000})

        text = self.text()

        self.assertTrue(text.splitlines()[1].startswith("WEEKLY TREND Nov 16 – Nov 29 · weeks start Monday (America/"))
        self.assertLess(text.index("Nov 16  |"), text.index("Nov 23  |"))
        self.assertRegex(text, r"Nov 16  \| +1 \| +1 \| +~1, 1 \| +16\.0k \| +700 \| 50\.0% \| +~5\.0, 5\.0\n")
        self.assertRegex(text, r"Nov 23  \| +1 \| +1 \| +~1, 1 \| +20\.0k \| +800 \| +0\.0% \| +-\n", "its call wasn't timed")
        self.assertRegex(text, r"Week of \| +voice \| +text\n")
        self.assertRegex(text, r"Nov 16  \| 1 · 16\.0k · 50% \| +-\n")
        self.assertRegex(text, r"Nov 16  \| +20 \| +0 \(0%\) \| +3\.0s, 3\.0s \| +2\.0s \| +0\n")
        self.assertRegex(text, r"Week of \| +PRO\n")
        self.assertRegex(text, r"Nov 16  \| 3\.0s \(20\)\n")
        self.assertRegex(text, r"Nov 23  \| +-\n", "no voice turns that week")

    def test_a_figure_from_few_samples_is_marked(self):
        for _ in range(MIN_SAMPLES - 1):
            self.trace(at(11, 17), 3000, [{"kind": "model_call", "model": PRO}])
        self.assertIn(f"~3.0s ({MIN_SAMPLES - 1})", self.text())
        self.assertIn("~3.0s, 3.0s", self.text())

        self.trace(at(11, 17), 3000, [{"kind": "model_call", "model": PRO}])
        self.assertIn(f" 3.0s ({MIN_SAMPLES})", self.text())
        self.assertNotIn("~3.0s", self.text())

    def test_weeks_before_the_first_with_anything_are_left_out_and_a_gap_is_dashes(self):
        self.token(at(11, 10))
        self.token(at(11, 24))

        text = self.text(n=6)

        self.assertNotIn("Nov 02", text)
        self.assertIn("WEEKLY TREND Nov 09 – Nov 29", text)
        self.assertRegex(text, r"Nov 16  \| +- \| +- \| +- \| +- \| +- \| +- \| +-\n")

    def test_the_newest_week_against_the_one_before(self):
        for _ in range(10):
            self.token(at(11, 17), "day-planner:tool:day-planning", tokens_in=1000, tokens_out=100, cached=50.0,
                       seconds=2.0)
            self.token(at(11, 24), "day-planner:tool:day-planning", tokens_in=2000, tokens_out=50, cached=75.0,
                       seconds=3.0)
        self.token(at(11, 17), tokens_in=1000, tokens_out=100, cached=50.0)   # main: too few calls to name
        self.token(at(11, 24), tokens_in=2000, tokens_out=50, cached=75.0)
        for day, ms in ((at(11, 17), 4000), (at(11, 24), 6000)):
            for _ in range(MIN_SAMPLES):
                self.trace(day, ms, [{"kind": "model_call", "model": PRO}])
            self.trace(day, 1000, [{"kind": "model_call", "model": FLASH}])   # too few to compare
        self.trace(at(11, 24), None, outcome="cancelled")

        text = self.text()

        self.assertIn("Nov 23 against Nov 16: input/call +100.0% · output/call -50.0% · cache +25.0 pts · "
                      "s/call p50 2.0 → 3.0\n", text)
        self.assertIn("Voice: no audio 0% → 5% · PRO first audio 4.0s → 6.0s\n", text)
        self.assertIn("Input per call moved most: day-planner 1.0k → 2.0k (+100.0%)\n", text)

    def test_for_discord_the_tables_are_code_blocks_that_survive_the_split_into_messages(self):
        for week in (at(10, 6), at(10, 13), at(10, 20), at(10, 27), at(11, 3), at(11, 10), at(11, 17), at(11, 24)):
            self.said(week)
            for surface in ("voice", "text", "scheduled", "tool"):
                self.token(week, tokens_in=16000, tokens_out=700, cached=50.0, seconds=5.0, surface=surface)
            self.trace(week, 3000, [{"kind": "model_call", "model": PRO}])
            self.trace(week, 2000, [{"kind": "model_call", "model": FLASH}])

        text = self.text(n=8, discord=True)

        self.assertTrue(text.startswith("📈 **Weekly usage trend** · Oct 05 – Nov 29 · weeks start Monday"))
        self.assertEqual(text.count("```"), 8, "four tables, each opened and closed")
        messages = safe_chunks(text)
        self.assertTrue(all(len(message) <= 2000 for message in messages))
        self.assertTrue(all(message.count("```") % 2 == 0 for message in messages), "no table left open")

    def test_nothing_in_any_week_is_no_text_at_all(self):
        """Empty output posts nothing (ScheduleRunner._run_script)."""
        self.token(at(10, 1))  # a database, but nothing in the weeks asked for
        self.assertEqual(self.text(), "")
        self.assertEqual(self.text(discord=True), "")
        self.assertEqual(weekly_text(None), "")


class TestTheMondaySchedule(unittest.TestCase):
    """script-executor runs `compare_token_stats.py --weekly 8 --discord` (agents/script-executor/agent.json)."""

    def test_it_has_work_once_there_is_a_database(self):
        self.assertEqual(has_work(None), (False, "no memory.db yet"))
        SessionStore().append_token_usage("main:discord:general", "m", 100, 10, 0.0)
        self.assertEqual(has_work(None), (True, "the weekly usage trend"))

    def test_a_database_with_nothing_recent_prints_nothing(self):
        with written_at(at(1, 5)):
            SessionStore().append_token_usage("main:discord:general", "m", 100, 10, 0.0)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(main(["--weekly", "8", "--discord"]), 0)
        self.assertEqual(out.getvalue(), "")

    def test_the_script_can_be_scheduled_and_run_without_a_confirmation(self):
        self.assertEqual(check_script("compare_token_stats.py"), [])
        path = resolve_script_path("compare_token_stats.py")
        self.assertEqual(write_reason(path, ["--weekly", "8", "--discord"]), "")
        self.assertEqual(write_reason(path, ["--archive-all"]), "--archive-all makes it write")


if __name__ == "__main__":
    unittest.main()
