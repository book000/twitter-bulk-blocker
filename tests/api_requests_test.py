import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest import mock

import requests

from twitter_blocker.api import TwitterAPI
from twitter_blocker.database import DatabaseManager
from twitter_blocker.error_analytics import HTTPErrorAnalytics

COOKIES = {"ct0": "csrf", "auth_token": "token", "twid": "u%3D111"}


def response(status_code):
    resp = mock.Mock()
    resp.status_code = status_code
    resp.text = ""
    resp.headers = {}
    resp.json.side_effect = ValueError("not JSON")
    return resp


class ApiTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.cookie_manager = mock.Mock()
        self.cookie_manager.load_cookies.return_value = dict(COOKIES)
        self.api = TwitterAPI(
            self.cookie_manager, cache_dir=os.path.join(self.tmp, "cache")
        )
        for target in ("twitter_blocker.api.time.sleep",):
            patcher = mock.patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)

    def attach_analytics(self):
        db_file = os.path.join(self.tmp, "block_history.db")
        self.api.error_analytics = HTTPErrorAnalytics(DatabaseManager(db_file))
        return db_file

    def hourly_rows(self, db_file):
        with closing(sqlite3.connect(db_file)) as conn:
            return conn.execute(
                "SELECT total_requests, total_errors, error_types_json "
                "FROM hourly_error_stats"
            ).fetchall()


class RequestTimeoutTest(ApiTestCase):
    def test_get_user_info_passes_the_timeout(self):
        with mock.patch(
            "twitter_blocker.api.requests.get", side_effect=requests.Timeout("slow")
        ) as get:
            self.assertIsNone(self.api.get_user_info("alice"))
        self.assertEqual(get.call_args.kwargs["timeout"], (10, 30))

    def test_batch_lookup_passes_the_timeout(self):
        with mock.patch(
            "twitter_blocker.api.requests.get", side_effect=requests.Timeout("slow")
        ) as get:
            self.api.get_users_info_batch(["123"])
        self.assertEqual(get.call_args.kwargs["timeout"], (10, 30))

    def test_block_user_timeout_returns_a_failure_result(self):
        with mock.patch(
            "twitter_blocker.api.requests.post", side_effect=requests.Timeout("slow")
        ) as post:
            result = self.api.block_user("123", "alice")
        self.assertEqual(post.call_args.kwargs["timeout"], (10, 30))
        self.assertFalse(result["success"])
        self.assertEqual(result["status_code"], 0)


class RequestAnalyticsTest(ApiTestCase):
    def test_every_outcome_is_counted(self):
        db_file = self.attach_analytics()
        with mock.patch(
            "twitter_blocker.api.requests.get",
            side_effect=[response(200), response(200), response(403)],
        ):
            for _ in range(3):
                self.api._http_get("https://example.invalid")
        self.assertEqual(
            self.hourly_rows(db_file), [(3, 1, json.dumps({"http_403": 1}))]
        )

    def test_exception_is_counted_by_class_name_and_reraised(self):
        db_file = self.attach_analytics()
        with mock.patch(
            "twitter_blocker.api.requests.post", side_effect=requests.Timeout("slow")
        ):
            with self.assertRaises(requests.Timeout):
                self.api._http_post("https://example.invalid")
        self.assertEqual(
            self.hourly_rows(db_file), [(1, 1, json.dumps({"Timeout": 1}))]
        )

    def test_without_analytics_the_response_is_returned(self):
        resp = response(200)
        with mock.patch("twitter_blocker.api.requests.get", return_value=resp):
            self.assertIs(self.api._http_get("https://example.invalid"), resp)

    def test_a_403_is_counted_once_across_request_and_error_message(self):
        db_file = self.attach_analytics()
        resp = response(403)
        with mock.patch("twitter_blocker.api.requests.get", return_value=resp):
            self.api._http_get("https://example.invalid")
        self.api._get_detailed_error_message(resp, "alice")
        self.assertEqual(
            self.hourly_rows(db_file), [(1, 1, json.dumps({"http_403": 1}))]
        )

    def test_analytics_failure_does_not_break_the_request(self):
        self.api.error_analytics = mock.Mock()
        self.api.error_analytics.update_hourly_stats.side_effect = RuntimeError("db")
        resp = response(200)
        with mock.patch("twitter_blocker.api.requests.get", return_value=resp):
            self.assertIs(self.api._http_get("https://example.invalid"), resp)


class LoginUserIdTest(ApiTestCase):
    def test_follows_the_current_twid(self):
        self.assertEqual(self.api._get_login_user_id(), "111")
        self.cookie_manager.load_cookies.return_value = {"twid": "u%3D222"}
        self.assertEqual(self.api._get_login_user_id(), "222")

    def test_falls_back_to_a_hash_of_personalization_id(self):
        self.cookie_manager.load_cookies.return_value = {"personalization_id": "pid"}
        expected = hashlib.md5(b"pid").hexdigest()[:12]
        self.assertEqual(self.api._get_login_user_id(), expected)

    def test_default_user_when_cookies_cannot_be_loaded_is_not_remembered(self):
        self.cookie_manager.load_cookies.side_effect = FileNotFoundError("gone")
        self.assertEqual(self.api._get_login_user_id(), "default_user")
        self.cookie_manager.load_cookies.side_effect = None
        self.assertEqual(self.api._get_login_user_id(), "111")


if __name__ == "__main__":
    unittest.main()
