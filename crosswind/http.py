"""Small JSON-over-HTTP client with an in-memory cache."""
import json
import threading
import time
import urllib.error
import urllib.request

USER_AGENT = "crosswind/1.0"


class UpstreamError(Exception):
    """A data provider failed. `status` is None when it could not be reached."""

    def __init__(self, provider, status=None):
        self.provider = provider
        self.status = status
        detail = f"returned HTTP {status}" if status else "could not be reached"
        super().__init__(f"{provider} {detail}")


def post_json(url, provider, body, timeout=15):
    """Sends JSON and ignores the reply."""
    request = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST",
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout):
            pass
    except urllib.error.HTTPError as error:
        raise UpstreamError(provider, error.code) from error
    except OSError as error:
        raise UpstreamError(provider) from error


def get_text(url, provider, timeout=25):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read().decode()
    except urllib.error.HTTPError as error:
        raise UpstreamError(provider, error.code) from error
    except (OSError, ValueError) as error:
        raise UpstreamError(provider) from error


def get_json(url, provider, headers=None, timeout=15):
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json", **(headers or {})}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise UpstreamError(provider, error.code) from error
    except (OSError, ValueError) as error:
        raise UpstreamError(provider) from error


class Cache:
    """TTL cache. Concurrent callers for one key share a single load, and a
    failed refresh falls back to the previous value if it isn't too old."""

    def __init__(self, max_entries=256, max_stale=6 * 3600):
        self._entries = {}
        self._locks = {}
        self._guard = threading.Lock()
        self._max_entries = max_entries
        self._max_stale = max_stale

    def get(self, key, ttl, load):
        with self._guard:
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:
            entry = self._entries.get(key)
            age = time.time() - entry[0] if entry else None
            if entry and age < ttl:
                return entry[1]
            try:
                value = load()
            except UpstreamError:
                if entry and age < self._max_stale:
                    return entry[1]
                raise
            with self._guard:
                self._entries[key] = (time.time(), value)
                while len(self._entries) > self._max_entries:
                    oldest = min(self._entries, key=lambda k: self._entries[k][0])
                    del self._entries[oldest]
                    self._locks.pop(oldest, None)
            return value


cache = Cache()
