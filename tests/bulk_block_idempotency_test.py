import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest import mock

from twitter_blocker.manager import BulkBlockManager

USERS = ["alice", "bob", "carol"]


def lookup_result(screen_name):
    return {
        "id": f"id-{screen_name}",
        "screen_name": screen_name,
        "name": screen_name.title(),
        "following": False,
        "followed_by": False,
        "blocking": False,
    }


class BulkBlockIdempotencyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_file = os.path.join(tmp.name, "block_history.db")
        users_file = os.path.join(tmp.name, "users.json")
        cookies_file = os.path.join(tmp.name, "cookies.json")
        with open(users_file, "w", encoding="utf-8") as f:
            json.dump({"format": "screen_name", "users": USERS}, f)
        with open(cookies_file, "w", encoding="utf-8") as f:
            json.dump([], f)
        self.manager = BulkBlockManager(
            cookies_file=cookies_file,
            users_file=users_file,
            db_file=self.db_file,
            cache_dir=os.path.join(tmp.name, "cache"),
        )
        self.manager.api = mock.Mock()
        self.manager.api.debug_mode = False
        self.manager.api.get_users_info_by_screen_names.side_effect = (
            lambda names, batch_size: {name: lookup_result(name) for name in names}
        )
        self.manager.api.block_user.return_value = {"success": True, "status_code": 200}
        patcher = mock.patch("twitter_blocker.manager.time.sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def blocked_rows(self):
        with closing(sqlite3.connect(self.db_file)) as conn:
            return conn.execute(
                "SELECT screen_name FROM block_history WHERE status = 'blocked' ORDER BY screen_name"
            ).fetchall()

    def test_a_second_run_blocks_nobody_again(self):
        self.manager.process_bulk_block(delay=0)
        self.assertEqual(self.manager.api.block_user.call_count, len(USERS))

        self.manager.process_bulk_block(delay=0)

        self.assertEqual(self.manager.api.block_user.call_count, len(USERS))
        self.assertEqual(self.blocked_rows(), [(name,) for name in USERS])


if __name__ == "__main__":
    unittest.main()
