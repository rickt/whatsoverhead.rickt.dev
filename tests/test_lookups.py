"""Check the interactive limits with simulated time and provider responses."""
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

from test_shortcuts import EMPTY, MESSAGE, ShortcutTest, site


class LiveLookupTest(ShortcutTest):
    def test_share_only_exact_snapshot_until_expiry(self):
        self.assertEqual(self.lookup().text, MESSAGE + "\n")
        self.now = 2.49
        self.assertEqual(self.lookup(format="web").json()["flight"], "ABC123")
        self.assertEqual(self.lookup(max_alt=100).text, EMPTY)
        self.fetch.assert_called_once()
        self.lookup(lat=.00001)
        self.lookup(lon=-.00001)
        self.lookup(dist=6)
        self.assertEqual(self.fetch.call_count, 4)
        self.now = 2.5
        self.snapshot.return_value = {"aircraft": []}
        self.assertEqual(self.lookup().text, EMPTY)
        self.assertEqual(self.lookup().text, EMPTY)
        self.assertEqual(self.fetch.call_count, 5)

    def test_cached_data_can_age_out_early(self):
        self.snapshot.return_value["now"] = 1000
        with patch("time.time", return_value=1014):
            self.assertEqual(self.lookup(mode="heard").status_code, 200)
        self.snapshot.return_value = {"aircraft": [], "now": 1016}
        with patch("time.time", return_value=1016):
            self.assertEqual(self.lookup(format="siri").text, site.heard.SMART_NO_MATCH)
        self.assertEqual(self.fetch.call_count, 2)

    def test_identical_requests_share_inflight_fetch_even_on_failure(self):
        for fail in (False, True):
            self.now += 3
            started, joined = Event(), Event()

            class ObservedFuture(Future):
                def result(self, timeout=None):
                    joined.set()
                    return super().result(timeout)

            def fetch(url, timeout):
                started.set()
                self.assertTrue(joined.wait(3))
                if fail:
                    raise site.requests.Timeout()
                return self.fetch.return_value

            self.fetch.reset_mock()
            self.fetch.side_effect = fetch
            with patch("lookups.Future", ObservedFuture), ThreadPoolExecutor(2) as pool:
                first = pool.submit(self.lookup, format="web", mode="heard")
                self.assertTrue(started.wait(3))
                second = pool.submit(self.lookup, format="siri", max_alt=10000)
                web, siri = first.result(timeout=5), second.result(timeout=5)
            self.fetch.assert_called_once()
            self.assertEqual(siri.status_code, 200)
            if fail:
                self.assertEqual(web.status_code, 502)
                self.assertIn("couldn't get flight data", siri.text)
                self.fetch.side_effect = None
                self.assertIn("United", self.lookup(format="siri").text)
                self.assertEqual(self.fetch.call_count, 2)
            else:
                self.assertEqual(web.json()["flight"], "UAL123")
                self.assertIn("ABC123", siri.text)

    def test_rolling_limit_preserves_spoken_and_non_lookup_endpoints(self):
        self.assertEqual(self.lookup().headers["cache-control"], "no-store")
        self.now = 4
        for _ in range(19):
            self.assertEqual(self.lookup(format="web").status_code, 200)
        self.now = 59.1
        for params in ({}, {"format": "text"}, {"format": "siri"}, {"mode": "heard"}):
            response = self.lookup(**params)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.headers["content-type"].startswith("text/plain"))
            self.assertEqual(response.headers["retry-after"], "1")
            self.assertIn("wait 1 second", response.text)
        for output in ("web", "json"):
            response = self.lookup(format=output, lat=1)
            self.assertEqual(response.status_code, 429)
            self.assertEqual(response.headers["retry-after"], "1")
        for path in ("/health", "/healthz", "/airports"):
            self.assertEqual(self.client.get(path).status_code, 200)
        with patch.object(site, "DEV", "True"), patch.object(site, "dev_airport_document", return_value={}):
            self.assertEqual(self.client.get("/cached?code=lax").status_code, 200)
            self.assertEqual(self.client.post("/poll").status_code, 404)
        self.assertEqual(self.fetch.call_count, 2)
        self.now = 60
        self.assertEqual(self.lookup().text, MESSAGE + "\n")
        self.assertEqual(self.lookup(format="web").headers["retry-after"], "4")

    def test_cloud_run_uses_peer_and_ignores_caller_supplied_prefix(self):
        with patch.dict(site.os.environ, K_SERVICE="whatsoverhead-dev"):
            def search(chain):
                return self.client.get("/nearest_plane?lat=0&lon=0&format=web",
                                       headers={"X-Forwarded-For": chain})
            for _ in range(20):
                self.assertEqual(search("192.0.2.1, 2001:db8::1").status_code, 200)
            self.assertEqual(search("192.0.2.2, 2001:db8:0::1").status_code, 429)
            self.assertEqual(search("192.0.2.1, 2001:db8::2").status_code, 200)
            self.fetch.assert_called_once()
