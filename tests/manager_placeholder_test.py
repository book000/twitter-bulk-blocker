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
    return {"blocked": 0, "skipped": 0, "errors": 0}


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

    def seed_placeholder(self, retry_count=0):
        self.manager.database.record_block_result(
            None, "123", None, False, 404, LOOKUP_FAILED, None, retry_count
        )


class ProcessBatchTest(ManagerTestCase):
    def process(self, identifier, user_format):
        session_id = self.manager.database.start_session(1)
        if user_format == "user_id":
            self.manager._process_users_batch(
                [identifier], user_format, new_stats(), 0, 50, session_id
            )
        else:
            self.manager._process_screen_names_batch(
                [identifier], user_format, new_stats(), 0, 50, session_id
            )

    def test_user_id_lookup_failure_is_recorded_with_the_placeholder_name(self):
        self.manager.api.get_users_info_batch.return_value = {"123": None}

        self.process("123", "user_id")

        self.assertEqual(self.rows(), [("123", "123", "failed", 404, 0)])

    def test_user_id_processing_error_is_recorded_and_not_raised(self):
        self.manager.api.get_users_info_batch.side_effect = RuntimeError("boom")

        self.process("123", "user_id")

        self.assertEqual(self.rows(), [("123", "123", "failed", 0, 0)])

    def test_screen_name_lookup_failure_keeps_the_screen_name_and_no_user_id(self):
        self.manager.api.get_users_info_by_screen_names.return_value = {"alice": None}

        self.process("alice", "screen_name")

        self.assertEqual(self.rows(), [("alice", None, "failed", 404, 0)])


class ProcessRetryUserTest(ManagerTestCase):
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


class ProcessRetryNullUserIdTest(ManagerTestCase):
    def seed_null_id(self):
        self.manager.database.record_block_result(
            "alice", None, None, False, 404, LOOKUP_FAILED, None, 0
        )

    def retry_until(self, times):
        for retry_count in range(times):
            self.retry("alice", None, retry_count)

    def test_repeated_lookup_failures_keep_one_row_and_count_each_retry(self):
        self.seed_null_id()
        self.manager.api.get_user_info.return_value = None

        self.retry_until(3)

        self.assertEqual(self.rows(), [("alice", None, "failed", 404, 3)])

    def test_processing_error_replaces_the_null_row_with_the_counted_retry(self):
        self.seed_null_id()
        self.manager.api.get_user_info.side_effect = RuntimeError("boom")

        self.retry_until(1)

        self.assertEqual(self.rows(), [("alice", None, "failed", 0, 1)])

    def test_lookup_supplying_an_id_replaces_the_null_row(self):
        self.seed_null_id()
        self.manager.api.get_user_info.return_value = already_blocking_user(
            "123", "alice"
        )

        self.retry("alice", None, 0)

        self.assertEqual(self.rows(), [("alice", "123", "blocked", 200, 0)])


if __name__ == "__main__":
    unittest.main()
