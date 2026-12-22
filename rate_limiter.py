"""Database-shared sliding-window limiter for TMS tenant keys."""

from __future__ import annotations

import hashlib
import time
from datetime import datetime, timedelta, timezone
from typing import Callable

from sqlalchemy import (
    Column,
    DateTime,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    delete,
    func,
    insert,
    select,
    text,
)
from sqlalchemy.engine import Engine

from tms_client import RateLimitWaitTimeout


_UTC = timezone.utc
_WINDOW_SECONDS = 60.0
_CALLS = MetaData()
_REQUESTS = Table(
    "tms_rate_limit_requests",
    _CALLS,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("key_hash", String(64), nullable=False),
    Column("requested_at", DateTime(timezone=True), nullable=False),
)
Index("ix_tms_rate_limit_key_time", _REQUESTS.c.key_hash, _REQUESTS.c.requested_at)


def _acquire_sqlserver_lock(connection, key_hash: str, timeout_ms: int) -> None:
    status = int(
        connection.execute(
            text(
                "DECLARE @lock_result int; "
                "EXEC @lock_result = sys.sp_getapplock "
                "@Resource = :resource, "
                "@LockMode = 'Exclusive', "
                "@LockOwner = 'Transaction', "
                "@LockTimeout = :lock_timeout; "
                "SELECT @lock_result;"
            ),
            {
                "resource": f"tms-rate-limit:{key_hash}",
                "lock_timeout": timeout_ms,
            },
        ).scalar_one()
    )
    if status == -1:
        raise RateLimitWaitTimeout(timeout_ms / 1000)
    if status < 0:
        raise RuntimeError(f"SQL Server rate-limit lock failed with status {status}")


class DatabaseSlidingWindowRateLimiter:
    """Share a per-key request budget across API and worker processes."""

    def __init__(
        self,
        engine: Engine,
        api_key: str,
        *,
        max_requests: int = 28,
        window_seconds: float = _WINDOW_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ):
        if not api_key.strip():
            raise ValueError("api_key cannot be empty")
        if max_requests < 1 or window_seconds <= 0:
            raise ValueError("invalid rate-limit configuration")
        self._engine = engine
        self._key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
        self._max_requests = max_requests
        self._window_seconds = window_seconds
        self._monotonic = monotonic
        self._sleeper = sleeper
        _CALLS.create_all(engine)

    def _transaction(self):
        connection = self._engine.connect()
        try:
            if self._engine.dialect.name == "sqlite":
                connection.exec_driver_sql("BEGIN IMMEDIATE")
            else:
                connection.begin()
            return connection
        except Exception:
            connection.close()
            raise

    def acquire(self, max_wait_seconds: float) -> None:
        if max_wait_seconds < 0:
            raise ValueError("max_wait_seconds cannot be negative")
        deadline = self._monotonic() + max_wait_seconds
        while True:
            now = datetime.now(_UTC)
            cutoff = now - timedelta(seconds=self._window_seconds)
            connection = self._transaction()
            wait_seconds = 0.0
            try:
                if self._engine.dialect.name == "mssql":
                    lock_timeout_ms = max(
                        0, int((deadline - self._monotonic()) * 1000)
                    )
                    _acquire_sqlserver_lock(
                        connection, self._key_hash, lock_timeout_ms
                    )
                connection.execute(
                    delete(_REQUESTS).where(
                        _REQUESTS.c.key_hash == self._key_hash,
                        _REQUESTS.c.requested_at <= cutoff,
                    )
                )
                count = int(
                    connection.execute(
                        select(func.count())
                        .select_from(_REQUESTS)
                        .where(_REQUESTS.c.key_hash == self._key_hash)
                    ).scalar_one()
                )
                if count < self._max_requests:
                    connection.execute(
                        insert(_REQUESTS).values(
                            key_hash=self._key_hash,
                            requested_at=now,
                        )
                    )
                    connection.commit()
                    return
                oldest = connection.execute(
                    select(func.min(_REQUESTS.c.requested_at)).where(
                        _REQUESTS.c.key_hash == self._key_hash
                    )
                ).scalar_one()
                if oldest is None:
                    connection.commit()
                    continue
                if oldest.tzinfo is None:
                    oldest = oldest.replace(tzinfo=_UTC)
                wait_seconds = max(
                    0.0,
                    (oldest + timedelta(seconds=self._window_seconds) - now).total_seconds(),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.close()

            remaining = deadline - self._monotonic()
            if wait_seconds > remaining:
                raise RateLimitWaitTimeout(wait_seconds)
            self._sleeper(wait_seconds)
