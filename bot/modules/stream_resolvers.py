from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
import html
import logging
import os
import re
from typing import Dict, Iterable, List, Optional
from urllib.parse import parse_qs, unquote, urljoin, urlparse

from bs4 import BeautifulSoup
import requests

from bot import errors


DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/111.0.0.0 Safari/537.36"
)
MAX_HTML_BYTES = 512 * 1024
MEDIA_EXTENSIONS = {
    ".aac",
    ".flac",
    ".m3u",
    ".m3u8",
    ".m4a",
    ".mp3",
    ".mp4",
    ".ogg",
    ".opus",
    ".pls",
    ".wav",
    ".webm",
}


@dataclass(frozen=True)
class StreamResolution:
    url: str
    name: str = ""
    format: str = ""
    http_headers: Optional[Dict[str, str]] = None


class StreamResolver(ABC):
    @abstractmethod
    def supports(self, url: str) -> bool:
        ...

    @abstractmethod
    def resolve(self, url: str) -> StreamResolution:
        ...


class HtmlMediaResolver(StreamResolver):
    def __init__(self, session: Optional[requests.Session] = None) -> None:
        self._session = session or requests.Session()

    def resolve(self, url: str) -> StreamResolution:
        response = self._fetch_page(url)
        try:
            media_url = self._resolve_response(response)
            return StreamResolution(
                url=media_url,
                name=self._guess_name(media_url, url),
                format=self._guess_format(media_url),
                http_headers={
                    "User-Agent": DEFAULT_USER_AGENT,
                    "Referer": response.url,
                },
            )
        finally:
            response.close()

    def _resolve_response(self, response: requests.Response) -> str:
        content_type = response.headers.get("Content-Type", "").lower()
        if content_type.startswith(("audio/", "video/")):
            return response.url
        document = self._read_document(response)
        media_url = self._extract_media_url(document, response.url)
        if not media_url:
            raise errors.ServiceError("No playable media URL found in the page")
        return media_url

    def _fetch_page(self, url: str) -> requests.Response:
        try:
            response = self._session.get(
                url,
                headers={"User-Agent": DEFAULT_USER_AGENT},
                timeout=(5, 15),
                allow_redirects=True,
                stream=True,
            )
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            raise errors.ServiceError(f"Failed to load stream page: {exc}") from exc

    @staticmethod
    def _read_document(response: requests.Response) -> str:
        chunks: List[bytes] = []
        total = 0
        for chunk in response.iter_content(chunk_size=64 * 1024):
            if not chunk:
                continue
            remaining = MAX_HTML_BYTES - total
            if remaining <= 0:
                break
            chunks.append(chunk[:remaining])
            total += min(len(chunk), remaining)
            if total >= MAX_HTML_BYTES:
                break
        encoding = response.encoding or "utf-8"
        return b"".join(chunks).decode(encoding, errors="replace")

    @classmethod
    def _extract_media_url(cls, document: str, base_url: str) -> Optional[str]:
        soup = BeautifulSoup(document, "html.parser")
        candidates: List[str] = []

        for selector, attribute in (
            ("audio[src]", "src"),
            ("audio source[src]", "src"),
            ("video[src]", "src"),
            ("video source[src]", "src"),
            ("meta[property='og:audio']", "content"),
            ("meta[property='og:audio:url']", "content"),
            ("meta[name='twitter:player:stream']", "content"),
        ):
            candidates.extend(
                element.get(attribute, "") for element in soup.select(selector)
            )

        candidates.extend(cls._extract_script_candidates(document))
        candidates.extend(
            anchor.get("href", "")
            for anchor in soup.select("a[href]")
            if cls._looks_like_media_url(anchor.get("href", ""))
        )

        for candidate in cls._deduplicate(candidates):
            normalized = cls._normalize_candidate(candidate, base_url)
            if normalized:
                return normalized
        return None

    @staticmethod
    def _extract_script_candidates(document: str) -> List[str]:
        patterns = (
            r"(?:mp3|audio(?:_?url)?|stream(?:_?url)?)\s*[:=]\s*[\"']([^\"']+)[\"']",
            r"(?:src|file)\s*[:=]\s*[\"']([^\"']+\.(?:mp3|m4a|aac|ogg|opus|wav|flac|m3u8?|pls)(?:\?[^\"']*)?)[\"']",
            r"[\"']([^\"']+\.(?:mp3|m4a|aac|ogg|opus|wav|flac|m3u8?|pls)(?:\?[^\"']*)?)[\"']",
        )
        candidates: List[str] = []
        for pattern in patterns:
            candidates.extend(re.findall(pattern, document, flags=re.IGNORECASE))
        return candidates

    @staticmethod
    def _deduplicate(values: Iterable[str]) -> Iterable[str]:
        seen = set()
        for value in values:
            if not value or value in seen:
                continue
            seen.add(value)
            yield value

    @classmethod
    def _normalize_candidate(cls, value: str, base_url: str) -> Optional[str]:
        value = html.unescape(value).replace(r"\/", "/").strip()
        if not value or value.startswith(("blob:", "data:", "javascript:")):
            return None
        resolved = urljoin(base_url, value)
        parsed = urlparse(resolved)
        if parsed.scheme not in ("http", "https"):
            return None
        if resolved == base_url:
            return None
        return resolved

    @staticmethod
    def _looks_like_media_url(value: str) -> bool:
        path = urlparse(value).path.lower()
        return any(path.endswith(extension) for extension in MEDIA_EXTENSIONS)

    @staticmethod
    def _guess_format(url: str) -> str:
        extension = os.path.splitext(urlparse(url).path)[1].lower().lstrip(".")
        return extension if extension else ""

    @staticmethod
    def _guess_name(media_url: str, source_url: str) -> str:
        media_path = unquote(urlparse(media_url).path)
        media_name = os.path.basename(media_path)
        if os.path.splitext(media_path)[1].lower() in MEDIA_EXTENSIONS and media_name:
            return media_name
        query = parse_qs(urlparse(source_url).query)
        source_name = unquote((query.get("file") or [""])[0])
        return source_name or media_name


