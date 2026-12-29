"""Per-process limits for interactive aircraft lookups."""
from collections import deque
from concurrent.futures import Future, TimeoutError
from math import ceil
from threading import Lock
import time

from cachetools import TTLCache
from fastapi import HTTPException

from tracks import MAX_POSITION_AGE_S, snapshot_age


class ClientLimiter:
    """Count accepted requests in a rolling minute, including cache hits."""

    def __init__(self, timer=time.monotonic):
        self.timer = timer
        self.clients = TTLCache(maxsize=10000, ttl=60, timer=timer)
        self.lock = Lock()

    def retry_after(self, client):
        with self.lock:
            now = self.timer()
            starts = self.clients.get(client, deque())
            while starts and starts[0] <= now - 60:
                starts.popleft()
            if len(starts) >= 20:
                return ceil(starts[0] + 60 - now)
            starts.append(now)
            self.clients[client] = starts
            return 0


def fresh_snapshot(data):
    return (isinstance(data, dict) and isinstance(data.get("aircraft"), list)
            and snapshot_age(data, time.time()) <= MAX_POSITION_AGE_S)


class LiveSnapshots:
    """Share raw data only. Each caller selects and formats its own result."""

    def __init__(self, ttl=2.5, timer=time.monotonic):
        self.cache = TTLCache(maxsize=128, ttl=ttl, timer=timer)
        self.pending = {}
        self.lock = Lock()

    def get(self, lat, lon, radius, fetch, timeout):
        key = (lat, lon, radius)
        with self.lock:
            cached = self.cache.get(key)
            if fresh_snapshot(cached):
                return cached
            pending = self.pending.get(key)
            if pending is None:
                pending = self.pending[key] = Future()
                leader = True
            else:
                leader = False

        # Never hold the lock across a provider call or a wait.
        if not leader:
            try:
                return pending.result(timeout=timeout)
            except TimeoutError:
                raise HTTPException(status_code=502, detail="Flight data lookup timed out.")

        try:
            data = fetch(lat, lon, radius)
            if fresh_snapshot(data):
                with self.lock:
                    self.cache[key] = data
            pending.set_result(data)
            return data
        except BaseException as exc:
            pending.set_exception(exc)
            raise
        finally:
            with self.lock:
                del self.pending[key]
