import json
import unittest
from collections import deque
from email.message import Message
from urllib.error import HTTPError

from schema import NdrPage, Shipment, TmsProtocolError
from tms_client import (
    RateLimitWaitTimeout,
    SlidingWindowRateLimiter,
    TmsApiError,
    TmsClient,
)


def sample_ndr(awb="TEST-AWB"):
    return {
        "ndr_id": "NDR-1",
        "awb": awb,
        "brand": "Example",
        "reason_code": "CUSTOMER_NOT_REACHABLE",
        "courier_remark": "No answer",
        "attempt_no": 1,
        "attempted_at": "2026-12-22T10:00:00Z",
        "payment_mode": "COD",
        "cod_amount": 499,
        "customer": {
            "name": "Private Name",
            "phone": "9000000000",
            "preferred_language": None,
        },
        "address": {"line1": "Private Address", "city": "Pune", "pincode": "411001"},
        "items": [{"sku": "SKU-1", "name": "Item", "qty": 1}],
    }


def sample_page(data, page=1, per_page=50, total=1, next_page=None):
    return {
        "data": data,
        "page": page,
        "per_page": per_page,
        "total": total,
        "next_page": next_page,
    }


class FakeResponse:
    def __init__(self, payload, status=200, headers=None):
        self.status = status
        self.headers = headers or {}
        self._body = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False


class ResponseQueue:
    def __init__(self, responses):
        self.responses = deque(responses)
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append((request, timeout))
        response = self.responses.popleft()
        if isinstance(response, Exception):
            raise response
        return response


class TmsClientTests(unittest.TestCase):
    def make_client(self, opener, **kwargs):
        defaults = {
            "base_url": "https://tms.example",
            "api_key": "test-key",
            "limiter": SlidingWindowRateLimiter(100, 1),
            "opener": opener,
            "sleeper": lambda _: None,
            "jitter": lambda low, high: low,
        }
        defaults.update(kwargs)
        return TmsClient(**defaults)

    def test_parses_observed_ndr_page_and_masks_customer_repr(self):
        page = NdrPage.from_dict(sample_page([sample_ndr()]))

        self.assertEqual(page.data[0].customer.phone, "9000000000")
        self.assertEqual(page.next_page, None)
        self.assertNotIn("9000000000", repr(page.data[0]))
        self.assertNotIn("Private Address", repr(page.data[0]))

    def test_shipment_schema_parses_timeline_and_optional_next_attempt(self):
        shipment = Shipment.from_dict(
            {
                "awb": "TEST-AWB",
                "brand": "Example",
                "status": "ndr",
                "payment_mode": "COD",
                "cod_amount": 499,
                "address": {
                    "line1": "Private Address",
                    "city": "Pune",
                    "pincode": "411001",
                },
                "next_attempt": None,
                "opted_out": False,
                "timeline": [{"at": "now", "event": "ndr", "detail": "created"}],
            }
        )

        self.assertIsNone(shipment.next_attempt)
        self.assertEqual(shipment.timeline[0].event, "ndr")

    def test_iter_ndrs_follows_server_next_page(self):
        opener = ResponseQueue(
            [
                FakeResponse(
                    sample_page([sample_ndr("A")], page=1, next_page=2)
                ),
                FakeResponse(
                    sample_page([sample_ndr("B")], page=2, next_page=None)
                ),
            ]
        )
        client = self.make_client(opener)

        events = list(client.iter_ndrs(per_page=1))

        self.assertEqual([event.awb for event in events], ["A", "B"])
        self.assertIn("page=2", opener.requests[1][0].full_url)

    def test_retry_reuses_idempotency_key_and_honors_retry_after(self):
        headers = Message()
        headers["Retry-After"] = "0"
        opener = ResponseQueue(
            [
                HTTPError(
                    "https://tms.example/v1/shipments/A/reattempt",
                    429,
                    "rate limited",
                    headers,
                    None,
                ),
                FakeResponse({"awb": "A", "status": "reattempt_scheduled"}),
            ]
        )
        client = self.make_client(opener)

        result = client.schedule_reattempt(
            "A", "2026-12-23", "morning", "test", "stable-action-key"
        )

        self.assertEqual(result.status, "reattempt_scheduled")
        self.assertEqual(
            opener.requests[0][0].get_header("Idempotency-key"),
            "stable-action-key",
        )
        self.assertEqual(
            opener.requests[1][0].get_header("Idempotency-key"),
            "stable-action-key",
        )

    def test_server_error_retry_reuses_idempotency_key(self):
        opener = ResponseQueue(
            [
                HTTPError(
                    "https://tms.example/v1/shipments/A/reattempt",
                    500,
                    "server error",
                    Message(),
                    None,
                ),
                FakeResponse({"awb": "A", "status": "reattempt_scheduled"}),
            ]
        )
        client = self.make_client(opener)

        result = client.schedule_reattempt(
            "A", "2026-12-23", "morning", "test", "stable-action-key"
        )

        self.assertEqual(result.status, "reattempt_scheduled")
        self.assertEqual(len(opener.requests), 2)
        self.assertEqual(
            opener.requests[0][0].get_header("Idempotency-key"),
            opener.requests[1][0].get_header("Idempotency-key"),
        )

    def test_client_rate_limit_wait_exhaustion_is_structured(self):
        limiter = SlidingWindowRateLimiter(max_requests=1, window_seconds=60)
        limiter.acquire(max_wait_seconds=0)
        with self.assertRaises(RateLimitWaitTimeout) as raised:
            limiter.acquire(max_wait_seconds=0)
        self.assertGreater(raised.exception.retry_after_seconds, 0)

    def test_non_retryable_tms_error_is_not_retried(self):
        opener = ResponseQueue(
            [
                HTTPError(
                    "https://tms.example/v1/ndr",
                    401,
                    "unauthorized",
                    Message(),
                    None,
                )
            ]
        )
        client = self.make_client(opener)

        with self.assertRaises(TmsApiError) as raised:
            client.list_ndrs()
        self.assertFalse(raised.exception.retryable)
        self.assertEqual(len(opener.requests), 1)

    def test_pagination_loop_is_rejected(self):
        opener = ResponseQueue(
            [
                FakeResponse(sample_page([sample_ndr()], page=1, next_page=1)),
            ]
        )
        client = self.make_client(opener)

        with self.assertRaises(TmsProtocolError):
            list(client.iter_ndrs())


if __name__ == "__main__":
    unittest.main()
