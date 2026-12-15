"""HTTP layer for the growth scanner, built on the IPO module's polite Fetcher (robots.txt, retries, disk cache).

Adds: per-host request spacing (SEC <= 5/s, Massive 5/min), per-host headers (SEC User-Agent, Massive bearer key),
HTTP 429 back-off with the observed limit logged, a body-size guard, and ttl 0 = "don't keep the raw file".
Secrets travel only in headers, so URLs in logs and failure lists never contain them.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.robotparser
from pathlib import Path
from urllib.parse import urlsplit

import requests

from ipo.fetch import Fetcher, FetchError

from .config import data_path, now_ist, secret

logger = logging.getLogger("growth.fetch")

__all__ = ["GrowthFetcher", "FetchError"]


class GrowthFetcher(Fetcher):
    def __init__(self, cfg: dict, cache_dir: Path, offline: bool = False):
        src = cfg["sources"]
        shim = {"sources": {**src, "nse": {"home": src["nse"]["home"]}}}
        super().__init__(shim, cache_dir, offline)
        self.host_interval = {h: float(s) for h, s in (src.get("host_min_interval") or {}).items()}
        self.backoff_429 = list(src.get("rate_limit_backoff_seconds") or [60])
        self.max_body = int(float(src.get("max_body_mb", 40)) * 1024 * 1024)
        self.requests_made: dict[str, int] = {}
        self.blocked_hosts: set[str] = set()

    # -- per-host headers (secrets only here) ----------------------------------
    def _host_headers(self, host: str) -> dict:
        if host.endswith("sec.gov"):
            ua = secret("SEC_USER_AGENT")
            if not ua:
                raise FetchError("sec: SEC_USER_AGENT is not set")
            return {"User-Agent": ua, "Accept-Encoding": "gzip, deflate"}
        if host.endswith("massive.com") or host.endswith("polygon.io"):
            key = secret("MASSIVE_API_KEY")
            if not key:
                raise FetchError("massive: MASSIVE_API_KEY is not set")
            return {"Authorization": f"Bearer {key}"}
        return {}

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            try:
                hdr = self._host_headers(parts.netloc)
                r = self._session.get(base + "/robots.txt", timeout=self.timeout, headers=hdr)
                if r.status_code >= 400 or "<html" in r.text[:500].lower():
                    rp = None
                else:
                    rp.parse(r.text.splitlines())
            except (requests.RequestException, FetchError):
                rp = None
            self._robots[base] = rp
        rp = self._robots[base]
        ua = self._host_headers(parts.netloc).get("User-Agent", self.ua) if parts.netloc.endswith("sec.gov") else self.ua
        return True if rp is None else rp.can_fetch(ua, url)

    def _wait(self, host: str) -> None:
        gap_needed = self.host_interval.get(host, self.min_interval)
        last = self._last_hit.get(host, 0.0)
        gap = time.monotonic() - last
        if gap < gap_needed:
            time.sleep(gap_needed - gap)
        self._last_hit[host] = time.monotonic()

    def _fetch(self, url: str, source: str, ttl_key: str, referer: str | None) -> bytes:
        ttl = int(self.ttl.get(ttl_key, 600))
        if ttl > 0:
            return super()._fetch(url, source, ttl_key, referer)
        if self.offline:
            body = self._cached(url, 10**10)
            if body is None:
                raise self._fail(source, url, "offline and not cached")
            return body
        return self._download(url, source, referer)  # not cached: parsed once into compact facts

    def _download(self, url: str, source: str, referer: str | None) -> bytes:
        host = urlsplit(url).netloc
        if host in self.blocked_hosts:
            raise self._fail(source, url, "host blocked earlier this run (403) - not retried")
        try:
            headers = self._host_headers(host)
        except FetchError as exc:
            raise self._fail(source, url, str(exc)) from exc
        if not self.allowed(url):
            raise self._fail(source, url, "disallowed by robots.txt")
        is_nse = host.endswith("nseindia.com")
        if referer:
            headers["Referer"] = referer
        if is_nse:
            headers.setdefault("Referer", self.nse_home)
            headers["Accept"] = "application/json, text/plain, */*"
        err, rl_try = "unknown", 0
        attempt = 0
        while attempt < self.retries:
            attempt += 1
            try:
                if is_nse and not self._nse_warm:
                    self._wait(urlsplit(self.nse_home).netloc)
                    self._session.get(self.nse_home, timeout=self.timeout)
                    self._nse_warm = True
                self._wait(host)
                left = self.time_left()
                if left is not None and left <= 1:
                    raise self._fail(source, url, "run time limit reached")
                r = self._session.get(url, timeout=self.timeout, headers=headers, stream=True)
                self.requests_made[host] = self.requests_made.get(host, 0) + 1
                if r.status_code == 429:
                    retry_after = r.headers.get("Retry-After")
                    self._log_rate_limit(host, retry_after)
                    if rl_try < len(self.backoff_429):
                        wait = float(retry_after) if (retry_after or "").isdigit() else self.backoff_429[rl_try]
                        rl_try += 1
                        attempt -= 1  # a 429 is not a failed attempt: wait and try again
                        left = self.time_left()
                        if left is not None and left < wait + 5:
                            raise self._fail(source, url, "HTTP 429 and no time left to wait")
                        time.sleep(wait)
                        continue
                    raise self._fail(source, url, "HTTP 429 (rate limited) after back-off")
                if r.status_code in (401, 403):
                    if host.endswith("massive.com") or host.endswith("polygon.io"):
                        # Massive answers 403 for dates outside the plan (today / beyond 2 yrs): not a block
                        raise self._fail(source, url, f"HTTP {r.status_code} (not authorized for this request)")
                    self.blocked_hosts.add(host)
                    raise self._fail(source, url, f"HTTP {r.status_code} (blocked)")
                if r.status_code == 404:
                    raise self._fail(source, url, "HTTP 404")
                r.raise_for_status()
                body = bytearray()
                for chunk in r.iter_content(65536):
                    body.extend(chunk)
                    if len(body) > self.max_body:
                        r.close()
                        raise self._fail(source, url, f"body larger than {self.max_body // 1048576} MB (skipped)")
                return bytes(body)
            except FetchError:
                raise
            except requests.RequestException as exc:
                err = str(exc)[:200]
                if attempt < self.retries:
                    time.sleep(self.backoff * attempt)
        raise self._fail(source, url, err)

    def _log_rate_limit(self, host: str, retry_after: str | None) -> None:
        n = self.requests_made.get(host, 0)
        logger.warning("HTTP 429 from %s after %d requests this run (Retry-After=%s)", host, n, retry_after)
        with open(data_path("rate_limits.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": now_ist().isoformat(), "host": host, "requests_this_run": n,
                                 "retry_after": retry_after, "interval_s": self.host_interval.get(host)}) + "\n")

    def _fail(self, source: str, url: str, error: str) -> FetchError:
        exc = super()._fail(source, url, error)
        with open(data_path("fetch_failures.jsonl"), "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": now_ist().isoformat(), "source": source, "url": url, "error": error}) + "\n")
        return exc
