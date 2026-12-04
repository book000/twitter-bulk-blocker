import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from unittest import mock

from twitter_blocker.database import DatabaseManager


def fetch_rows(db_file):
    with closing(sqlite3.connect(db_file)) as conn:
        return conn.execute(
            "SELECT screen_name, user_id, status, response_code, retry_count "
            "FROM block_history ORDER BY id"
        ).fetchall()


class DatabaseTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db_file = os.path.join(tmp.name, "block_history.db")
        self.db = DatabaseManager(self.db_file)


class DetailedStatsTest(DatabaseTestCase):
    def test_each_unavailable_state_is_counted_under_its_own_key(self):
        for user_id, status in enumerate(
            ("suspended", "not_found", "deactivated", "unavailable"), start=1
        ):
            self.db.record_block_result(
                f"user{user_id}", str(user_id), None, False, 0, f"User {status}", status
            )

        stats = self.db.get_detailed_stats()

        for key in ("suspended", "not_found", "deactivated", "unavailable"):
            with self.subTest(key=key):
                self.assertEqual(stats[key], 1)


class RecordBlockResultTest(DatabaseTestCase):
    def test_missing_screen_name_falls_back_to_user_id(self):
        self.db.record_block_result(None, "123", None, False, 404, "lookup failed")

        self.assertEqual(
            fetch_rows(self.db_file), [("123", "123", "failed", 404, 0)]
        )

    def test_missing_screen_name_and_user_id_raises_and_writes_nothing(self):
        with self.assertRaises(ValueError) as ctx:
            self.db.record_block_result(None, None, None, False, 0, "boom")

        self.assertEqual(
            str(ctx.exception),
            "Cannot record a block result without screen_name or user_id "
            "(screen_name=None, user_id=None)",
        )
        self.assertEqual(fetch_rows(self.db_file), [])

    def test_empty_screen_name_without_user_id_is_still_recorded(self):
        self.db.record_block_result("", None, None, False, 404, "lookup failed")

        self.assertEqual(
            fetch_rows(self.db_file), [("", None, "failed", 404, 0)]
        )

    def test_real_screen_name_is_kept_and_replaces_the_placeholder_row(self):
        self.db.record_block_result("alice", "1", None, True, 200)
        self.assertEqual(
            fetch_rows(self.db_file), [("alice", "1", "blocked", 200, 0)]
        )

        self.db.record_block_result(None, "2", None, False, 404, "lookup failed")
        self.db.record_block_result("bob", "2", None, True, 200)

        self.assertEqual(
            fetch_rows(self.db_file),
            [("alice", "1", "blocked", 200, 0), ("bob", "2", "blocked", 200, 0)],
        )


class NullUserIdReplacementTest(DatabaseTestCase):
    def test_repeated_failures_without_user_id_keep_one_row(self):
        for retry_count in range(3):
            self.db.record_block_result(
                "alice", None, None, False, 404, "lookup failed", None, retry_count
            )

        self.assertEqual(
            fetch_rows(self.db_file), [("alice", None, "failed", 404, 2)]
        )

    def test_failed_row_with_a_user_id_is_kept(self):
        self.db.record_block_result("alice", "1", None, False, 500, "server error")

        self.db.record_block_result("alice", None, None, False, 404, "lookup failed")

        self.assertEqual(
            fetch_rows(self.db_file),
            [("alice", "1", "failed", 500, 0), ("alice", None, "failed", 404, 0)],
        )

    def test_blocked_row_without_user_id_is_kept(self):
        self.db.record_block_result("alice", None, None, True, 200)

        self.db.record_block_result("alice", None, None, False, 404, "lookup failed")

        self.assertEqual(
            fetch_rows(self.db_file),
            [("alice", None, "blocked", 200, 0), ("alice", None, "failed", 404, 0)],
        )

    def test_failed_row_of_another_screen_name_is_kept(self):
        self.db.record_block_result("bob", None, None, False, 404, "lookup failed")

        self.db.record_block_result("alice", None, None, False, 404, "lookup failed")

        self.assertEqual(
            fetch_rows(self.db_file),
            [("bob", None, "failed", 404, 0), ("alice", None, "failed", 404, 0)],
        )


class ConnectionClosingTest(DatabaseTestCase):
    def tracking_connect(self):
        real_connect = sqlite3.connect
        connections = []

        def connect(*args, **kwargs):
            conn = real_connect(*args, **kwargs)
            connections.append(conn)
            return conn

        return connect, connections

    def assert_all_closed(self, connections):
        self.assertTrue(connections, "the method opened no connection")
        for conn in connections:
            with self.assertRaises(sqlite3.ProgrammingError):
                conn.execute("SELECT 1")

    def test_every_method_closes_its_connection(self):
        self.db.record_block_result("alice", "1", None, False, 500, "server error")
        session_id = self.db.start_session(1)
        calls = {
            "is_already_blocked": lambda: self.db.is_already_blocked("alice"),
            "get_blocked_users_count": self.db.get_blocked_users_count,
            "get_blocked_users_set": lambda: self.db.get_blocked_users_set("user_id"),
            "record_block_result": lambda: self.db.record_block_result(
                "bob", "2", None, True, 200
            ),
            "start_session": lambda: self.db.start_session(1),
            "update_session": lambda: self.db.update_session(session_id, 1, 1, 0, 0),
            "complete_session": lambda: self.db.complete_session(session_id),
            "get_retry_candidates": self.db.get_retry_candidates,
            "get_detailed_stats": self.db.get_detailed_stats,
            "get_failure_breakdown": self.db.get_failure_breakdown,
            "get_error_message_samples": self.db.get_error_message_samples,
            "reset_retry_counts": self.db.reset_retry_counts,
            "delete_failed_rows_without_user_id": lambda: (
                self.db.delete_failed_rows_without_user_id("alice")
            ),
            "clear_error_messages": lambda: self.db.clear_error_messages(["alice"]),
            "reset_failed_users": lambda: self.db.reset_failed_users(["alice"]),
            "is_permanent_failure": lambda: self.db.is_permanent_failure("alice"),
            "get_permanent_failure_info": lambda: (
                self.db.get_permanent_failure_info("alice")
            ),
            "get_permanent_failures_batch": lambda: (
                self.db.get_permanent_failures_batch(["alice"], "screen_name")
            ),
            "init_database": self.db.init_database,
        }

        for name, call in calls.items():
            with self.subTest(method=name):
                connect, connections = self.tracking_connect()
                with mock.patch("twitter_blocker.database.sqlite3.connect", connect):
                    call()
                self.assert_all_closed(connections)

    def test_connection_is_closed_and_writes_work_after_a_method_raises(self):
        with closing(sqlite3.connect(self.db_file)) as conn:
            with conn:
                conn.execute(
                    "INSERT INTO block_history "
                    "(screen_name, user_id, status, retry_count, error_message, last_retry_at) "
                    "VALUES ('alice', '1', 'failed', 0, 'ユーザー情報取得失敗', 'not-a-date')"
                )
        connect, connections = self.tracking_connect()

        with mock.patch("twitter_blocker.database.sqlite3.connect", connect):
            with self.assertRaises(ValueError) as ctx:
                self.db.get_retry_candidates()
            self.assert_all_closed(connections)
            DatabaseManager(self.db_file).record_block_result(
                "bob", "2", None, True, 200
            )

        self.assertIsInstance(ctx.exception, ValueError)
        self.assertEqual(
            [row[:2] for row in fetch_rows(self.db_file)],
            [("alice", "1"), ("bob", "2")],
        )


if __name__ == "__main__":
    unittest.main()
