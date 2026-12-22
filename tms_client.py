"""Rate-limited, retrying client for the Dellivery sandbox TMS."""

from __future__ import annotations

import hashlib
import json
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Iterator, Mapping, Protocol

from schema import (
    NdrEvent,
    NdrPage,
    PincodeServiceability,
    Shipment,
    TmsProtocolError,
    TmsWriteResult,
)


class TmsClientError(RuntimeError):
    """Base error for a failed TMS request; contains no response/customer data."""


class TmsApiError(TmsClientError):
    def __init__(
        self,
        status_code: int,
        *,
        retryable: bool,
        retry_after_seconds: float | None = None,
    ) -> None:
        self.status_code = status_code
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"TMS request failed with HTTP {status_code}")


class TmsTransportError(TmsClientError):
    def __init__(self) -> None:
        self.retryable = True
        super().__init__("TMS transport request failed")


class TmsRetryExhausted(TmsClientError):
    def __init__(self, *, retry_after_seconds: float | None = None) -> None:
        self.retryable = True
        self.retry_after_seconds = retry_after_seconds
        super().__init__("TMS retry budget exhausted")


class RateLimitWaitTimeout(TmsClientError):
    def __init__(self, retry_after_seconds: float) -> None:
        self.retryable = True
        self.retry_after_seconds = retry_after_seconds
        super().__init__("TMS client rate-limit wait budget exhausted")


class RateLimiter(Protocol):
    def acquire(self, max_wait_seconds: float) -> None: ...


class SlidingWindowRateLimiter:
    """Thread-safe per-process sliding-window limiter."""

    def __init__(
        self,
        max_requests: int = 30,
        window_seconds: float = 60.0,
    ) -> None:
        if max_requests < 1 or window_seconds <= 0:
            raise ValueError("Rate-limit window and request count must be positive")
        self._max_requests = max_requests
        self._window_seconds = window_seconds
        self._timestamps: deque[float] = deque()
        self._condition = threading.Condition()

    def acquire(self, max_wait_seconds: float) -> None:
        if max_wait_seconds < 0:
            raise ValueError("max_wait_seconds cannot be negative")
        deadline = time.monotonic() + max_wait_seconds
        with self._condition:
            while True:
                now = time.monotonic()
                while (
                    self._timestamps
                    and now - self._timestamps[0] >= self._window_seconds
                ):
                    self._timestamps.popleft()
                if len(self._timestamps) < self._max_requests:
                    self._timestamps.append(now)
                    self._condition.notify_all()
                    return

                retry_after = self._timestamps[0] + self._window_seconds - now
                remaining = deadline - now
                if retry_after > remaining:
                    raise RateLimitWaitTimeout(max(0.0, retry_after))
                self._condition.wait(timeout=remaining)