class GetemStreamResolver(HtmlMediaResolver):
    HOSTNAMES = {"getem.boun.edu.tr", "www.getem.boun.edu.tr"}
    PLAYER_PATH = "/getemPlayerYeni/getemplayer.php"

    def supports(self, url: str) -> bool:
        parsed = urlparse(url)
        hostname = (parsed.hostname or "").lower()
        return (
            hostname in self.HOSTNAMES
            and parsed.path.lower() == self.PLAYER_PATH.lower()
        )


class IHeartStreamResolver(StreamResolver):
    """iHeart live radio pages (https://www.iheart.com/live/<name>-<id>/).

    The page itself is built by JavaScript, so there is nothing to find in it.
    iHeart's public station lookup lists the station's real audio streams.
    """

    HOSTNAMES = {"iheart.com", "www.iheart.com"}
    PATH = re.compile(r"^/live/(?:[^/]*-)?(\d+)/?$")
    API = "https://api.iheart.com/api/v2/content/liveStations/{station_id}"
    # Plain audio streams first; HLS only if there is nothing else.
    STREAM_KEYS = (
        "secure_shoutcast_stream",
        "shoutcast_stream",
        "secure_hls_stream",
        "hls_stream",
    )

    def __init__(self, session: Optional[requests.Session] = None) -> None:
        self._session = session or requests.Session()

    def _station_id(self, url: str) -> Optional[str]:
        parsed = urlparse(url)
        if (parsed.hostname or "").lower() not in self.HOSTNAMES:
            return None
        match = self.PATH.match(parsed.path)
        return match.group(1) if match else None

    def supports(self, url: str) -> bool:
        return self._station_id(url) is not None

    def resolve(self, url: str) -> StreamResolution:
        station_id = self._station_id(url)
        if not station_id:
            raise errors.ServiceError("Not an iHeart live station link")
        try:
            response = self._session.get(
                self.API.format(station_id=station_id),
                headers={"User-Agent": DEFAULT_USER_AGENT},
                timeout=(5, 15),
            )
            response.raise_for_status()
            data = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise errors.ServiceError(f"Failed to look up the iHeart station: {exc}") from exc
        hits = data.get("hits") if isinstance(data, dict) else None
        station = hits[0] if hits and isinstance(hits[0], dict) else None
        streams = (station or {}).get("streams") or {}
        for key in self.STREAM_KEYS:
            stream_url = streams.get(key)
            if isinstance(stream_url, str) and stream_url.startswith(("http://", "https://")):
                name = " - ".join(
                    part
                    for part in (station.get("name"), station.get("description"))
                    if isinstance(part, str) and part.strip()
                )
                return StreamResolution(
                    url=stream_url,
                    name=name or f"iHeart {station_id}",
                    format="m3u8" if "hls" in key else "",
                )
        raise errors.ServiceError("This iHeart station has no playable stream")


