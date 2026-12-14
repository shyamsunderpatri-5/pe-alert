"""One polite HTTP layer for every IPO data source: robots.txt, per-host rate limit, timeouts, retries, disk cache.

A failure never raises past the caller's source wrapper: sources catch FetchError, mark their fields N/A and log it.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import urllib.robotparser
from pathlib import Path
from urllib.parse import urlsplit

import requests

logger = logging.getLogger("ipo.fetch")


class FetchError(Exception):
    pass


class Fetcher:
    def __init__(self, cfg: dict, cache_dir: Path, offline: bool = False):
        src = cfg["sources"]
        self.ua = src["user_agent"]
        self.timeout = src["timeout_seconds"]
        self.retries = src["retries"]
        self.backoff = src["backoff_seconds"]
        self.min_interval = src["min_interval_seconds"]
        self.ttl = src["cache_ttl_seconds"]
        self.nse_home = src["nse"]["home"]
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.offline = offline          # tests / replays: cache only, never the network
        self.failures: list[dict] = []  # every failed fetch this run: {source, url, error}
        self._last_hit: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": self.ua, "Accept-Language": "en-US,en;q=0.9"})
        self._nse_warm = False
        # Hard time limit for the whole run (time.monotonic() value). After it, cached copies of any age are
        # used and nothing new is downloaded, so the alert still goes out on time.
        self.deadline: float | None = None
        self.stale_ok: set[str] = set()  # ttl keys for which any cached copy is good enough (time-critical runs)

    def time_left(self) -> float | None:
        return None if self.deadline is None else self.deadline - time.monotonic()

    # -- robots / rate limit -------------------------------------------------
    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                r = self._session.get(base + "/robots.txt", timeout=self.timeout)
                if r.status_code >= 400 or "<html" in r.text[:500].lower():
                    rp = None  # no robots.txt (or an HTML page instead): nothing disallowed
                else:
                    rp.parse(r.text.splitlines())
            except requests.RequestException:
                rp = None
            self._robots[base] = rp
        rp = self._robots[base]
        return True if rp is None else rp.can_fetch(self.ua, url)

    def _wait(self, host: str) -> None:
        last = self._last_hit.get(host, 0.0)
        gap = time.monotonic() - last
        if gap < self.min_interval:
            time.sleep(self.min_interval - gap)
        self._last_hit[host] = time.monotonic()

    # -- cache ---------------------------------------------------------------
    def _cache_file(self, url: str) -> Path:
        return self.cache_dir / (hashlib.sha1(url.encode()).hexdigest() + ".bin")

    def _cached(self, url: str, ttl: int) -> bytes | None:
        f = self._cache_file(url)
        if f.is_file() and (self.offline or time.time() - f.stat().st_mtime < ttl):
            return f.read_bytes()
        return None

    # -- public --------------------------------------------------------------
    def _fetch(self, url: str, source: str, ttl_key: str, referer: str | None) -> bytes:
        ttl = int(self.ttl.get(ttl_key, 600))
        body = self._cached(url, 10**10 if ttl_key in self.stale_ok else ttl)
        if body is not None:
            return body
        if self.offline:
            raise self._fail(source, url, "offline and not cached")
        left = self.time_left()
        if left is not None and left <= 1:
            stale = self._cached(url, 10**10)
            if stale is not None:
                logger.info("time limit reached: using the cached copy of %s", url)
                return stale
            raise self._fail(source, url, "run time limit reached (not fetched)")
        body = self._download(url, source, referer)
        self._cache_file(url).write_bytes(body)
        return body

    def get(self, url: str, source: str, ttl_key: str, as_json: bool = False, referer: str | None = None):
        body = self._fetch(url, source, ttl_key, referer)
        if as_json:
            try:
                return json.loads(body)
            except ValueError as exc:
                self._cache_file(url).unlink(missing_ok=True)
                raise self._fail(source, url, f"not JSON: {exc}") from exc
        return body.decode("utf-8", errors="replace")

    def get_bytes(self, url: str, source: str, ttl_key: str) -> bytes:
        return self._fetch(url, source, ttl_key, None)

    def _fail(self, source: str, url: str, error: str) -> FetchError:
        self.failures.append({"source": source, "url": url, "error": error})
        logger.warning("Fetch failed [%s] %s: %s", source, url, error)
        return FetchError(f"{source}: {error}")

    def _download(self, url: str, source: str, referer: str | None) -> bytes:
        if not self.allowed(url):
            raise self._fail(source, url, "disallowed by robots.txt")
        host = urlsplit(url).netloc
        is_nse = host.endswith("nseindia.com")
        headers = {"Referer": referer} if referer else {}
        if is_nse:
            headers.setdefault("Referer", self.nse_home)
            headers["Accept"] = "application/json, text/plain, */*"
        err = "unknown"
        for attempt in range(1, self.retries + 1):
            try:
                if is_nse and not self._nse_warm:  # NSE needs its cookies from the home page first
                    self._wait(urlsplit(self.nse_home).netloc)
                    self._session.get(self.nse_home, timeout=self.timeout)
                    self._nse_warm = True
                self._wait(host)
                left = self.time_left()
                if left is not None and left <= 1:
                    raise self._fail(source, url, "run time limit reached")
                timeout = self.timeout if left is None else max(1.0, min(self.timeout, left))
                r = self._session.get(url, timeout=timeout, headers=headers)
                if r.status_code == 403:
                    # Access denied is a decision by the site: do not retry around it.
                    raise self._fail(source, url, "HTTP 403 (blocked)")
                r.raise_for_status()
                return r.content
            except FetchError:
                raise
            except requests.RequestException as exc:
                err = str(exc)[:200]
                left = self.time_left()
                if attempt < self.retries and (left is None or left > self.backoff * attempt + 2):
                    time.sleep(self.backoff * attempt)
                elif attempt < self.retries:
                    break
        raise self._fail(source, url, err)
