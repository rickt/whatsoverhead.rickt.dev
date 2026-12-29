"""Exercise the shared provider queue without contacting adsb.fi."""
from concurrent.futures import ThreadPoolExecutor
from email.utils import formatdate
from threading import Event
import time
from unittest.mock import patch

from test_shortcuts import ShortcutTest, site


def error(status, retry_after=None):
    response = site.requests.Response()
    response.status_code = status
    if retry_after is not None:
        response.headers["Retry-After"] = retry_after
    return response


class ProviderTest(ShortcutTest):
    def test_interactive_request_preempts_waiting_poll_retry(self):
        # Let the poll get a 429. Hold its second attempt in the queue until
        # the interactive request also reaches the queue.
        limiter = self.limiter
        limiter.interval = 1.1
        poll_waiting = Event()
        lookup_waiting = Event()
        original_wait = limiter.condition.wait
        calls = []

        def observe_wait(timeout):
            if limiter.interactive:
                lookup_waiting.set()
            elif limiter.background:
                poll_waiting.set()
            return original_wait(timeout)

        def fetch(url, timeout):
            calls.append((url, time.monotonic()))
            return error(429) if len(calls) == 1 else self.fetch.return_value

        self.fetch.side_effect = fetch
        with patch.object(limiter.condition, "wait", side_effect=observe_wait), ThreadPoolExecutor(2) as pool:
            poll = pool.submit(site.get_aircraft_data, 1, 2, 3, background=True)
            self.assertTrue(poll_waiting.wait(3))
            web = pool.submit(self.lookup, format="web", mode="heard")
            self.assertTrue(lookup_waiting.wait(3))
            self.assertEqual(web.result(timeout=4).status_code, 200)
            self.assertEqual(poll.result(timeout=4), self.snapshot.return_value)

        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0][0], calls[2][0])
        self.assertIn("/lat/0.0/lon/0.0/dist/17", calls[1][0])
        for previous, current in zip(calls, calls[1:]):
            self.assertGreaterEqual(current[1] - previous[1], 1.09)
        self.assertEqual(limiter.background_calls, 2)

    def test_retry_after_holds_the_shared_queue(self):
        self.limiter.interval = 1.1
        self.fetch.side_effect = [error(429, "3"), self.fetch.return_value]
        with patch.object(site, "time") as clock:
            clock.monotonic.return_value = 100
            def advance(seconds):
                clock.monotonic.return_value += seconds
            with patch.object(self.limiter.condition, "wait", side_effect=advance) as wait:
                self.assertEqual(site.get_aircraft_data(1, 2, 3), self.snapshot.return_value)
                wait.assert_called_once_with(3)
        self.assertEqual(self.fetch.call_count, 2)
        self.assertAlmostEqual(self.limiter.next_start, 104.1)

    def test_retry_after_date_and_invalid_header(self):
        with patch.object(site.time, "time", return_value=1800000000):
            self.assertEqual(site.retry_after_seconds(formatdate(1800000004, usegmt=True)), 4)
            self.assertEqual(site.retry_after_seconds("invalid"), 0)

    def test_no_early_retry_or_stuck_queue_when_cooldown_exceeds_deadline(self):
        self.fetch.side_effect = [error(429, "60"), self.fetch.return_value]
        self.assertEqual(self.lookup(format="web").status_code, 502)
        self.assertEqual(self.lookup(format="siri").text,
                         "I couldn't get flight data right now. Please try again.")
        self.fetch.assert_called_once()
        self.assertFalse(self.limiter.interactive)
        self.assertFalse(self.limiter.busy)
        self.limiter.next_start = 0
        self.assertEqual(self.lookup(format="web").status_code, 200)

    def test_siri_recovers_once_and_repeated_429_keeps_error_contracts(self):
        self.fetch.side_effect = [error(429), self.fetch.return_value]
        self.assertIn("United flight 123", self.lookup(format="siri").text)
        self.assertEqual(self.fetch.call_count, 2)
        for output in ("siri", "web", "text"):
            self.now += 3
            self.fetch.reset_mock()
            self.fetch.side_effect = [error(429), error(429)]
            response = self.lookup(format=output)
            self.assertEqual(self.fetch.call_count, 2)
            if output == "siri":
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.text, "I couldn't get flight data right now. Please try again.")
            else:
                self.assertEqual(response.status_code, 502)

    def test_non_429_failures_release_slot_without_retry(self):
        for failure in (site.requests.Timeout(), error(503)):
            self.now += 3
            self.fetch.reset_mock()
            self.fetch.side_effect = [failure, self.fetch.return_value]
            self.assertEqual(self.lookup(format="web").status_code, 502)
            self.fetch.assert_called_once()
            self.assertEqual(self.lookup(format="web").status_code, 200)