class RadioBrowserResolver(StreamResolver):
    """Station pages on radio-browser.info (https://www.radio-browser.info/history/<uuid>).

    The site is built by JavaScript, so the page holds nothing to find. Its
    public API turns the station's id into the real stream address.
    """

    HOSTNAMES = {"radio-browser.info", "www.radio-browser.info"}
    UUID = re.compile(
        r"(?:^|/)([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})(?:/|$)",
        re.IGNORECASE,
    )
    SERVERS = (
        "all.api.radio-browser.info",
        "de1.api.radio-browser.info",
        "de2.api.radio-browser.info",
        "fi1.api.radio-browser.info",
    )

    def __init__(self, session: Optional[requests.Session] = None) -> None:
        self._session = session or requests.Session()

    def _station_uuid(self, url: str) -> Optional[str]:
        parsed = urlparse(url)
        if (parsed.hostname or "").lower() not in self.HOSTNAMES:
            return None
        match = self.UUID.search(parsed.path)
        return match.group(1).lower() if match else None

    def supports(self, url: str) -> bool:
        return self._station_uuid(url) is not None

    def _ask(self, path: str):
        last_error: Optional[Exception] = None
        for server in self.SERVERS:
            try:
                response = self._session.get(
                    f"https://{server}/json/{path}",
                    headers={"User-Agent": "TTMediaBot/1.0"},
                    timeout=(5, 15),
                )
                response.raise_for_status()
                return response.json()
            except (requests.RequestException, ValueError) as exc:
                last_error = exc
        raise errors.ServiceError(f"Failed to look up the radio station: {last_error}")

    def resolve(self, url: str) -> StreamResolution:
        station_uuid = self._station_uuid(url)
        if not station_uuid:
            raise errors.ServiceError("Not a radio-browser station link")
        # /url/<uuid> is the call radio-browser asks players to use: it counts
        # the listen and returns the working stream address.
        data = self._ask(f"url/{station_uuid}")
        stream_url = data.get("url") if isinstance(data, dict) and data.get("ok") else None
        name = data.get("name") if isinstance(data, dict) else None
        if not (isinstance(stream_url, str) and stream_url.startswith(("http://", "https://"))):
            stations = self._ask(f"stations/byuuid/{station_uuid}")
            station = stations[0] if isinstance(stations, list) and stations and isinstance(stations[0], dict) else {}
            stream_url = station.get("url_resolved") or station.get("url")
            name = name or station.get("name")
        if not (isinstance(stream_url, str) and stream_url.startswith(("http://", "https://"))):
            raise errors.ServiceError("This radio station has no playable stream")
        return StreamResolution(
            url=stream_url,
            name=name.strip() if isinstance(name, str) and name.strip() else "Radio",
            format="",
        )


