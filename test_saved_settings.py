import json
import os
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from bot import errors
from bot.config.models import PlayerModel, ServicesModel
from bot.player import Player
from bot.saved_settings import FILE_NAME, SavedSettings


class SavedSettingsFileTest(TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.store = SavedSettings(self.directory)

    def test_nothing_saved_yet(self):
        self.assertEqual(self.store.load(), {})
        self.assertIsNone(self.store.saved_volume(100))
        self.assertIsNone(self.store.saved_service())

    def test_values_are_kept_and_merged(self):
        self.store.update(volume=30)
        self.store.update(service="ytm")
        self.assertEqual(SavedSettings(self.directory).load(), {"volume": 30, "service": "ytm"})
        self.assertFalse(os.path.exists(self.store.path + ".tmp"))

    def test_damaged_file_is_ignored(self):
        with open(os.path.join(self.directory, FILE_NAME), "w") as f:
            f.write("{not json")
        self.assertEqual(self.store.load(), {})
        self.store.update(volume=20)  # and it heals itself
        self.assertEqual(self.store.saved_volume(100), 20)

    def test_wrong_kinds_of_values_are_ignored(self):
        for bad in ("loud", 3.5, True, None, [1], -5, 101):
            with open(os.path.join(self.directory, FILE_NAME), "w") as f:
                json.dump({"volume": bad, "service": bad}, f)
            self.assertIsNone(self.store.saved_volume(100), bad)
        with open(os.path.join(self.directory, FILE_NAME), "w") as f:
            json.dump(["not", "a", "dict"], f)
        self.assertEqual(self.store.load(), {})

    def test_volume_above_the_limit_is_not_used(self):
        self.store.update(volume=80)
        self.assertEqual(self.store.saved_volume(100), 80)
        self.assertIsNone(self.store.saved_volume(60))

    def test_unwritable_folder_never_raises(self):
        SavedSettings("/nonexistent/folder").update(volume=10)


class FakeMpv:
    volume = 50


def make_player(store=None, **overrides):
    player = object.__new__(Player)
    player.config = PlayerModel(**{"volume_fading": False, **overrides})
    player.bot = SimpleNamespace(saved_settings=store) if store else SimpleNamespace()
    player._player = FakeMpv()
    player.volume = player.config.default_volume
    return player


class VolumeIsRememberedTest(TestCase):
    def test_set_volume_is_saved_and_updates_the_config(self):
        store = SavedSettings(tempfile.mkdtemp())
        player = make_player(store)
        player.set_volume(35)
        self.assertEqual(store.saved_volume(100), 35)
        self.assertEqual(player.config.default_volume, 35)  # so `sc` saves it too
        self.assertEqual(player._player.volume, 35)

    def test_clamped_to_the_maximum_before_saving(self):
        store = SavedSettings(tempfile.mkdtemp())
        player = make_player(store, max_volume=60)
        player.set_volume(90)
        self.assertEqual(store.saved_volume(60), 60)

    def test_a_failing_save_does_not_break_the_volume_command(self):
        class Broken:
            def update(self, **values):
                raise OSError("disk full")

        player = make_player(Broken())
        player.set_volume(40)
        self.assertEqual(player.volume, 40)

    def test_works_without_any_store(self):
        player = make_player()
        player.set_volume(25)
        self.assertEqual(player.volume, 25)


class FakeService:
    def __init__(self, name, enabled=True, hidden=False, fails=False):
        self.name, self.is_enabled, self.hidden = name, enabled, hidden
        self.fails, self.error_message = fails, ""

    def initialize(self):
        if self.fails:
            raise errors.ServiceError("no network")


def build_manager(store, saved=None, default="yt", **flags):
    from bot import services

    if saved:
        store.update(service=saved)
    services_made = {
        "yt": FakeService("yt", **flags.get("yt", {})),
        "ytm": FakeService("ytm", **flags.get("ytm", {})),
    }
    bot = SimpleNamespace(
        config=SimpleNamespace(services=ServicesModel(default_service=default)),
        saved_settings=store,
    )
    with patch.object(services, "YtService", lambda b, c: services_made["yt"]), patch.object(
        services, "YtmService", lambda b, c: services_made["ytm"]
    ):
        return services.ServiceManager(bot), bot


class ServiceIsRememberedTest(TestCase):
    def setUp(self):
        self.store = SavedSettings(tempfile.mkdtemp())

    def test_starts_with_the_config_service_when_nothing_is_saved(self):
        manager, _ = build_manager(self.store, default="ytm")
        self.assertEqual(manager.service.name, "ytm")

    def test_saved_service_wins_over_the_config(self):
        manager, _ = build_manager(self.store, saved="ytm", default="yt")
        self.assertEqual(manager.service.name, "ytm")

    def test_choosing_a_service_saves_it_and_updates_the_config(self):
        manager, bot = build_manager(self.store)
        manager.service = manager.services["ytm"]
        self.assertEqual(self.store.saved_service(), "ytm")
        self.assertEqual(bot.config.services.default_service, "ytm")
        again, _ = build_manager(self.store)
        self.assertEqual(again.service.name, "ytm")

    def test_unknown_disabled_or_hidden_saved_service_is_ignored(self):
        manager, _ = build_manager(self.store, saved="spotify")
        self.assertEqual(manager.service.name, "yt")
        manager, _ = build_manager(self.store, saved="ytm", ytm={"enabled": False})
        self.assertEqual(manager.service.name, "yt")
        manager, _ = build_manager(self.store, saved="ytm", ytm={"hidden": True})
        self.assertEqual(manager.service.name, "yt")

    def test_failed_start_falls_back_but_keeps_the_saved_choice(self):
        manager, _ = build_manager(self.store, saved="ytm", ytm={"fails": True})
        self.assertEqual(manager.service.name, "ytm")
        manager.initialize()
        self.assertEqual(manager.service.name, "yt")  # works for now
        self.assertEqual(self.store.saved_service(), "ytm")  # and is tried again next start
