"""Whether this host ticks, and the switches that stop it.

Only one host may tick at a time, or two hosts each take their own coding.db's
lock and act on the same PRs. These tests pin the pieces that make that safe: a
host name for the lock's owner, a pause that is local to one host, and an
environment switch that overrides everything.
"""
import os
import tempfile
import unittest
from unittest.mock import patch

from graphs.coding.utils import host


class HostTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.pause_file = os.path.join(self.tmp.name, "sessions", "coding_tick.paused")
        env = patch.dict(os.environ, {
            host.PAUSE_FILE_ENV: self.pause_file,
            host.HOST_NAME_ENV: "nas",
            host.TICK_ENABLED_ENV: "1",
        })
        env.start()
        self.addCleanup(env.stop)


class TestHostName(HostTestCase):
    def test_the_configured_name_wins(self):
        self.assertEqual(host.host_name(), "nas")

    def test_the_hostname_is_used_when_no_name_is_configured(self):
        with patch.dict(os.environ, {host.HOST_NAME_ENV: ""}), \
             patch("graphs.coding.utils.host.socket.gethostname", return_value="devbox.local"):
            self.assertEqual(host.host_name(), "devbox")

    def test_a_colon_in_the_name_cannot_break_the_owner_format(self):
        with patch.dict(os.environ, {host.HOST_NAME_ENV: "a:b"}):
            self.assertEqual(host.host_name(), "a_b")


class TestTickSwitch(HostTestCase):
    def test_ticking_is_on_by_default(self):
        self.assertEqual(host.tick_enabled(), (True, ""))

    def test_pausing_stops_this_host_and_says_why(self):
        host.pause("handed off")

        enabled, reason = host.tick_enabled()

        self.assertFalse(enabled)
        self.assertIn("handed off", reason)
        self.assertIn("nas", reason)

    def test_unpausing_restores_it(self):
        host.pause("handed off")

        self.assertTrue(host.unpause())
        self.assertTrue(host.tick_enabled()[0])
        self.assertFalse(host.unpause(), "a second unpause has nothing to undo")

    def test_the_environment_switch_overrides_everything(self):
        for value in ("0", "false", "OFF", "no"):
            with self.subTest(value=value), patch.dict(os.environ, {host.TICK_ENABLED_ENV: value}):
                enabled, reason = host.tick_enabled()
                self.assertFalse(enabled)
                self.assertIn(host.TICK_ENABLED_ENV, reason)

    def test_the_default_pause_file_is_under_the_gitignored_sessions_dir(self):
        """Inside pkm or a tracked path, pausing one host would pause both."""
        with patch.dict(os.environ, {host.PAUSE_FILE_ENV: ""}):
            path = host.pause_file_path()
        self.assertEqual(os.path.basename(os.path.dirname(path)), "sessions")


if __name__ == "__main__":
    unittest.main()
