"""Offline tests: every HTTP call is faked, no Discogs account needed."""
import contextlib
import io
import json
import os
import tempfile
import unittest
import urllib.error
import warnings
from unittest import mock

import discogs_collection as dc


def release(rid, artist, title):
    return {
        "id": rid,
        "instance_id": rid * 10,
        "folder_id": 1,
        "basic_information": {
            "title": title,
            "year": 2000,
            "artists": [{"name": artist}],
            "formats": [{"name": "Vinyl"}],
        },
    }


def page(releases, pages=1):
    return {"releases": releases, "pagination": {"pages": pages}}


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(code, headers=None):
    return urllib.error.HTTPError("url", code, "error", headers or {}, None)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = {
            "DISCOGS_TOKEN": "test-token",
            "DISCOGS_USERNAME": "tester",
            "DISCOGS_CACHE_FILE": os.path.join(tmp.name, "cache.json"),
        }
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_http(self, *replies):
        """Queue replies: dicts are JSON bodies, exceptions are raised."""
        side_effect = [
            r if isinstance(r, Exception) else FakeResponse(json.dumps(r).encode())
            for r in replies
        ]
        patcher = mock.patch("urllib.request.urlopen", side_effect=side_effect)
        urlopen = patcher.start()
        self.addCleanup(patcher.stop)
        return urlopen


class SearchTests(Base):
    def setUp(self):
        super().setUp()
        self.fake_http(page([
            release(1, "Linkin Park", "Hybrid Theory"),
            release(2, "Björk", "Début"),
            release(3, "Nirvana (2)", "Nevermind"),
            release(4, "Joy Division", "Unknown Pleasures"),
        ]))

    def ids(self, query):
        hits, total = dc.find_in_collection(query)
        self.assertEqual(total, len(hits))
        return [h["id"] for h in hits]

    def test_typo(self):
        self.assertEqual(self.ids("hybrid theorie"), [1])
        self.assertEqual(self.ids("linkin prak"), [1])

    def test_accents_and_case(self):
        self.assertEqual(self.ids("BJORK debut"), [2])

    def test_word_order(self):
        self.assertEqual(self.ids("pleasures joy division"), [4])

    def test_homonym_suffix_is_removed(self):
        self.assertEqual(dc.find_in_collection("nirvana")[0][0]["artist"], "Nirvana")

    def test_no_match(self):
        self.assertEqual(self.ids("abbey road"), [])
        self.assertEqual(self.ids("  ?! "), [])


class ReliabilityTests(Base):
    def test_offline_without_cache_is_an_error(self):
        self.fake_http(urllib.error.URLError("offline"))
        with self.assertRaises(dc.DiscogsError):
            dc.find_in_collection("anything")

    def test_cli_never_says_not_owned_when_it_could_not_check(self):
        self.fake_http(http_error(401))
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = dc._main(["have", "anything"])
        self.assertEqual(code, 1)
        self.assertEqual(out.getvalue(), "")
        self.assertIn("HTTP 401", err.getvalue())

    def test_failure_on_second_page_does_not_return_half_a_collection(self):
        self.fake_http(page([release(1, "A", "B")], pages=2), http_error(500))
        with self.assertRaises(dc.DiscogsError):
            dc.collection_items()

    def test_stale_cache_is_used_with_a_warning(self):
        self.fake_http(page([release(1, "A", "B")]), urllib.error.URLError("offline"))
        dc.collection_items()
        later = dc.time.time() + dc.CACHE_TTL + 1
        with mock.patch.object(dc.time, "time", return_value=later):
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                self.assertEqual(dc.collection_count(), 1)
        self.assertEqual(len(caught), 1)

    def test_cache_is_not_shared_between_users(self):
        urlopen = self.fake_http(page([release(1, "A", "B")]), page([]))
        self.assertEqual(dc.collection_count(), 1)
        os.environ["DISCOGS_USERNAME"] = "someone-else"
        self.assertEqual(dc.collection_count(), 0)
        self.assertEqual(urlopen.call_count, 2)

    def test_rate_limit_is_retried(self):
        self.fake_http(http_error(429, {"Retry-After": "2"}), page([]))
        with mock.patch.object(dc.time, "sleep") as sleep:
            self.assertEqual(dc.collection_count(), 0)
        sleep.assert_called_once_with(2.0)

    def test_unknown_user_points_to_the_username(self):
        self.fake_http(http_error(404))
        with self.assertRaisesRegex(dc.DiscogsError, "DISCOGS_USERNAME"):
            dc.collection_items()

    def test_missing_token(self):
        del os.environ["DISCOGS_TOKEN"]
        with self.assertRaises(dc.DiscogsError):
            dc.search_database("x")


class WriteTests(Base):
    def test_http_methods(self):
        cases = [
            (lambda: dc.add_to_wantlist(5), "PUT", "/users/tester/wants/5"),
            (lambda: dc.remove_from_wantlist(5), "DELETE", "/users/tester/wants/5"),
            (lambda: dc.add_to_collection(5), "POST",
             "/users/tester/collection/folders/1/releases/5"),
            (lambda: dc.remove_from_collection(1, 5, 9), "DELETE",
             "/users/tester/collection/folders/1/releases/5/instances/9"),
        ]
        urlopen = self.fake_http(*[{} for _ in cases])
        for call, method, path in cases:
            call()
            request = urlopen.call_args[0][0]
            self.assertEqual((request.get_method(), request.full_url), (method, dc.API + path))

    def test_adding_a_record_clears_the_cache(self):
        self.fake_http(page([]), {}, page([release(5, "A", "B")]))
        self.assertEqual(dc.collection_count(), 0)
        dc.add_to_collection(5)
        self.assertEqual(dc.collection_count(), 1)


if __name__ == "__main__":
    unittest.main()
