import unittest

from twitter_blocker.retry import RetryManager


class ShouldRetryTest(unittest.TestCase):
    def setUp(self):
        self.retry_manager = RetryManager()

    def check(self, user_status, status_code, error_message, retry_count, expected):
        self.assertEqual(
            self.retry_manager.should_retry(
                user_status, status_code, error_message, retry_count
            ),
            expected,
        )

    def test_permanent_user_states_are_never_retried(self):
        for user_status in ("suspended", "not_found", "deactivated"):
            with self.subTest(user_status=user_status):
                self.check(user_status, None, "", 0, (False, "permanent_failure"))

    def test_unavailable_user_is_retried(self):
        self.check("unavailable", None, "", 0, (True, "temporary_failure"))

    def test_rate_limit_and_server_errors_are_retried(self):
        self.check("active", 429, "x", 0, (True, "status_code_429"))
        self.check("active", 503, "x", 0, (True, "status_code_503"))

    def test_other_client_errors_are_not_retried(self):
        self.check("active", 404, "x", 0, (False, "no_retry_condition_met"))

    def test_the_retry_limit_wins_over_everything_else(self):
        self.check("active", 500, "x", 10, (False, "max_retries_exceeded"))
        self.check("unavailable", None, "", 10, (False, "max_retries_exceeded"))

    def test_the_lookup_failure_message_is_retried(self):
        self.check(
            "active", 404, "ユーザー情報取得失敗", 0, (True, "japanese_error_message")
        )

    def test_a_response_without_status_is_a_transient_failure_unless_marked_permanent(self):
        self.check("active", None, "connection reset", 0, (True, "null_status_retry"))
        self.check(
            "active", None, "gone (permanent)", 0, (False, "no_retry_condition_met")
        )


if __name__ == "__main__":
    unittest.main()
