"""Fetchers for the bronze step.

HttpFetcher   live mode: respects robots.txt, waits min_delay_s per host, retries 5xx and
              connection errors, standard library only.
FixtureFetcher eval and sandbox mode: serves committed snapshots from a manifest, so runs
              are deterministic and need no network. A manifest entry can also carry a
              simulated status (e.g. 503) for outage cases.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
import urllib.robotparser
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse

from oncall.config import CrawlConfig


@dataclass
class FetchResult:
    url: str
    final_url: str | None
    status: int | None  # None when no HTTP response arrived (connection error, robots)
    body: bytes
    attempts: int
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.status == 200 and self.error is None


class Fetcher(Protocol):
    def fetch(self, url: str) -> FetchResult: ...


class HttpFetcher:
    def __init__(self, crawl: CrawlConfig, *, sleep: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic,
                 opener: Callable[..., object] | None = None):
        self.crawl = crawl
        self.sleep = sleep
        self.clock = clock
        self.opener = opener or urllib.request.urlopen
        self._last_request: dict[str, float] = {}
        self._robots: dict[str, tuple[urllib.robotparser.RobotFileParser | None, str | None, int | None]] = {}

    def _wait_for_host(self, host: str) -> None:
        last = self._last_request.get(host)
        if last is not None:
            remaining = self.crawl.min_delay_s - (self.clock() - last)
            if remaining > 0:
                self.sleep(remaining)
        self._last_request[host] = self.clock()

    def _get(self, url: str) -> tuple[int, str, bytes]:
        request = urllib.request.Request(url, headers={"User-Agent": self.crawl.user_agent})
        with self.opener(request, timeout=self.crawl.timeout_s) as response:  # type: ignore[attr-defined]
            return response.status, response.geturl(), response.read()

    def _robots_for(self, url: str) -> tuple[urllib.robotparser.RobotFileParser | None, str | None, int | None]:
        """(parser, None, None) when robots.txt was read or is absent; (None, reason, status) to block.

        RFC 9309: 4xx (except 401/403) means no rules, so crawl; 5xx or unreachable means
        assume complete disallow. The reason is kept so an outage reads as an outage.
        """
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if origin not in self._robots:
            parser: urllib.robotparser.RobotFileParser | None = urllib.robotparser.RobotFileParser()
            reason = None
            status: int | None = None
            for attempt in range(1, self.crawl.max_attempts + 1):  # 5xx / unreachable are retried
                self._wait_for_host(parsed.netloc)
                try:
                    _, _, body = self._get(origin + "/robots.txt")
                    parser = urllib.robotparser.RobotFileParser()
                    parser.parse(body.decode("utf-8", errors="replace").splitlines())
                    reason = None
                    break
                except urllib.error.HTTPError as exc:
                    exc.close()
                    if exc.code in (401, 403):
                        parser, reason, status = None, f"robots.txt forbidden (HTTP {exc.code})", exc.code
                        break
                    if exc.code < 500:
                        parser = urllib.robotparser.RobotFileParser()
                        parser.allow_all = True
                        reason = status = None
                        break
                    parser, reason, status = None, f"robots.txt unavailable (HTTP {exc.code})", exc.code
                except Exception as exc:  # unreachable host, timeout, protocol error
                    parser, reason, status = None, f"robots.txt unreachable ({type(exc).__name__})", None
                if attempt < self.crawl.max_attempts:
                    self.sleep(2.0 * 2 ** (attempt - 1))
            self._robots[origin] = (parser, reason, status)
        return self._robots[origin]

    def check_robots(self, url: str) -> tuple[str | None, int | None]:
        """(None, None) when the URL may be fetched, else (reason, status code if any)."""
        parser, reason, status = self._robots_for(url)
        if parser is None:
            return reason, status
        if not parser.can_fetch(self.crawl.user_agent, url):
            return "disallowed by robots.txt", None
        return None, None

    def allowed(self, url: str) -> bool:
        return self.check_robots(url)[0] is None

    def fetch(self, url: str) -> FetchResult:
        blocked, robots_status = self.check_robots(url)
        if blocked:
            return FetchResult(url, None, robots_status, b"", 0, error=blocked)
        host = urlparse(url).netloc
        last_error = None
        status = None
        for attempt in range(1, self.crawl.max_attempts + 1):
            self._wait_for_host(host)
            try:
                status, final_url, body = self._get(url)
                if final_url and final_url != url:
                    blocked, _ = self.check_robots(final_url)
                    if blocked:
                        return FetchResult(url, final_url, None, b"", attempt,
                                           error=f"redirect target {blocked}")
                return FetchResult(url, final_url, status, body, attempt)
            except urllib.error.HTTPError as exc:
                exc.close()
                status, last_error = exc.code, f"HTTP {exc.code}"
                if exc.code < 500:
                    return FetchResult(url, None, exc.code, b"", attempt, error=last_error)
            except Exception as exc:  # URLError, timeouts, IncompleteRead, BadStatusLine, ...
                status, last_error = None, f"{type(exc).__name__}: {exc}"[:300]
            if attempt < self.crawl.max_attempts:
                self.sleep(2.0 * 2 ** (attempt - 1))
        return FetchResult(url, None, status, b"", self.crawl.max_attempts, error=last_error)


class FixtureFetcher:
    """Serves pages from <corpus_dir>/manifest.json. Unknown URLs return 404."""

    def __init__(self, corpus_dir: Path):
        self.corpus_dir = corpus_dir
        manifest = json.loads((corpus_dir / "manifest.json").read_text(encoding="utf-8"))
        self.pages = {p["url"]: p for p in manifest["pages"]}

    def fetch(self, url: str) -> FetchResult:
        page = self.pages.get(url)
        if page is None:
            return FetchResult(url, None, 404, b"", 1, error="HTTP 404 (not in fixture manifest)")
        status = page.get("simulate_status", 200)
        if status != 200:
            return FetchResult(url, None, status or None, b"", 1,  # 0 = no HTTP response at all
                               error=page.get("simulate_error", f"HTTP {status}"))
        body = (self.corpus_dir / page["path"]).read_bytes()
        return FetchResult(url, page.get("final_url") or url, 200, body, 1)
