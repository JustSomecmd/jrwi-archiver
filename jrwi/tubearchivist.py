"""Asking TubeArchivist whether it has a YouTube video, and where its file is.

The archiver only reads from TubeArchivist: GET /api/ping/, GET /api/video/<id>/, since 0.14.14 GET /api/video/
for a channel's videos, and the video's file under its media_url, each with "Authorization: Token <key>". It never
changes anything there.
"""

from __future__ import annotations

import logging

import requests

log = logging.getLogger(__name__)


class TaError(Exception):
    """TubeArchivist couldn't be asked: not reachable, a wrong token, or an answer that isn't TubeArchivist's."""


class TubeArchivist:
    def __init__(self, url: str, token: str, timeout: float = 20) -> None:
        self.url = (url or "").strip().rstrip("/")
        self.token = (token or "").strip()
        self.timeout = timeout

    @classmethod
    def from_settings(cls, s: dict) -> "TubeArchivist":
        return cls(s.get("ta_url") or "", s.get("ta_token") or "")

    @property
    def configured(self) -> bool:
        return bool(self.url and self.token)

    @property
    def headers(self) -> dict:
        return {"Authorization": f"Token {self.token}"}

    def _get(self, path: str, params: dict | None = None) -> requests.Response:
        try:
            return requests.get(f"{self.url}/{path.lstrip('/')}", params=params, headers=self.headers,
                                timeout=self.timeout)
        except requests.RequestException as e:
            raise TaError(f"TubeArchivist can't be reached at {self.url} ({type(e).__name__})") from None

    def ping(self) -> str:
        """Checks the address and token. Returns a short message; raises TaError when they don't work."""
        r = self._get("/api/ping/")
        if r.status_code in (401, 403):
            raise TaError("TubeArchivist turned the API token down")
        if r.status_code != 200:
            raise TaError(f"TubeArchivist answered HTTP {r.status_code}")
        try:
            body = r.json()
        except ValueError:
            raise TaError("that address doesn't answer like TubeArchivist") from None
        if body.get("response") != "pong":
            raise TaError("that address doesn't answer like TubeArchivist")
        return "connected" + (f", TubeArchivist {body['version']}" if body.get("version") else "")

    def video(self, youtube_id: str) -> dict | None:
        """TubeArchivist's video, or None when it doesn't have it (yet). Only downloaded videos are in its index."""
        r = self._get(f"/api/video/{youtube_id}/")
        if r.status_code == 404:
            return None
        if r.status_code in (401, 403):
            raise TaError("TubeArchivist turned the API token down")
        if r.status_code != 200:
            raise TaError(f"TubeArchivist answered HTTP {r.status_code} for {youtube_id}")
        try:
            body = r.json()
        except ValueError:
            raise TaError("TubeArchivist's answer wasn't JSON") from None
        video = body.get("data", body) if isinstance(body, dict) else None   # older versions wrap it in "data"
        if not isinstance(video, dict) or not video.get("youtube_id"):
            return None
        return video

    def channel_videos(self, channel_id: str, page: int = 1) -> tuple[list[dict], bool]:
        """One page of a channel's downloaded videos, the most recently downloaded first, and whether more pages
        follow. TubeArchivist answers 404 for a page with nothing on it."""
        r = self._get("/api/video/", {"channel": channel_id, "sort": "downloaded", "order": "desc", "page": page})
        if r.status_code == 404:
            return [], False
        if r.status_code in (401, 403):
            raise TaError("TubeArchivist turned the API token down")
        if r.status_code != 200:
            raise TaError(f"TubeArchivist answered HTTP {r.status_code} for channel {channel_id}'s videos")
        try:
            body = r.json()
        except ValueError:
            raise TaError("TubeArchivist's answer wasn't JSON") from None
        videos = [v for v in (body.get("data") or []) if isinstance(v, dict) and v.get("youtube_id")] \
            if isinstance(body, dict) else []
        last = (body.get("paginate") or {}).get("last_page") if isinstance(body, dict) else None
        return videos, bool(last) and page < int(last)

    @staticmethod
    def channel_of(video: dict) -> str | None:
        return (video.get("channel") or {}).get("channel_id") or video.get("channel_id") or None

    @staticmethod
    def duration(video: dict) -> float | None:
        d = (video.get("player") or {}).get("duration")
        try:
            return float(d) if d else None
        except (TypeError, ValueError):
            return None

    def file_url(self, video: dict) -> str | None:
        """The address of the video's file in TubeArchivist, which takes the same token."""
        media = video.get("media_url")
        if not media:
            return None
        return media if media.startswith("http") else f"{self.url}/{media.lstrip('/')}"
