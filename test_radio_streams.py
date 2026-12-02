from types import SimpleNamespace
from unittest import TestCase

import requests

from bot import errors
from bot.modules.stream_resolvers import RadioBrowserResolver, StreamResolverRegistry
from bot.modules.streamer import Streamer
from bot.player import Player, clean_stream_title
from bot.player.enums import TrackType

UUID = "b45ad1f2-31a1-4ee9-aa58-6bca89c9c33a"
PAGE = f"https://www.radio-browser.info/history/{UUID}"


class FakeResponse:
    def __init__(self, data, status_code=200):
        self._data = data
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        if isinstance(self._data, Exception):
            raise self._data
        return self._data


class FakeSession:
    """Answers by the end of the requested address; an exception is raised."""

    def __init__(self, routes):
        self.routes = routes
        self.urls = []

    def get(self, url, **kwargs):
        self.urls.append(url)
        for ending, response in self.routes.items():
            if url.endswith(ending):
                if isinstance(response, Exception):
                    raise response
                return response
        raise requests.ConnectionError("no route")


class RadioBrowserSupportTest(TestCase):
    def test_station_pages(self):
        resolver = RadioBrowserResolver(FakeSession({}))
        for url in (PAGE, f"https://radio-browser.info/station/{UUID}", PAGE.upper().replace("HTTPS", "https")):
            self.assertTrue(resolver.supports(url), url)

    def test_other_pages_are_ignored(self):
        resolver = RadioBrowserResolver(FakeSession({}))
        for url in (
            "https://www.radio-browser.info/search?name=kiss",
            "https://www.radio-browser.info/",
            f"https://example.com/history/{UUID}",
            f"https://www.radio-browser.info.evil.test/history/{UUID}",
        ):
            self.assertFalse(resolver.supports(url), url)


