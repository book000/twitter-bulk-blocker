import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest import mock

from twitter_blocker.database import DatabaseManager
from twitter_blocker.manager import BulkBlockManager
from twitter_blocker.retry import RetryManager

LOOKUP_FAILED = "ユーザー情報取得失敗"


def new_stats():
    return {"processed": 0, "blocked": 0, "skipped": 0, "errors": 0}


def already_blocking_user(user_id, screen_name):
    return {
        "id": user_id,
        "screen_name": screen_name,
        "name": screen_name.title(),
        "following": False,
        "followed_by": False,
        "blocking": True,
    }


class ManagerTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_file = os.path.join(tmp.name, "block_history.db")
        self.manager = object.__new__(BulkBlockManager)
        self.manager.database = DatabaseManager(self.db_file)
        self.manager.api = mock.Mock()
        self.manager.api.debug_mode = False
        self.manager.retry_manager = RetryManager()
        patcher = mock.patch("twitter_blocker.manager.time.sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def rows(self):
        with closing(sqlite3.connect(self.db_file)) as conn:
            return conn.execute(
                "SELECT screen_name, user_id, status, response_code, retry_count "
                "FROM block_history ORDER BY id"
            ).fetchall()

    def seed_placeholder(self, retry_count=0):
        self.manager.database.record_block_result(
            None, "123", None, False, 404, LOOKUP_FAILED, None, retry_count
        )


class ProcessSingleUserTest(ManagerTestCase):
    def process(self, identifier, user_format):
        self.manager._process_single_user(
            identifier, user_format, 1, 1, new_stats(), 0
        )

    def test_user_id_lookup_failure_is_recorded_with_the_placeholder_name(self):
        self.manager.api.get_user_info_by_id.return_value = None

        self.process("123", "user_id")

        self.assertEqual(self.rows(), [("123", "123", "failed", 404, 0)])

    def test_user_id_processing_error_is_recorded_and_not_raised(self):
        self.manager.api.get_user_info_by_id.side_effect = RuntimeError("boom")

        self.process("123", "user_id")

        self.assertEqual(self.rows(), [("123", "123", "failed", 0, 0)])

    def test_screen_name_lookup_failure_keeps_the_screen_name_and_no_user_id(self):
        self.manager.api.get_user_info.return_value = None

        self.process("alice", "screen_name")

        self.assertEqual(self.rows(), [("alice", None, "failed", 404, 0)])


class ProcessRetryUserTest(ManagerTestCase):
    def retry(self, screen_name, user_id, retry_count):
        candidate = {
            "screen_name": screen_name,
            "user_id": user_id,
            "display_name": None,
            "retry_count": retry_count,
            "user_status": None,
            "last_error": LOOKUP_FAILED,
        }
        self.manager._process_retry_user(candidate, 1, 1, new_stats())

    def test_placeholder_candidate_is_looked_up_by_id_and_replaced(self):
        self.seed_placeholder(retry_count=2)
        api = self.manager.api
        api.get_user_info_by_id.return_value = already_blocking_user("123", "alice")

        self.retry("123", "123", 2)

        api.get_user_info_by_id.assert_called_once_with("123")
        api.get_user_info.assert_not_called()
        self.assertEqual(self.rows(), [("alice", "123", "blocked", 200, 0)])

    def test_normal_candidate_is_still_looked_up_by_screen_name(self):
        self.manager.database.record_block_result(
            "alice", "123", None, False, 404, LOOKUP_FAILED, None, 2
        )
        api = self.manager.api
        api.get_user_info.return_value = already_blocking_user("123", "alice")

        self.retry("alice", "123", 2)

        api.get_user_info.assert_called_once_with("alice")
        api.get_user_info_by_id.assert_not_called()

    def test_placeholder_candidate_failing_again_keeps_the_row_and_counts_the_retry(self):
        self.seed_placeholder(retry_count=2)
        self.manager.api.get_user_info_by_id.return_value = None

        self.retry("123", "123", 2)

        self.assertEqual(self.rows(), [("123", "123", "failed", 404, 3)])


if __name__ == "__main__":
    unittest.main()
