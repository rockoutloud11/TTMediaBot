from types import SimpleNamespace
from unittest import TestCase

import requests

from bot import errors
from bot.modules import stream_resolvers
from bot.modules.stream_resolvers import GenericPageResolver, StreamResolverRegistry
from bot.modules.streamer import Streamer
from bot.player.enums import TrackType


class Reply:
    def __init__(self, url, body="", content_type="text/html; charset=utf-8", status=200, headers=None):
        self.url = url
        self.status_code = status
        self.encoding = "utf-8"
        self.headers = {"Content-Type": content_type, **(headers or {})}
        self._body = body.encode("utf-8")
        self.closed = False

    def iter_content(self, chunk_size=65536):
        yield self._body

    def close(self):
        self.closed = True


class Site:
    """A tiny pretend web: {url: Reply or Exception}."""

    def __init__(self, pages):
        self.pages = pages
        self.asked = []

    def get(self, url, **kwargs):
        self.asked.append(url)
        page = self.pages.get(url)
        if page is None:
            return Reply(url, "not found", status=404)
        if isinstance(page, Exception):
            raise page
        return page


PAGE = "https://radio.example/live"


def resolver_for(pages):
    resolver = GenericPageResolver(Site(pages))
    resolver._ask_ytdlp = staticmethod(lambda url: None)
    return resolver


class FindingAudioTest(TestCase):
    def test_audio_tag_and_page_title(self):
        site = {
            PAGE: Reply(PAGE, '<title>Radio Example</title><audio src="/s/live.mp3"></audio>'),
            "https://radio.example/s/live.mp3": Reply("https://radio.example/s/live.mp3", "", "audio/mpeg"),
        }
        result = resolver_for(site).resolve(PAGE)
        self.assertEqual(result.url, "https://radio.example/s/live.mp3")
        self.assertEqual(result.name, "Radio Example")
        self.assertEqual(result.http_headers["Referer"], PAGE)

    def test_social_sharing_tag(self):
        site = {
            PAGE: Reply(PAGE, '<meta property="og:audio" content="https://cdn.example/a/show.m4a">'),
            "https://cdn.example/a/show.m4a": Reply("x", "", "audio/mp4"),
        }
        self.assertEqual(resolver_for(site).resolve(PAGE).url, "https://cdn.example/a/show.m4a")

    def test_stream_address_without_extension_in_page_data(self):
        script = '<script>window.cfg = {"streamUrl":"https:\\/\\/ice.example:8000\\/live","title":"x"}</script>'
        site = {PAGE: Reply(PAGE, script), "https://ice.example:8000/live": Reply("x", "", "audio/aacp")}
        self.assertEqual(resolver_for(site).resolve(PAGE).url, "https://ice.example:8000/live")

    def test_icy_stream_found_in_page_is_accepted(self):
        script = '<script>var player = {stream: "http://ice.example/live"};</script>'
        site = {
            PAGE: Reply(PAGE, script),
            "http://ice.example/live": Reply("x", "", "text/plain", headers={"icy-name": "Fm"}),
        }
        self.assertEqual(resolver_for(site).resolve(PAGE).url, "http://ice.example/live")

    def test_data_attribute_and_playlist_link(self):
        site = {
            PAGE: Reply(PAGE, '<div data-stream="https://s.example/hi.aac"></div><a href="/listen.pls">Listen</a>'),
            "https://s.example/hi.aac": Reply("x", "", "audio/aac"),
        }
        self.assertEqual(resolver_for(site).resolve(PAGE).url, "https://s.example/hi.aac")
        site = {PAGE: Reply(PAGE, '<a href="/listen.pls">Listen</a>'),
                "https://radio.example/listen.pls": Reply("x", "", "audio/x-scpls")}
        self.assertEqual(resolver_for(site).resolve(PAGE).url, "https://radio.example/listen.pls")

    def test_player_inside_an_iframe(self):
        frame = "https://player.example/embed/1"
        site = {
            PAGE: Reply(PAGE, '<iframe src="https://player.example/embed/1"></iframe>'),
            frame: Reply(frame, '<audio><source src="/files/ep1.mp3"></audio>'),
            "https://player.example/files/ep1.mp3": Reply("x", "", "audio/mpeg"),
        }
        self.assertEqual(resolver_for(site).resolve(PAGE).url, "https://player.example/files/ep1.mp3")

    def test_bad_candidates_are_skipped(self):
        site = {
            PAGE: Reply(PAGE, '<audio src="/dead.mp3"></audio><script>var a={"file":"https://ok.example/x.mp3"}</script>'),
            "https://radio.example/dead.mp3": Reply("x", "", "audio/mpeg", status=404),
            "https://ok.example/x.mp3": Reply("x", "", "audio/mpeg"),
        }
        self.assertEqual(resolver_for(site).resolve(PAGE).url, "https://ok.example/x.mp3")

    def test_html_candidate_is_not_taken_for_audio(self):
        site = {
            PAGE: Reply(PAGE, '<script>var s = {stream: "https://radio.example/not-audio"}</script>'),
            "https://radio.example/not-audio": Reply("x", "<html>", "text/html"),
        }
        with self.assertRaises(errors.ServiceError):
            resolver_for(site).resolve(PAGE)

    def test_nothing_found_says_so(self):
        with self.assertRaises(errors.ServiceError):
            resolver_for({PAGE: Reply(PAGE, "<p>Hello</p><img src='a.png'>")}).resolve(PAGE)