class RadioBrowserResolveTest(TestCase):
    def test_uses_the_url_call(self):
        session = FakeSession({
            f"/json/url/{UUID}": FakeResponse({"ok": True, "name": "WKSB", "url": "http://stream.revma.ihrhls.com/zc2045"}),
        })
        result = RadioBrowserResolver(session).resolve(PAGE)
        self.assertEqual(result.url, "http://stream.revma.ihrhls.com/zc2045")
        self.assertEqual(result.name, "WKSB")
        self.assertTrue(session.urls[0].endswith(f"/json/url/{UUID}"))

    def test_falls_back_to_the_station_record(self):
        session = FakeSession({
            f"/json/url/{UUID}": FakeResponse({"ok": False}),
            f"/json/stations/byuuid/{UUID}": FakeResponse([{"name": "WKSB", "url": "http://a.test/x", "url_resolved": "http://b.test/y"}]),
        })
        result = RadioBrowserResolver(session).resolve(PAGE)
        self.assertEqual(result.url, "http://b.test/y")
        self.assertEqual(result.name, "WKSB")

    def test_tries_another_server(self):
        calls = {"n": 0}

        class Flaky(FakeSession):
            def get(self, url, **kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise requests.ConnectionError("down")
                return FakeResponse({"ok": True, "name": "X", "url": "https://s.test/live"})

        result = RadioBrowserResolver(Flaky({})).resolve(PAGE)
        self.assertEqual(result.url, "https://s.test/live")

    def test_problems_are_service_errors(self):
        for routes in (
            {},
            {f"/json/url/{UUID}": FakeResponse({"ok": False}), f"/json/stations/byuuid/{UUID}": FakeResponse([])},
            {f"/json/url/{UUID}": FakeResponse({"ok": True, "url": "ftp://x"}), f"/json/stations/byuuid/{UUID}": FakeResponse([{"url": ""}])},
            {f"/json/url/{UUID}": FakeResponse(ValueError("bad json"))},
        ):
            with self.assertRaises(errors.ServiceError):
                RadioBrowserResolver(FakeSession(routes)).resolve(PAGE)

    def test_streamer_and_default_registry(self):
        streamer = Streamer.__new__(Streamer)
        streamer.allowed_schemes = ["http", "https"]
        streamer.service_manager = SimpleNamespace(services={})
        streamer.stream_resolvers = StreamResolverRegistry([RadioBrowserResolver(FakeSession({
            f"/json/url/{UUID}": FakeResponse({"ok": True, "name": "WKSB", "url": "http://stream.revma.ihrhls.com/zc2045"}),
        }))])
        tracks = streamer.get(PAGE, False)
        self.assertEqual(tracks[0].url, "http://stream.revma.ihrhls.com/zc2045")
        self.assertEqual(tracks[0].type, TrackType.Direct)
        self.assertTrue(any(isinstance(r, RadioBrowserResolver) for r in StreamResolverRegistry()._resolvers))


IHEART_SPOT = (
    'Central PA\'s 80\'s to Now - text="KISS 102.7" song_spot="T" MediaBaseId="0" '
    'itunesTrackId="0" amgTrackId="0" amgArtistId="0" TAID="0" TPID="0" cartcutId="0" '
    'amgArtworkURL="" length="00:00:00" unsID="0" spotInstanceId="-1"'
)


class StreamTitleTest(TestCase):
    def test_iheart_attribute_string_is_cleaned(self):
        self.assertEqual(clean_stream_title(IHEART_SPOT), "KISS 102.7")

    def test_music_spot_keeps_the_artist_in_front(self):
        text = ('Dean Martin - text="Rudolph The Red-Nosed Reindeer" song_spot="M" MediaBaseId="1191379" '
                'itunesTrackId="0" amgTrackId="-1" amgArtistId="0" TAID="6555" length="00:02:14" unsID="-1"')
        self.assertEqual(clean_stream_title(text), "Dean Martin - Rudolph The Red-Nosed Reindeer")
        self.assertEqual(clean_stream_title('text="Joy To The World" song_spot="M" MediaBaseId="1" TAID="2"'), "Joy To The World")

    def test_spot_block_shows_nothing_during_ads(self):
        text = ' - text="Spot Block" amgTrackId="9876543" length="00:00:00.000" show=""'
        self.assertEqual(clean_stream_title(text), "")

    def test_artist_and_title_attributes(self):
        text = 'title="Dream On" artist="Aerosmith" song_spot="M" MediaBaseId="12"'
        self.assertEqual(clean_stream_title(text), "Aerosmith - Dream On")
        self.assertEqual(
            clean_stream_title('text="Aerosmith - Dream On" song_spot="M" MediaBaseId="12"'),
            "Aerosmith - Dream On",
        )

    def test_normal_titles_are_untouched(self):
        for text in ("Aerosmith - Dream On", 'He said "hi" to "you"', "", 'a="1" b="2"'):
            self.assertEqual(clean_stream_title(text), text)

    def test_codes_without_a_title_show_nothing(self):
        self.assertEqual(clean_stream_title('song_spot="T" MediaBaseId="0" length="00:00:00"'), "")

    def test_ad_break_code_shows_nothing(self):
        text = 'adContext="aHR0cHM6Ly9uMGZhLWUyLnJldm1hLmlocmhscy5jb20vYWQ/dG9rZW49YWJj"'
        self.assertEqual(clean_stream_title(text), "")
        self.assertEqual(clean_stream_title('Central PA\'s 80\'s to Now - ' + text), "Central PA's 80's to Now")

    def test_words_before_codes_are_kept(self):
        self.assertEqual(clean_stream_title('Now on air - song_spot="T" MediaBaseId="0"'), "Now on air")

    def test_status_text_from_metadata(self):
        player = object.__new__(Player)
        metadata = {"icy-name": "Kiss 102.7", "icy-title": IHEART_SPOT, "icy-genre": "Various"}
        self.assertEqual(player._parse_metadata(metadata), "KISS 102.7")
        song = {"icy-name": "Kiss 102.7", "icy-title": "Aerosmith - Dream On"}
        self.assertEqual(player._parse_metadata(song), "Aerosmith - Dream On - Kiss 102.7")
        self.assertEqual(player._parse_metadata({"icy-name": "Kiss 102.7"}), "Kiss 102.7")
        ad = {"icy-name": "Kiss 102.7", "icy-title": 'adContext="aHR0cHM6Ly9uMGZhLWUyLnJldm1h"'}
        self.assertEqual(player._parse_metadata(ad), "Kiss 102.7")
