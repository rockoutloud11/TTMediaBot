from types import SimpleNamespace
from unittest import TestCase

from bot import errors
from bot.commands.user_commands import ModeCommand
from bot.player import Player
from bot.player.enums import RANDOM_MODES, Mode


def make_player(mode, size=4, is_playlist=True):
    player = object.__new__(Player)
    player.mode = mode
    player.track_list = [SimpleNamespace(name=f"t{i}", _is_fetched=True) for i in range(size)]
    player.track_index = 0
    player.track = player.track_list[0]
    player.is_playlist = is_playlist
    player.queue = SimpleNamespace(is_empty=True, size=0)
    player.played = []

    def play_by_index(index):
        player.track_index = index
        player.track = player.track_list[index]
        player.played.append(index)

    player.play_by_index = play_by_index
    player._set_next_playback_context = lambda started_at: None
    player._log_next_track_completed = lambda started_at, source: None
    return player


class RandomRepeatTest(TestCase):
    def test_new_mode_counts_as_random(self):
        self.assertIn(Mode.RandomRepeat, RANDOM_MODES)
        self.assertEqual(Mode.RandomRepeat.value, "rrnd")

    def test_random_in_a_playlist_still_stops_after_one_pass(self):
        player = make_player(Mode.Random)
        player.shuffle(True, preserve_current=True)
        for _ in range(3):
            player._next_locked()
        with self.assertRaises(errors.NoNextTrackError):
            player._next_locked()

    def test_random_repeat_keeps_going_and_covers_every_song_each_pass(self):
        player = make_player(Mode.RandomRepeat)
        player.shuffle(True, preserve_current=True)
        for _ in range(3 * 4 - 1):
            player._next_locked()
        order = [0] + player.played
        for start in (0, 4, 8):
            self.assertEqual(sorted(order[start:start + 4]), [0, 1, 2, 3])

    def test_never_plays_the_same_song_twice_in_a_row_across_passes(self):
        for _ in range(60):
            player = make_player(Mode.RandomRepeat, size=3)
            player.shuffle(True, preserve_current=True)
            for _ in range(12):
                before = player.track_index
                player._next_locked()
                self.assertNotEqual(before, player.track_index)

    def test_single_song_repeats(self):
        player = make_player(Mode.RandomRepeat, size=1)
        player.shuffle(True)
        player._next_locked()
        player._next_locked()
        self.assertEqual(player.played, [0, 0])


class FakeModePlayer:
    def __init__(self, mode=Mode.TrackList):
        self.mode = mode
        self.calls = []

    def shuffle(self, enable, preserve_current=False):
        self.calls.append((enable, preserve_current))


def run_mode(player, arg):
    command = ModeCommand.__new__(ModeCommand)
    command.player = player
    command.translator = SimpleNamespace(translate=lambda text: text)
    return command(arg, None)


class ModeCommandTest(TestCase):
    def test_names_and_codes_are_both_accepted(self):
        cases = {
            "rnd": Mode.Random, "random": Mode.Random, "Random": Mode.Random,
            "rrnd": Mode.RandomRepeat, "repeat random": Mode.RandomRepeat,
            "random repeat": Mode.RandomRepeat, "shuffle": Mode.Random,
            "repeat shuffle": Mode.RandomRepeat,
            "tl": Mode.TrackList, "track list": Mode.TrackList,
            "rtl": Mode.RepeatTrackList, "repeat track list": Mode.RepeatTrackList,
            "st": Mode.SingleTrack, "rt": Mode.RepeatTrack,
        }
        for text, expected in cases.items():
            player = FakeModePlayer()
            run_mode(player, text)
            self.assertEqual(player.mode, expected, text)

    def test_switching_into_random_shuffles_and_out_unshuffles(self):
        player = FakeModePlayer()
        run_mode(player, "rrnd")
        self.assertEqual(player.calls, [(True, True)])
        run_mode(player, "rnd")  # random -> random repeat family: keep the order
        self.assertEqual(player.calls, [(True, True)])
        run_mode(player, "tl")
        self.assertEqual(player.calls, [(True, True), (False, False)])

    def test_wrong_name_lists_the_modes(self):
        reply = run_mode(FakeModePlayer(), "banana")
        self.assertIn("Incorrect mode", reply)
        self.assertIn("rrnd", reply)
        self.assertIn("Random, repeat all", reply)
