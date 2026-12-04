import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

from twitter_blocker.database import DatabaseManager
from twitter_blocker.stats import show_stats


class ShowStatsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.database = DatabaseManager(os.path.join(tmp.name, "block_history.db"))
        self.manager = mock.Mock()
        self.manager.database = self.database
        self.manager.load_target_users.return_value = [f"user{i}" for i in range(10)]
        self.manager.get_blocked_users_count.return_value = 2
        self.manager.get_remaining_users.return_value = [f"user{i}" for i in range(5)]
        self.manager.get_retry_candidates.return_value = []

    def output(self):
        out = io.StringIO()
        with redirect_stdout(out):
            show_stats(self.manager)
        return out.getvalue().splitlines()

    def test_permanent_failures_count_as_processed(self):
        for user_id, status in enumerate(("suspended", "not_found", "deactivated")):
            self.database.record_block_result(
                f"user{user_id}", str(user_id), None, False, 0,
                f"User {status} (permanent)", status,
            )

        lines = self.output()

        self.assertTrue(any(line.startswith("永続的失敗: 3人") for line in lines), lines)
        self.assertTrue(any(line.startswith("実質完了率: 50.0%") for line in lines), lines)


if __name__ == "__main__":
    unittest.main()
