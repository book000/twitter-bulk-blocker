import argparse
import itertools
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest import mock

from twitter_blocker.__main__ import positive_int
from twitter_blocker.database import DatabaseManager
from twitter_blocker.manager import BulkBlockManager
from twitter_blocker.retry import RetryManager


def user(user_id, screen_name, following=False):
    return {
        "id": user_id,
        "screen_name": screen_name,
        "name": screen_name.title(),
        "following": following,
        "followed_by": False,
        "blocking": False,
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
        self.manager.api.block_user.return_value = {"success": True, "status_code": 200}
        self.manager.retry_manager = RetryManager()
        self.manager.performance_monitor = mock.Mock()
        self.manager.performance_monitor.check_degradation_thresholds.return_value = []
        self.manager.is_already_blocked = mock.Mock(return_value=False)
        self.manager.get_blocked_users_count = mock.Mock(return_value=0)
        self.manager.load_target_users = mock.Mock(return_value=[])
        # Stands in for the wall clock so that the run takes a measurable time.
        patcher = mock.patch("twitter_blocker.manager.time")
        self.time = patcher.start()
        self.time.time.side_effect = itertools.count(100, 5)
        self.addCleanup(patcher.stop)

    def use_users(self, user_format, names):
        self.manager.get_user_format = mock.Mock(return_value=user_format)
        self.manager.get_remaining_users = mock.Mock(return_value=list(names))

    def sessions(self):
        with closing(sqlite3.connect(self.db_file)) as conn:
            return conn.execute(
                "SELECT processed, blocked, skipped, errors FROM process_log"
            ).fetchall()

    def window(self):
        record = self.manager.performance_monitor.record_processing_metrics
        return record.call_args[0][0]


class MaxUsersTest(ManagerTestCase):
    def run_with_cap(self, cap):
        self.use_users("screen_name", ["a", "b", "c"])
        self.manager._process_screen_names_batch = mock.Mock()
        self.manager.process_bulk_block(max_users=cap)
        return self.manager._process_screen_names_batch

    def test_zero_handles_nobody_and_creates_no_session(self):
        batch = self.run_with_cap(0)

        batch.assert_not_called()
        self.assertEqual(self.sessions(), [])

    def test_a_positive_cap_keeps_the_first_users(self):
        batch = self.run_with_cap(2)

        self.assertEqual(batch.call_args[0][0], ["a", "b"])

    def test_none_handles_everyone(self):
        batch = self.run_with_cap(None)

        self.assertEqual(batch.call_args[0][0], ["a", "b", "c"])

    def test_negative_cap_is_rejected_before_any_work(self):
        self.use_users("screen_name", ["a", "b", "c"])
        self.manager._process_screen_names_batch = mock.Mock()

        with self.assertRaises(ValueError) as raised:
            self.manager.process_bulk_block(max_users=-1)

        self.assertEqual(str(raised.exception), "max_users must be >= 0, got -1")
        self.manager.get_remaining_users.assert_not_called()
        self.manager._process_screen_names_batch.assert_not_called()


class MaxRetriesTest(ManagerTestCase):
    def run_with_cap(self, cap):
        self.manager.get_retry_candidates = mock.Mock(
            return_value=[{"screen_name": name} for name in ("a", "b", "c")]
        )
        self.manager._process_retry_user = mock.Mock()
        self.manager.process_retries(max_retries=cap)
        return [call[0][0]["screen_name"] for call in self.manager._process_retry_user.call_args_list]

    def test_zero_retries_nobody(self):
        self.assertEqual(self.run_with_cap(0), [])

    def test_a_positive_cap_keeps_the_first_candidates(self):
        self.assertEqual(self.run_with_cap(2), ["a", "b"])

    def test_none_retries_everyone(self):
        self.assertEqual(self.run_with_cap(None), ["a", "b", "c"])

    def test_negative_cap_is_rejected(self):
        with self.assertRaises(ValueError) as raised:
            self.run_with_cap(-1)

        self.assertEqual(str(raised.exception), "max_retries must be >= 0, got -1")


class CounterTest(ManagerTestCase):
    def test_screen_name_run_counts_handled_users_and_successful_blocks(self):
        self.use_users("screen_name", ["alice", "bob", "carol", "dave"])
        self.manager.api.get_users_info_by_screen_names.return_value = {
            "alice": user("1", "alice"),
            "bob": user("2", "bob", following=True),
            "carol": None,
            "dave": user("4", "dave"),
        }

        self.manager.process_bulk_block(delay=0)

        self.assertEqual(self.sessions(), [(4, 2, 1, 1)])
        metrics = self.window()
        self.assertEqual(metrics["total_processed"], 2)
        self.assertEqual(metrics["total_blocked"], 2)
        self.assertEqual(metrics["total_errors"], 1)
        self.assertEqual(metrics["success_rate"], 2 / 3)

    def test_user_id_run_counts_a_failed_block_as_an_error_only(self):
        self.use_users("user_id", ["1"])
        self.manager.api.get_users_info_batch.return_value = {"1": user("1", "alice")}
        self.manager.api.block_user.return_value = {
            "success": False,
            "status_code": 500,
            "message": "server error",
        }

        self.manager.process_bulk_block(delay=0)

        self.assertEqual(self.sessions(), [(1, 0, 0, 1)])
        metrics = self.window()
        self.assertEqual(metrics["total_processed"], 0)
        self.assertEqual(metrics["total_errors"], 1)

    def test_run_where_everyone_is_skipped_still_records_progress(self):
        self.use_users("screen_name", ["a", "b", "c"])
        self.manager.is_already_blocked.return_value = True

        self.manager.process_bulk_block(delay=0)

        self.assertEqual(self.sessions(), [(3, 0, 3, 0)])
        metrics = self.window()
        self.assertEqual(metrics["total_processed"], 0)
        self.assertEqual(metrics["success_rate"], 0)
        self.assertEqual(metrics["requests_per_second"], 0)


class PositiveIntTest(unittest.TestCase):
    def test_accepts_integers_from_one(self):
        self.assertEqual(positive_int("1"), 1)
        self.assertEqual(positive_int("250"), 250)

    def test_rejects_zero_negative_and_non_numbers(self):
        for value in ("0", "-1", "abc"):
            with self.subTest(value=value):
                with self.assertRaises(argparse.ArgumentTypeError) as raised:
                    positive_int(value)
                self.assertEqual(
                    str(raised.exception),
                    f"--max-users must be an integer >= 1, got {value}",
                )


if __name__ == "__main__":
    unittest.main()
