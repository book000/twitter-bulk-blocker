import json
import os
import tempfile
import unittest

from twitter_blocker.config import ConfigManager, CookieManager


class TempDirTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name

    def write_json(self, name, data):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
        return path


class ConfigManagerTest(TempDirTestCase):
    def load(self, data):
        return ConfigManager(self.write_json("users.json", data)).load_users_data()

    def test_loads_both_formats(self):
        self.assertEqual(
            self.load({"format": "screen_name", "users": ["alice", "bob"]}),
            (["alice", "bob"], "screen_name"),
        )
        self.assertEqual(
            self.load({"format": "user_id", "users": ["1", "2"]}),
            (["1", "2"], "user_id"),
        )

    def test_rejects_an_unknown_format(self):
        with self.assertRaises(ValueError) as raised:
            self.load({"format": "email", "users": ["a"]})

        self.assertEqual(
            str(raised.exception), "不正なformat値: 'email'。有効値: user_id または screen_name"
        )

    def test_rejects_an_empty_users_list(self):
        with self.assertRaises(ValueError) as raised:
            self.load({"format": "user_id", "users": []})

        self.assertEqual(str(raised.exception), "users リストが空です")

    def test_rejects_a_bare_list(self):
        with self.assertRaises(ValueError):
            self.load(["alice"])


class CookieManagerTest(TempDirTestCase):
    def test_keeps_only_twitter_domain_cookies(self):
        path = self.write_json(
            "cookies.json",
            [
                {"domain": ".x.com", "name": "ct0", "value": "csrf"},
                {"domain": "twitter.com", "name": "auth_token", "value": "token"},
                {"domain": ".example.com", "name": "other", "value": "ignored"},
            ],
        )

        self.assertEqual(
            CookieManager(path).load_cookies(), {"ct0": "csrf", "auth_token": "token"}
        )

    def test_a_missing_file_is_reported_with_its_path(self):
        path = os.path.join(self.dir, "missing.json")

        with self.assertRaises(FileNotFoundError) as raised:
            CookieManager(path).load_cookies()

        self.assertEqual(str(raised.exception), f"Cookieファイルが見つかりません: {path}")

    def test_a_changed_file_is_picked_up_after_the_cache_is_cleared(self):
        path = self.write_json(
            "cookies.json", [{"domain": ".x.com", "name": "twid", "value": "u%3D111"}]
        )
        manager = CookieManager(path)
        self.assertEqual(manager.load_cookies(), {"twid": "u%3D111"})

        self.write_json(
            "cookies.json", [{"domain": ".x.com", "name": "twid", "value": "u%3D222"}]
        )
        manager.clear_cache()

        self.assertEqual(manager.load_cookies(), {"twid": "u%3D222"})


if __name__ == "__main__":
    unittest.main()
