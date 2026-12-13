from types import SimpleNamespace
from unittest import TestCase

from bot.commands.user_commands import QueueAddCommand, QueueNextCommand
from bot.player.enums import State
from bot.player.queue_manager import QueueManager


def track(name):
    return SimpleNamespace(name=name)


class FakeTasks:
    def __init__(self):
        self.task_queue = self

    def put(self, task):
        task.function(*task.args, **task.kwargs)

    def qsize(self):
        return 0


class FakePlayer:
    def __init__(self, state, existing=0):
        self.state = state
        self.queue = QueueManager()
        for i in range(existing):
            self.queue.add(track(f"old{i}"))
        self.played = []

    def play(self, tracks, timing_context=None):
        self.played.append(list(tracks))


def make(command_class, state=State.Playing, existing=0, results=None, stream=None):
    player = FakePlayer(state, existing)
    sent = []
    service = SimpleNamespace(name="ytm", search=lambda query, limit=None: [track(f"top:{query}")])
    processor = SimpleNamespace(
        bot=None, cache=None, cache_manager=None,
        config=SimpleNamespace(general=SimpleNamespace(send_channel_messages=True)),
        config_manager=None,
        module_manager=SimpleNamespace(
            streamer=SimpleNamespace(get=stream or (lambda url, is_admin: [track(url)]))
        ),
        player=player,
        service_manager=SimpleNamespace(service=service),
        task_processor=FakeTasks(),
        ttclient=SimpleNamespace(send_message=lambda *a, **k: sent.append(a)),
        translator=SimpleNamespace(translate=lambda text: text),
        pending_search_results={7: results} if results is not None else {},
    )
    return command_class(processor), player, SimpleNamespace(id=7, nickname="Brice", is_admin=False), sent


def names(player):
    return [t.name for t in player.queue.list_tracks()]


class QueueManagerTest(TestCase):
    def test_add_next_goes_to_the_front_in_the_order_given(self):
        queue = QueueManager()
        queue.add(track("a"))
        queue.add(track("b"))
        self.assertEqual(queue.add_next([track("x"), track("y")]), 2)
        self.assertEqual([t.name for t in queue.list_tracks()], ["x", "y", "a", "b"])
        self.assertEqual(queue.pop_next().name, "x")

    def test_add_next_on_an_empty_queue_and_with_nothing(self):
        queue = QueueManager()
        self.assertEqual(queue.add_next([]), 0)
        queue.add_next([track("only")])
        self.assertEqual(queue.pop_next().name, "only")


class QueueNextCommandTest(TestCase):
    def test_search_result_plays_before_the_rest_of_the_queue(self):
        command, player, user, sent = make(QueueNextCommand, existing=2)
        self.assertEqual(command("some song", user), "Plays next: top:some song")
        self.assertEqual(names(player), ["top:some song", "old0", "old1"])
        self.assertTrue(any("queued next" in message[0] for message in sent))

    def test_qa_still_adds_at_the_end(self):
        command, player, user, _ = make(QueueAddCommand, existing=2)
        command("some song", user)
        self.assertEqual(names(player), ["old0", "old1", "top:some song"])

    def test_two_in_a_row_the_latest_plays_first(self):
        command, player, user, _ = make(QueueNextCommand, existing=1)
        command("first", user)
        command("second", user)
        self.assertEqual(names(player), ["top:second", "top:first", "old0"])

    def test_playlist_url_keeps_its_order_at_the_front(self):
        playlist = [track("a"), track("b"), track("c")]
        command, player, user, _ = make(QueueNextCommand, existing=2, stream=lambda url, admin: playlist)
        reply = command("https://youtube.com/playlist?list=X", user)
        self.assertEqual(reply, "3 tracks will play next, in this order")
        self.assertEqual(names(player), ["a", "b", "c", "old0", "old1"])

    def test_search_list_number(self):
        results = [track("one"), track("two")]
        command, player, user, _ = make(QueueNextCommand, existing=1, results=results)
        self.assertEqual(command("2", user), "Plays next: two")
        self.assertEqual(names(player), ["two", "old0"])

    def test_nothing_playing_starts_immediately(self):
        command, player, user, _ = make(QueueNextCommand, state=State.Stopped, existing=1)
        reply = command("some song", user)
        self.assertEqual(reply, "Playing top:some song")
        self.assertEqual([t.name for t in player.played[0]], ["top:some song"])
        self.assertEqual(names(player), ["old0"])

    def test_playlist_with_nothing_playing_starts_the_first_and_queues_the_rest_ahead(self):
        playlist = [track("a"), track("b"), track("c")]
        command, player, user, _ = make(QueueNextCommand, state=State.Stopped, existing=1, stream=lambda url, admin: playlist)
        command("https://youtube.com/playlist?list=X", user)
        self.assertEqual([t.name for t in player.played[0]], ["a"])
        self.assertEqual(names(player), ["b", "c", "old0"])

    def test_empty_argument_is_refused(self):
        from bot import errors
        command, _, user, _ = make(QueueNextCommand)
        with self.assertRaises(errors.InvalidArgumentError):
            command("  ", user)

    def test_command_is_registered_and_has_help(self):
        command, *_ = make(QueueNextCommand)
        self.assertIn("next", command.help.lower())
