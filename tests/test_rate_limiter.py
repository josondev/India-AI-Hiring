import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from sqlalchemy import column, create_engine, select, table
from sqlalchemy.schema import CreateIndex, CreateTable
from sqlalchemy.pool import NullPool

from tms_client import RateLimitWaitTimeout
from workflow import WorkflowStore, _lock_rows
from rate_limiter import (
    DatabaseSlidingWindowRateLimiter,
    _acquire_sqlserver_lock,
)


class FakeLockResult:
    def __init__(self, status):
        self.status = status

    def scalar_one(self):
        return self.status


class FakeLockConnection:
    def __init__(self, status):
        self.status = status
        self.statement = None
        self.parameters = None

    def execute(self, statement, parameters):
        self.statement = statement
        self.parameters = parameters
        return FakeLockResult(self.status)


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

    def test_sqlserver_application_lock_timeout_is_retryable(self):
        connection = FakeLockConnection(-1)

        with self.assertRaises(RateLimitWaitTimeout) as raised:
            _acquire_sqlserver_lock(connection, "a" * 64, 250)

        self.assertEqual(raised.exception.retry_after_seconds, 0.25)
        self.assertEqual(connection.parameters["resource"], "tms-rate-limit:" + "a" * 64)
        self.assertIn("sp_getapplock", str(connection.statement))
        self.assertEqual(connection.parameters["lock_timeout"], 250)

    def test_sqlserver_application_lock_errors_are_not_silenced(self):
        with self.assertRaisesRegex(RuntimeError, "status -3"):
            _acquire_sqlserver_lock(FakeLockConnection(-3), "a" * 64, 100)

    def test_sqlserver_dialect_keeps_skip_locked_claims_nonblocking(self):
        engine = create_engine(
            "mssql+mssqlpython://user:password@localhost/dellivery"
        )
        try:
            outbox = table("outbox", column("id"))
            statement = _lock_rows(
                select(outbox).limit(1),
                outbox,
                engine.dialect.name,
                skip_locked=True,
            )
            sql = str(statement.compile(dialect=engine.dialect)).upper()
            self.assertIn("UPDLOCK", sql)
            self.assertIn("READPAST", sql)
        finally:
            engine.dispose()

    def test_sqlserver_workflow_engine_does_not_keep_idle_connections_open(self):
        with (
            patch("workflow.MetaData.create_all"),
            patch("workflow.inspect") as inspect_db,
            patch("mssql_python.pooling") as driver_pooling,
        ):
            inspect_db.return_value.get_columns.return_value = [
                {"name": "tms_key_ciphertext"},
                {"name": "reminder_due_at"},
                {"name": "reminder_sent_at"},
            ]
            store = WorkflowStore(
                "mssql+mssqlpython://user:password@localhost/dellivery"
            )
            self.assertGreaterEqual(driver_pooling.call_count, 1)
            self.assertEqual(
                driver_pooling.call_args_list[0].kwargs, {"enabled": False}
            )
        try:
            self.assertIsInstance(store.engine.pool, NullPool)
        finally:
            store.close()

    def test_sqlserver_workflow_schema_compiles(self):
        with (
            patch("workflow.MetaData.create_all"),
            patch("workflow.inspect") as inspect_db,
            patch("mssql_python.pooling"),
        ):
            inspect_db.return_value.get_columns.return_value = [
                {"name": "tms_key_ciphertext"},
                {"name": "reminder_due_at"},
                {"name": "reminder_sent_at"},
            ]
            store = WorkflowStore(
                "mssql+mssqlpython://user:password@localhost/dellivery"
            )
        try:
            for workflow_table in store._metadata.sorted_tables:
                str(
                    CreateTable(workflow_table).compile(
                        dialect=store.engine.dialect
                    )
                )
                for index in workflow_table.indexes:
                    str(CreateIndex(index).compile(dialect=store.engine.dialect))
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