class TmsClient:
    _registry_guard = threading.Lock()
    _shared_limiters: dict[tuple[str, str], SlidingWindowRateLimiter] = {}

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout_seconds: float = 8.0,
        max_retries: int = 3,
        max_retry_elapsed_seconds: float = 20.0,
        max_rate_wait_seconds: float = 5.0,
        retry_base_seconds: float = 0.25,
        limiter: RateLimiter | None = None,
        opener: Callable[..., Any] | None = None,
        sleeper: Callable[[float], None] = time.sleep,
        jitter: Callable[[float, float], float] = random.uniform,
    ) -> None:
        if not base_url.startswith(("https://", "http://")):
            raise ValueError("base_url must use HTTP or HTTPS")
        if not api_key.strip():
            raise ValueError("api_key cannot be empty")
        if timeout_seconds <= 0 or max_retries < 0:
            raise ValueError("timeout must be positive and retries non-negative")
        if max_retry_elapsed_seconds < 0 or max_rate_wait_seconds < 0:
            raise ValueError("wait budgets cannot be negative")
        if retry_base_seconds < 0:
            raise ValueError("retry_base_seconds cannot be negative")

        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._timeout_seconds = timeout_seconds
        self._max_retries = max_retries
        self._max_retry_elapsed_seconds = max_retry_elapsed_seconds
        self._max_rate_wait_seconds = max_rate_wait_seconds
        self._retry_base_seconds = retry_base_seconds
        self._opener = opener or urllib.request.urlopen
        self._sleeper = sleeper
        self._jitter = jitter
        self._limiter = limiter or self._shared_limiter(self._base_url, api_key)

    @classmethod
    def _shared_limiter(
        cls, base_url: str, api_key: str
    ) -> SlidingWindowRateLimiter:
        key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
        registry_key = (base_url, key_hash)
        with cls._registry_guard:
            if registry_key not in cls._shared_limiters:
                cls._shared_limiters[registry_key] = SlidingWindowRateLimiter()
            return cls._shared_limiters[registry_key]

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: Mapping[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> Any:
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("path must be an absolute API path")
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Accept": "application/json",
        }
        data = None
        if body is not None:
            data = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode(
                "utf-8"
            )
            headers["Content-Type"] = "application/json"
        if idempotency_key is not None:
            if not idempotency_key.strip():
                raise ValueError("idempotency_key cannot be empty")
            headers["Idempotency-Key"] = idempotency_key

        request = urllib.request.Request(
            self._base_url + path, data=data, headers=headers, method=method
        )
        started = time.monotonic()
        last_retry_after: float | None = None

        for attempt in range(self._max_retries + 1):
            self._limiter.acquire(self._max_rate_wait_seconds)
            try:
                with self._opener(request, timeout=self._timeout_seconds) as response:
                    status = int(response.status)
                    raw = response.read()
                    response_headers = response.headers
            except urllib.error.HTTPError as error:
                status = error.code
                response_headers = error.headers
                error.close()
                if status != 429 and not 500 <= status <= 599:
                    raise TmsApiError(status, retryable=False) from None
                retry_after = self._retry_after(response_headers)
                last_retry_after = retry_after
                if attempt >= self._max_retries:
                    raise TmsApiError(
                        status,
                        retryable=True,
                        retry_after_seconds=retry_after,
                    ) from None
                delay = retry_after
                if delay is None:
                    delay = self._backoff(attempt)
                self._wait_before_retry(started, delay)
                continue
            except (urllib.error.URLError, TimeoutError, OSError):
                if attempt >= self._max_retries:
                    raise TmsTransportError() from None
                self._wait_before_retry(started, self._backoff(attempt))
                continue

            if status == 429 or 500 <= status <= 599:
                retry_after = self._retry_after(response_headers)
                last_retry_after = retry_after
                if attempt >= self._max_retries:
                    raise TmsApiError(
                        status,
                        retryable=True,
                        retry_after_seconds=retry_after,
                    )
                delay = retry_after
                if delay is None:
                    delay = self._backoff(attempt)
                self._wait_before_retry(started, delay)
                continue
            if status < 200 or status >= 300:
                raise TmsApiError(status, retryable=False)

            if not raw:
                return {}
            try:
                return json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as error:
                raise TmsProtocolError("TMS returned invalid JSON") from error

        raise TmsRetryExhausted(retry_after_seconds=last_retry_after)

    def _backoff(self, attempt: int) -> float:
        ceiling = self._retry_base_seconds * (2**attempt)
        return self._jitter(ceiling / 2, ceiling)

    def _wait_before_retry(self, started: float, delay: float) -> None:
        elapsed = time.monotonic() - started
        remaining = self._max_retry_elapsed_seconds - elapsed
        if delay > remaining:
            raise TmsRetryExhausted(retry_after_seconds=delay)
        self._sleeper(delay)

    @staticmethod
    def _retry_after(headers: Any) -> float | None:
        if not headers:
            return None
        value = headers.get("Retry-After")
        if value is None:
            return None
        try:
            seconds = float(value)
            return max(0.0, seconds)
        except (TypeError, ValueError):
            try:
                retry_at = parsedate_to_datetime(str(value))
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                return None

    @staticmethod
    def _segment(value: str, label: str) -> str:
        if not value:
            raise ValueError(f"{label} cannot be empty")
        return urllib.parse.quote(value, safe="")

    def list_ndrs(
        self, status: str = "open", page: int = 1, per_page: int = 50
    ) -> NdrPage:
        if status not in {"open", "closed"}:
            raise ValueError("status must be 'open' or 'closed'")
        if page < 1 or per_page < 1:
            raise ValueError("page and per_page must be positive")
        query = urllib.parse.urlencode(
            {"status": status, "page": page, "per_page": per_page}
        )
        return NdrPage.from_dict(self._request("GET", f"/v1/ndr?{query}"))

    def iter_ndrs(
        self, status: str = "open", per_page: int = 50
    ) -> Iterator[NdrEvent]:
        page = 1
        visited: set[int] = set()
        while True:
            if page in visited:
                raise TmsProtocolError("TMS pagination cursor repeated")
            visited.add(page)
            result = self.list_ndrs(status=status, page=page, per_page=per_page)
            yield from result.data
            if result.next_page is None:
                return
            if result.next_page <= page:
                raise TmsProtocolError("TMS pagination cursor did not advance")
            page = result.next_page

    def get_ndr(self, awb: str) -> NdrEvent:
        query = urllib.parse.urlencode({"awb": awb})
        result = NdrPage.from_dict(self._request("GET", f"/v1/ndr?{query}"))
        matches = [event for event in result.data if event.awb == awb]
        if len(matches) != 1:
            raise TmsProtocolError("TMS NDR lookup did not return exactly one match")
        return matches[0]

    def get_shipment(self, awb: str) -> Shipment:
        path = f"/v1/shipments/{self._segment(awb, 'awb')}"
        return Shipment.from_dict(self._request("GET", path))

    def check_pincode(self, pincode: str) -> PincodeServiceability:
        path = f"/v1/pincodes/{self._segment(pincode, 'pincode')}"
        return PincodeServiceability.from_dict(self._request("GET", path))

    def _write(
        self, awb: str, endpoint: str, body: Mapping[str, Any], key: str
    ) -> TmsWriteResult:
        path = f"/v1/shipments/{self._segment(awb, 'awb')}/{endpoint}"
        response = self._request(
            "POST", path, body=body, idempotency_key=key
        )
        return TmsWriteResult.from_dict(response)

    def schedule_reattempt(
        self,
        awb: str,
        date: str,
        slot: str,
        note: str,
        idempotency_key: str,
    ) -> TmsWriteResult:
        return self._write(
            awb,
            "reattempt",
            {"date": date, "slot": slot, "note": note},
            idempotency_key,
        )

    def update_address(
        self,
        awb: str,
        line1: str,
        landmark: str,
        city: str,
        pincode: str,
        idempotency_key: str,
    ) -> TmsWriteResult:
        return self._write(
            awb,
            "address",
            {
                "line1": line1,
                "landmark": landmark,
                "city": city,
                "pincode": pincode,
            },
            idempotency_key,
        )

    def set_prepaid(self, awb: str, idempotency_key: str) -> TmsWriteResult:
        return self._write(
            awb, "payment-mode", {"mode": "prepaid"}, idempotency_key
        )

    def confirm_rto(
        self, awb: str, reason: str, idempotency_key: str
    ) -> TmsWriteResult:
        return self._write(awb, "rto", {"reason": reason}, idempotency_key)

    def opt_out(self, awb: str, idempotency_key: str) -> TmsWriteResult:
        return self._write(awb, "opt-out", {}, idempotency_key)

    def register_webhook(self, url: str, idempotency_key: str) -> TmsWriteResult:
        if not url.startswith("https://"):
            raise ValueError("webhook URL must use HTTPS")
        response = self._request(
            "POST",
            "/v1/webhooks",
            body={"url": url},
            idempotency_key=idempotency_key,
        )
        return TmsWriteResult.from_dict(response)

    def create_sandbox_ndr(
        self,
        reason_code: str,
        language: str,
        customer_name: str,
        idempotency_key: str,
    ) -> NdrEvent:
        response = self._request(
            "POST",
            "/v1/sandbox/ndr",
            body={
                "reason_code": reason_code,
                "language": language,
                "customer_name": customer_name,
            },
            idempotency_key=idempotency_key,
        )
        return NdrEvent.from_dict(response)
