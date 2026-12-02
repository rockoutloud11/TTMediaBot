from types import SimpleNamespace
from unittest import TestCase

import requests

from bot import errors
from bot.modules.stream_resolvers import IHeartStreamResolver, StreamResolverRegistry
from bot.modules.streamer import Streamer
from bot.player.enums import TrackType

STATION = {
    "hits": [
        {
            "id": 2045,
            "name": "Kiss 102.7",
            "description": "Susquehanna Valley's Christmas Station",
            "streams": {
                "hls_stream": "http://stream.revma.ihrhls.com/zc2045/hls.m3u8",
                "shoutcast_stream": "http://stream.revma.ihrhls.com/zc2045",
                "secure_hls_stream": "https://stream.revma.ihrhls.com/zc2045/hls.m3u8",
                "secure_shoutcast_stream": "https://stream.revma.ihrhls.com/zc2045",
            },
        }
    ]
}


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
    def __init__(self, response):
        self.response = response
        self.urls = []

    def get(self, url, **kwargs):
        self.urls.append(url)
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


class SupportsTest(TestCase):
    def test_live_station_links(self):
        resolver = IHeartStreamResolver(FakeSession(None))
        for url in (
            "https://www.iheart.com/live/2045/",
            "https://www.iheart.com/live/2045",
            "https://iheart.com/live/kiss-1027-2045/",
            "https://www.iheart.com/live/kiss-1027-2045/?autoplay=true",
        ):
            self.assertTrue(resolver.supports(url), url)

    def test_other_links_are_ignored(self):
        resolver = IHeartStreamResolver(FakeSession(None))
        for url in (
            "https://www.iheart.com/podcast/1-the-show-123/",
            "https://www.iheart.com/artist/foo-123/",
            "https://www.iheart.com/live/",
            "https://example.com/live/2045/",
            "https://www.iheart.com.evil.test/live/2045/",
        ):
            self.assertFalse(resolver.supports(url), url)


class ResolveTest(TestCase):
    def test_prefers_the_plain_secure_stream(self):
        session = FakeSession(FakeResponse(STATION))
        result = IHeartStreamResolver(session).resolve("https://www.iheart.com/live/2045/")
        self.assertEqual(result.url, "https://stream.revma.ihrhls.com/zc2045")
        self.assertEqual(result.name, "Kiss 102.7 - Susquehanna Valley's Christmas Station")
        self.assertEqual(result.format, "")
        self.assertEqual(session.urls, ["https://api.iheart.com/api/v2/content/liveStations/2045"])

    def test_falls_back_to_hls(self):
        station = {"hits": [{"name": "X", "streams": {"secure_hls_stream": "https://h.test/a.m3u8", "bad": "ftp://x"}}]}
        result = IHeartStreamResolver(FakeSession(FakeResponse(station))).resolve(
            "https://www.iheart.com/live/kiss-9/"
        )
        self.assertEqual(result.url, "https://h.test/a.m3u8")
        self.assertEqual(result.format, "m3u8")
        self.assertEqual(result.name, "X")

    def test_problems_are_service_errors(self):
        url = "https://www.iheart.com/live/2045/"
        for response in (
            requests.ConnectionError("down"),
            FakeResponse({}, status_code=500),
            FakeResponse(ValueError("not json")),
            FakeResponse({"hits": []}),
            FakeResponse({"hits": [{"name": "X", "streams": {}}]}),
            FakeResponse({"hits": ["junk"]}),
            FakeResponse([1, 2]),
        ):
            with self.assertRaises(errors.ServiceError):
                IHeartStreamResolver(FakeSession(response)).resolve(url)


class StreamerTest(TestCase):
    def test_streamer_plays_the_iheart_link(self):
        streamer = Streamer.__new__(Streamer)
        streamer.allowed_schemes = ["http", "https"]
        streamer.service_manager = SimpleNamespace(services={})
        streamer.stream_resolvers = StreamResolverRegistry(
            [IHeartStreamResolver(FakeSession(FakeResponse(STATION)))]
        )
        tracks = streamer.get("https://www.iheart.com/live/2045/", False)
        self.assertEqual(len(tracks), 1)
        self.assertEqual(tracks[0].url, "https://stream.revma.ihrhls.com/zc2045")
        self.assertEqual(tracks[0].type, TrackType.Direct)
        self.assertEqual(tracks[0].name, "Kiss 102.7 - Susquehanna Valley's Christmas Station")

    def test_default_registry_includes_it(self):
        self.assertTrue(
            any(isinstance(r, IHeartStreamResolver) for r in StreamResolverRegistry()._resolvers)
        )
