import itertools
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from bot.TeamTalk.thread import TeamTalkThread


class GaveUp(Exception):
    pass


class FakeClient:
    def __init__(self, results):
        self.results = iter(results)
        self.reconnect_attempt = 0
        self.disconnected = 0
        self.connect_calls = 0

    def disconnect(self):
        self.disconnected += 1

    def connect(self):
        self.connect_calls += 1
        result = next(self.results)
        if isinstance(result, Exception):
            raise result
        return result


def make_thread(results, attempts=-1):
    thread = object.__new__(TeamTalkThread)
    thread._close = False
    thread.config = SimpleNamespace(reconnection_timeout=0, reconnection_attempts=attempts)
    thread.ttclient = FakeClient(results)
    return thread


@patch("bot.TeamTalk.thread.time.sleep", lambda s: None)
class ReconnectTest(TestCase):
    def test_connects_on_the_first_try(self):
        thread = make_thread([True])
        thread._reconnect()
        self.assertEqual(thread.ttclient.connect_calls, 1)
        self.assertEqual(thread.ttclient.reconnect_attempt, 1)

    def test_keeps_trying_when_the_connection_cannot_even_start(self):
        thread = make_thread([False, OSError("dns"), False, True])
        thread._reconnect()
        self.assertEqual(thread.ttclient.connect_calls, 4)

    def test_finite_attempts_run_out_and_give_up(self):
        thread = make_thread(itertools.repeat(False), attempts=3)
        thread._give_up = lambda message: (_ for _ in ()).throw(GaveUp(message))
        with self.assertRaises(GaveUp):
            thread._reconnect()
        self.assertEqual(thread.ttclient.connect_calls, 3)

    def test_stops_when_asked_to_close(self):
        thread = make_thread(itertools.repeat(False))
        thread._close = True
        thread._reconnect()
        self.assertEqual(thread.ttclient.connect_calls, 0)


@patch("bot.TeamTalk.thread.time.sleep", lambda s: None)
class ThreadSurvivesErrorsTest(TestCase):
    def test_an_error_does_not_end_the_thread(self):
        thread = make_thread([])
        thread.config.event_handling = SimpleNamespace(load_event_handlers=False)
        calls = []

        def loop():
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("bad event")
            thread._close = True

        thread._run_loop = loop
        thread.run()
        self.assertEqual(len(calls), 2)
