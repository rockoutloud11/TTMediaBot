from unittest import TestCase

from bot.connection_watchdog import (
    NEW_THREAD, OK, RECONNECT, RESTART, WAIT, ConnectionWatchdog,
)


def watchdog(reachable=True):
    return ConnectionWatchdog(lambda: reachable, grace=90, soft_tries=3)


class WatchdogTest(TestCase):
    def test_connected_is_fine(self):
        dog = watchdog()
        self.assertEqual(dog.check(0, True, True), OK)

    def test_short_outage_is_left_to_the_normal_reconnect(self):
        dog = watchdog()
        self.assertEqual(dog.check(0, False, True), WAIT)
        self.assertEqual(dog.check(60, False, True), WAIT)
        self.assertEqual(dog.check(89, False, True), WAIT)

    def test_reconnecting_in_time_resets_everything(self):
        dog = watchdog()
        dog.check(0, False, True)
        self.assertEqual(dog.check(100, False, True), RECONNECT)
        self.assertEqual(dog.check(110, True, True), OK)
        self.assertEqual(dog.check(120, False, True), WAIT)  # a new outage starts from scratch

    def test_long_outage_escalates_then_restarts_when_the_server_answers(self):
        dog = watchdog(reachable=True)
        dog.check(0, False, True)
        steps = [dog.check(t, False, True) for t in (90, 180, 270, 360)]
        self.assertEqual(steps, [RECONNECT, RECONNECT, RECONNECT, RESTART])

    def test_no_restart_while_the_server_cannot_be_reached(self):
        dog = watchdog(reachable=False)
        dog.check(0, False, True)
        steps = [dog.check(t, False, True) for t in range(90, 90 * 12, 90)]
        self.assertNotIn(RESTART, steps)
        self.assertTrue(all(step in (RECONNECT, WAIT) for step in steps))

    def test_each_step_is_a_full_grace_period_apart(self):
        dog = watchdog()
        dog.check(0, False, True)
        self.assertEqual(dog.check(90, False, True), RECONNECT)
        self.assertEqual(dog.check(150, False, True), WAIT)
        self.assertEqual(dog.check(180, False, True), RECONNECT)

    def test_a_dead_thread_is_replaced_even_if_state_says_connected(self):
        dog = watchdog()
        self.assertEqual(dog.check(0, True, False), WAIT)
        self.assertEqual(dog.check(95, True, False), NEW_THREAD)


class BotWiringTest(TestCase):
    """Bot._watch_teamtalk_connection does what the watchdog says."""

    def make_bot(self, connected, alive, reachable=True):
        from types import SimpleNamespace
        from bot import TeamTalk

        calls = []
        ttclient = SimpleNamespace(
            state=TeamTalk.State.CONNECTED if connected else TeamTalk.State.CONNECTING,
            thread=SimpleNamespace(is_alive=lambda: alive),
            disconnect=lambda: calls.append("disconnect"),
            connect=lambda: calls.append("connect"),
            restart_thread=lambda: calls.append("restart_thread"),
        )
        bot = SimpleNamespace(
            ttclient=ttclient,
            connection_watchdog=ConnectionWatchdog(lambda: reachable, grace=0.0, soft_tries=1),
            _connection_checked_at=0.0,
        )
        return bot, calls

    def run_check(self, bot, times=1):
        import time
        from unittest.mock import patch
        from bot import Bot

        for _ in range(times):
            bot._connection_checked_at = 0.0
            with patch("bot.os._exit") as exit_mock, patch("bot.logging.shutdown"):
                Bot._watch_teamtalk_connection(bot)
        return exit_mock

    def test_connected_does_nothing(self):
        bot, calls = self.make_bot(True, True)
        self.run_check(bot, 3)
        self.assertEqual(calls, [])

    def test_offline_long_enough_reconnects_then_restarts(self):
        bot, calls = self.make_bot(False, True)
        self.run_check(bot)            # starts the clock
        self.run_check(bot)            # grace is 0: reconnect
        self.assertEqual(calls, ["disconnect", "connect"])
        exit_mock = self.run_check(bot)  # one soft try used: now restart
        exit_mock.assert_called_once_with(1)

    def test_dead_thread_gets_a_new_one(self):
        bot, calls = self.make_bot(True, False)
        self.run_check(bot)
        self.run_check(bot)
        self.assertEqual(calls, ["restart_thread"])

    def test_a_failure_inside_the_check_is_contained(self):
        bot, _ = self.make_bot(False, True)
        bot.ttclient.thread = None  # makes the check itself fail
        self.run_check(bot)  # must not raise