class _SilentLogger:
    def debug(self, message): pass
    def info(self, message): pass
    def warning(self, message): pass
    def error(self, message): pass


class GenericPageResolver:
    """Last resort for any web page the bot has no special rule for.

    Direct audio links and live streams are left alone (returns None). For an
    ordinary web page it looks for the audio inside it: audio and video tags,
    social-sharing tags, structured data, playlist and stream links, stream
    addresses in the page's scripts, and embedded players (one level deep).
    The best candidates are tested and the first one that answers is played.
    As a final step it asks yt-dlp, when that is installed.
    """

    MAX_PROBES = 8
    MAX_FRAMES = 3
    PLAYLIST_EXTENSIONS = {".m3u", ".m3u8", ".pls"}
    PREFERRED_EXTENSIONS = {".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac", ".wav"} | PLAYLIST_EXTENSIONS
    IGNORED_EXTENSIONS = {
        ".css", ".js", ".json", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp",
        ".ico", ".woff", ".woff2", ".ttf", ".html", ".htm", ".xml", ".txt", ".vtt", ".srt",
    }
    HTML_TYPES = ("text/html", "application/xhtml")
    PLAYABLE_TYPES = (
        "audio/", "video/", "application/ogg", "application/vnd.apple.mpegurl",
        "application/x-mpegurl", "audio/x-mpegurl", "audio/x-scpls",
        "application/octet-stream", "binary/octet-stream",
    )
    KEYED_PATTERNS = (
        # "streamUrl": "https://..."  (stream-like keys need no file extension)
        (r"[\"']?(?:stream|stream_?url|streamurl|stream_?uri|audio_?url|audiourl|audio_?src|"
         r"hls|hls_?url|mp3|mp3_?url|content_?url|contenturl|listen_?url|live_?url|player_?url)"
         r"[\"']?\s*[:=]\s*[\"'](https?:[^\"'\s<>]+)[\"']", 60),
        # "file"/"src"/"url" keys count only when the value is clearly audio
        (r"[\"']?(?:file|src|url|source|href)[\"']?\s*[:=]\s*[\"']"
         r"(https?:[^\"'\s<>]+\.(?:mp3|m4a|aac|ogg|opus|wav|flac|m3u8?|pls)(?:\?[^\"'\s<>]*)?)[\"']", 55),
        # any quoted audio address
        (r"[\"'](https?:[^\"'\s<>]+\.(?:mp3|m4a|aac|ogg|opus|wav|flac|m3u8?|pls)(?:\?[^\"'\s<>]*)?)[\"']", 40),
    )

    def __init__(self, session: Optional[requests.Session] = None) -> None:
        self._session = session or requests.Session()

    # -- public ---------------------------------------------------------
    def resolve(self, url: str) -> Optional[StreamResolution]:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return None
        if HtmlMediaResolver._looks_like_media_url(url):
            return None
        try:
            response = self._session.get(
                url,
                headers={"User-Agent": DEFAULT_USER_AGENT},
                timeout=(5, 12),
                allow_redirects=True,
                stream=True,
            )
        except Exception:
            # Live streams that answer "ICY 200 OK" and similar oddities end
            # up here; the player knows how to handle them.
            return None
        try:
            content_type = str(response.headers.get("Content-Type", "")).lower()
            if any(key.lower().startswith("icy-") for key in response.headers):
                return None
            if not content_type.startswith(self.HTML_TYPES):
                return None
            if getattr(response, "status_code", 200) >= 400:
                return None
            document = HtmlMediaResolver._read_document(response)
            base_url = response.url or url
        finally:
            response.close()

        candidates = self._candidates(document, base_url, depth=0)
        title = self._title(document)
        found = self._first_working(candidates, base_url)
        if found:
            return StreamResolution(
                url=found,
                name=title or HtmlMediaResolver._guess_name(found, url),
                format=HtmlMediaResolver._guess_format(found),
                http_headers={"User-Agent": DEFAULT_USER_AGENT, "Referer": base_url},
            )
        extracted = self._ask_ytdlp(url)
        if extracted:
            return extracted
        raise errors.ServiceError("No playable audio found in that page")

    # -- finding candidates ---------------------------------------------
    def _candidates(self, document: str, base_url: str, depth: int) -> List[tuple]:
        """Returns [(score, url)], best first, without duplicates."""
        found: Dict[str, int] = {}

        def add(value: str, score: int) -> None:
            normalized = self._normalize(value, base_url)
            if not normalized:
                return
            extension = os.path.splitext(urlparse(normalized).path)[1].lower()
            if extension in self.IGNORED_EXTENSIONS:
                return
            if extension in self.PREFERRED_EXTENSIONS:
                score += 3
            if score > found.get(normalized, -1):
                found[normalized] = score

        soup = BeautifulSoup(document, "html.parser")
        for selector, attribute, score in (
            ("audio[src]", "src", 100),
            ("audio source[src]", "src", 100),
            ("meta[property='og:audio']", "content", 92),
            ("meta[property='og:audio:url']", "content", 92),
            ("meta[property='og:audio:secure_url']", "content", 92),
            ("meta[name='twitter:player:stream']", "content", 92),
            ("link[rel='alternate'][type^='audio']", "href", 88),
            ("video source[src]", "src", 80),
            ("video[src]", "src", 80),
            ("meta[property='og:video']", "content", 70),
            ("meta[property='og:video:url']", "content", 70),
        ):
            for element in soup.select(selector):
                add(element.get(attribute, ""), score)
        # data-src="..." and friends on players
        for element in soup.find_all(True):
            for name, value in element.attrs.items():
                if isinstance(name, str) and name.lower() in (
                    "data-src", "data-url", "data-stream", "data-stream-url", "data-audio",
                    "data-mp3", "data-file", "data-href", "data-source", "data-hls", "data-media",
                ) and isinstance(value, str) and value.lower().startswith(("http", "/", ".")):
                    if self._plausible_audio(value) or "stream" in name.lower() or "audio" in name.lower() or "mp3" in name.lower() or "hls" in name.lower():
                        add(value, 70)
        for anchor in soup.select("a[href]"):
            if HtmlMediaResolver._looks_like_media_url(anchor.get("href", "")):
                add(anchor.get("href", ""), 50)
        text = document.replace("\\/", "/").replace("\\u002F", "/").replace("\\u002f", "/")
        text = html.unescape(text)
        for pattern, score in self.KEYED_PATTERNS:
            for match in re.findall(pattern, text, flags=re.IGNORECASE):
                add(match, score)

        if depth == 0:
            frames = 0
            for frame in soup.select("iframe[src]"):
                if frames >= self.MAX_FRAMES:
                    break
                frame_url = self._normalize(frame.get("src", ""), base_url)
                if not frame_url:
                    continue
                frames += 1
                try:
                    reply = self._session.get(
                        frame_url,
                        headers={"User-Agent": DEFAULT_USER_AGENT, "Referer": base_url},
                        timeout=(5, 10),
                        stream=True,
                    )
                    try:
                        if str(reply.headers.get("Content-Type", "")).lower().startswith(self.HTML_TYPES):
                            inner = HtmlMediaResolver._read_document(reply)
                            for score, inner_url in self._candidates(inner, reply.url or frame_url, depth=1):
                                add(inner_url, max(score - 20, 10))
                    finally:
                        reply.close()
                except Exception:
                    continue
        return sorted(((score, value) for value, score in found.items()), key=lambda item: -item[0])

    @classmethod
    def _plausible_audio(cls, value: str) -> bool:
        return HtmlMediaResolver._looks_like_media_url(value)

    @staticmethod
    def _normalize(value: str, base_url: str) -> Optional[str]:
        value = html.unescape(str(value or "")).replace("\\/", "/").strip()
        if not value or value.startswith(("blob:", "data:", "javascript:", "#")):
            return None
        resolved = urljoin(base_url, value)
        if urlparse(resolved).scheme not in ("http", "https"):
            return None
        if resolved == base_url:
            return None
        return resolved

    @staticmethod
    def _title(document: str) -> str:
        soup = BeautifulSoup(document, "html.parser")
        for selector, attribute in (("meta[property='og:title']", "content"), ("title", None)):
            element = soup.select_one(selector)
            if element:
                text = element.get(attribute, "") if attribute else element.get_text()
                text = " ".join(str(text).split())
                if text:
                    return text[:120]
        return ""

    # -- testing candidates ---------------------------------------------
    def _first_working(self, candidates: List[tuple], base_url: str) -> Optional[str]:
        unverified: Optional[str] = None
        for _, candidate in candidates[: self.MAX_PROBES]:
            verdict = self._probe(candidate, base_url)
            if verdict == "yes":
                return candidate
            if verdict == "unknown" and unverified is None:
                unverified = candidate
        return unverified

    def _probe(self, url: str, referer: str) -> str:
        extension = os.path.splitext(urlparse(url).path)[1].lower()
        try:
            response = self._session.get(
                url,
                headers={"User-Agent": DEFAULT_USER_AGENT, "Referer": referer},
                timeout=(4, 8),
                allow_redirects=True,
                stream=True,
            )
        except Exception:
            return "unknown"
        try:
            if getattr(response, "status_code", 200) >= 400:
                return "no"
            content_type = str(response.headers.get("Content-Type", "")).lower()
            if any(key.lower().startswith("icy-") for key in response.headers):
                return "yes"
            if content_type.startswith(self.PLAYABLE_TYPES):
                return "yes"
            if extension in self.PLAYLIST_EXTENSIONS and not content_type.startswith(self.HTML_TYPES):
                return "yes"
            if content_type.startswith(("text/html", "application/json", "image/", "text/css", "application/javascript", "text/javascript")):
                return "no"
            return "unknown"
        finally:
            response.close()

    # -- last step ----------------------------------------------------------
    @staticmethod
    def _ask_ytdlp(url: str) -> Optional[StreamResolution]:
        try:
            import yt_dlp  # type: ignore
        except Exception:
            return None
        try:
            options = {
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "socket_timeout": 10,
                "skip_download": True,
                "logger": _SilentLogger(),
            }
            with yt_dlp.YoutubeDL(options) as ydl:
                info = ydl.extract_info(url, download=False)
            if not isinstance(info, dict):
                return None
            if info.get("entries"):
                entries = [entry for entry in info["entries"] if isinstance(entry, dict)]
                info = entries[0] if entries else {}
            media_url = info.get("url")
            if not (isinstance(media_url, str) and media_url.startswith(("http://", "https://"))):
                return None
            return StreamResolution(
                url=media_url,
                name=str(info.get("title") or ""),
                format=str(info.get("ext") or ""),
                http_headers=dict(info.get("http_headers") or {}) or None,
            )
        except Exception:
            return None


class StreamResolverRegistry:
    def __init__(
        self,
        resolvers: Optional[List[StreamResolver]] = None,
        fallback: Optional[GenericPageResolver] = None,
    ) -> None:
        if resolvers is None:
            resolvers = [
                GetemStreamResolver(),
                IHeartStreamResolver(),
                RadioBrowserResolver(),
            ]
            if fallback is None:
                fallback = GenericPageResolver()
        self._resolvers = resolvers
        self._fallback = fallback

    def resolve(self, url: str) -> Optional[StreamResolution]:
        for resolver in self._resolvers:
            if not resolver.supports(url):
                continue
            logging.info(
                "Resolving stream page with %s: %s",
                resolver.__class__.__name__,
                url,
            )
            return resolver.resolve(url)
        if self._fallback is not None:
            logging.info("Looking for audio in page: %s", url)
            return self._fallback.resolve(url)
        return None
