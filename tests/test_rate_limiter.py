import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from tms_client import RateLimitWaitTimeout
from workflow import WorkflowStore
from rate_limiter import DatabaseSlidingWindowRateLimiter


class SharedRateLimiterTests(unittest.TestCase):
    def test_separate_instances_share_request_budget(self):
        with TemporaryDirectory() as directory:
            database_url = "sqlite:///" + (Path(directory) / "limiter.sqlite3").as_posix()
            first_store = WorkflowStore(database_url)
            second_store = WorkflowStore(database_url)
            try:
                first = DatabaseSlidingWindowRateLimiter(
                    first_store.engine, "tenant-key", max_requests=1
                )
                second = DatabaseSlidingWindowRateLimiter(
                    second_store.engine, "tenant-key", max_requests=1
                )

                first.acquire(max_wait_seconds=0)

                with self.assertRaises(RateLimitWaitTimeout):
                    second.acquire(max_wait_seconds=0)
            finally:
                first_store.close()
                second_store.close()

    def test_rate_budgets_are_isolated_by_tms_key(self):
        store = WorkflowStore("sqlite://")
        try:
            first = DatabaseSlidingWindowRateLimiter(
                store.engine, "tenant-one", max_requests=1
            )
            second = DatabaseSlidingWindowRateLimiter(
                store.engine, "tenant-two", max_requests=1
            )

            first.acquire(max_wait_seconds=0)
            second.acquire(max_wait_seconds=0)
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