class LeavingDirectLinksAloneTest(TestCase):
    def test_direct_audio_link(self):
        url = "https://ice.example/live"
        self.assertIsNone(resolver_for({url: Reply(url, "", "audio/mpeg")}).resolve(url))

    def test_icy_stream(self):
        url = "http://ice.example/live"
        self.assertIsNone(resolver_for({url: Reply(url, "", "text/plain", headers={"icy-name": "x"})}).resolve(url))

    def test_connection_trouble_is_left_to_the_player(self):
        url = "http://ice.example/live"
        self.assertIsNone(resolver_for({url: requests.ConnectionError("ICY 200 OK")}).resolve(url))

    def test_media_file_extension_is_not_even_fetched(self):
        site = Site({})
        self.assertIsNone(GenericPageResolver(site).resolve("https://x.example/a.mp3"))
        self.assertEqual(site.asked, [])

    def test_other_schemes(self):
        self.assertIsNone(resolver_for({}).resolve("rtmp://x.example/live"))


class RegistryAndStreamerTest(TestCase):
    def test_default_registry_has_the_fallback(self):
        self.assertIsNotNone(StreamResolverRegistry()._fallback)
        self.assertIsNone(StreamResolverRegistry([])._fallback)

    def test_specific_resolver_wins(self):
        class Special:
            def supports(self, url): return True
            def resolve(self, url): return "special"
        registry = StreamResolverRegistry([Special()], fallback=resolver_for({}))
        self.assertEqual(registry.resolve("https://a.example/"), "special")

    def test_streamer_plays_what_the_page_holds(self):
        site = {
            PAGE: Reply(PAGE, '<title>Radio Example</title><audio src="/s.mp3"></audio>'),
            "https://radio.example/s.mp3": Reply("x", "", "audio/mpeg"),
        }
        streamer = Streamer.__new__(Streamer)
        streamer.allowed_schemes = ["http", "https"]
        streamer.service_manager = SimpleNamespace(services={})
        streamer.stream_resolvers = StreamResolverRegistry(fallback=None)
        streamer.stream_resolvers._fallback = resolver_for(site)
        streamer.stream_resolvers._resolvers = []
        track = streamer.get(PAGE, False)[0]
        self.assertEqual((track.url, track.name, track.type), ("https://radio.example/s.mp3", "Radio Example", TrackType.Direct))

    def test_streamer_keeps_direct_links_direct(self):
        url = "https://ice.example/live"
        streamer = Streamer.__new__(Streamer)
        streamer.allowed_schemes = ["http", "https"]
        streamer.service_manager = SimpleNamespace(services={})
        streamer.stream_resolvers = StreamResolverRegistry([], fallback=resolver_for({url: Reply(url, "", "audio/mpeg")}))
        track = streamer.get(url, False)[0]
        self.assertEqual((track.url, track.type), (url, TrackType.Direct))
