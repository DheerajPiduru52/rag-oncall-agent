import io
import json
import urllib.error

from oncall.config import CrawlConfig
from oncall.pipeline.fetch import FixtureFetcher, HttpFetcher

CRAWL = CrawlConfig(user_agent="test-agent", min_delay_s=2.0, timeout_s=5, max_attempts=3)


class FakeResponse(io.BytesIO):
    def __init__(self, body: bytes, url: str, status: int = 200):
        super().__init__(body)
        self.status = status
        self._url = url

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeWeb:
    """routes: url -> list of responses (bytes or int status), consumed in order; last one repeats."""

    def __init__(self, routes):
        self.routes = {k: list(v) for k, v in routes.items()}
        self.requests = []
        self.now = 0.0
        self.sleeps = []

    def opener(self, request, timeout):
        url = request.full_url
        self.requests.append((url, request.get_header("User-agent"), self.now))
        queue = self.routes.get(url, [404])
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, int):
            raise urllib.error.HTTPError(url, item, "err", {}, None)
        if isinstance(item, Exception):
            raise item
        return FakeResponse(item, url)

    def sleep(self, s):
        self.sleeps.append(s)
        self.now += s

    def clock(self):
        return self.now

    def fetcher(self):
        return HttpFetcher(CRAWL, sleep=self.sleep, clock=self.clock, opener=self.opener)


def test_fetch_ok_sends_user_agent():
    web = FakeWeb({"https://a.org/robots.txt": [b"User-agent: *\nAllow: /"], "https://a.org/p": [b"<html>hi</html>"]})
    r = web.fetcher().fetch("https://a.org/p")
    assert r.ok and r.body == b"<html>hi</html>" and r.attempts == 1
    assert all(ua == "test-agent" for _, ua, _ in web.requests)


def test_robots_disallow_is_respected():
    web = FakeWeb({"https://a.org/robots.txt": [b"User-agent: *\nDisallow: /docs/1.3"],
                   "https://a.org/docs/1.3/x": [b"nope"]})
    r = web.fetcher().fetch("https://a.org/docs/1.3/x")
    assert not r.ok and "robots" in r.error
    assert [u for u, _, _ in web.requests] == ["https://a.org/robots.txt"]


def test_missing_robots_allows_fetch():
    web = FakeWeb({"https://a.org/p": [b"ok"]})  # robots.txt -> 404
    assert web.fetcher().fetch("https://a.org/p").ok


def test_5xx_retried_then_succeeds():
    web = FakeWeb({"https://a.org/p": [503, 502, b"ok"]})
    r = web.fetcher().fetch("https://a.org/p")
    assert r.ok and r.attempts == 3


def test_5xx_exhausts_attempts():
    web = FakeWeb({"https://a.org/p": [503]})
    r = web.fetcher().fetch("https://a.org/p")
    assert not r.ok and r.status == 503 and r.attempts == 3


def test_connection_error_retried():
    web = FakeWeb({"https://a.org/p": [urllib.error.URLError("down"), b"ok"]})
    assert web.fetcher().fetch("https://a.org/p").attempts == 2


def test_404_not_retried():
    web = FakeWeb({"https://a.org/robots.txt": [b""], "https://a.org/p": [404]})
    r = web.fetcher().fetch("https://a.org/p")
    assert r.status == 404 and r.attempts == 1


def test_per_host_delay():
    web = FakeWeb({"https://a.org/robots.txt": [b""], "https://a.org/1": [b"1"], "https://a.org/2": [b"2"],
                   "https://b.org/robots.txt": [b""], "https://b.org/1": [b"1"]})
    f = web.fetcher()
    for u in ["https://a.org/1", "https://a.org/2", "https://b.org/1"]:
        f.fetch(u)
    times = {}
    for url, _, t in web.requests:
        times.setdefault(url.split("/")[2], []).append(t)
    for host_times in times.values():
        assert all(b - a >= CRAWL.min_delay_s for a, b in zip(host_times, host_times[1:], strict=False))


def test_fixture_fetcher(tmp_path):
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "a.html").write_bytes(b"<p>a</p>")
    (tmp_path / "manifest.json").write_text(json.dumps({"pages": [
        {"url": "https://x/a", "path": "s/a.html"},
        {"url": "https://x/down", "path": "s/a.html", "simulate_status": 503},
    ]}))
    f = FixtureFetcher(tmp_path)
    assert f.fetch("https://x/a").body == b"<p>a</p>"
    assert f.fetch("https://x/down").status == 503 and not f.fetch("https://x/down").ok
    assert f.fetch("https://x/missing").status == 404
