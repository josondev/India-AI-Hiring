import unittest

from integrations import poll_open_ndrs
from schema import Address, Customer, NdrEvent, NdrPage
from workflow import WorkflowStore


def ndr(ndr_id):
    return NdrEvent(
        ndr_id=ndr_id,
        awb="AWB-" + ndr_id,
        brand="Example",
        reason_code="CUSTOMER_NOT_REACHABLE",
        courier_remark="delivery attempt failed",
        attempt_no=1,
        attempted_at="2026-12-22T09:00:00Z",
        payment_mode="COD",
        cod_amount=100,
        customer=Customer("Sample Customer", "9000000000", "en"),
        address=Address("Road", "Pune", "411001"),
        items=(),
    )


class FakeTmsClient:
    def __init__(self):
        self.pages = {
            1: NdrPage((ndr("one"),), 1, 50, 2, 2),
            2: NdrPage((ndr("two"),), 2, 50, 2, 3),
            3: NdrPage((ndr("two"),), 3, 50, 2, None),
        }
        self.calls = []

    def list_ndrs(self, *, status, page, per_page):
        self.calls.append((status, page, per_page))
        return self.pages[page]

    def check_pincode(self, pincode):
        raise AssertionError("NDR polling must not perform writes or pincode checks")


class NdrPollingTests(unittest.TestCase):
    def test_latest_page_and_rotating_backfill_are_deduplicated(self):
        store = WorkflowStore("sqlite://")
        client = FakeTmsClient()
        try:
            first = poll_open_ndrs(
                store,
                client,
                tms_key_ciphertext="encrypted-key",
            )
            second = poll_open_ndrs(
                store,
                client,
                tms_key_ciphertext="encrypted-key",
            )

            self.assertEqual(first.pages_read, 2)
            self.assertEqual(first.unique_events, 2)
            self.assertEqual(first.conversations_started, 2)
            self.assertEqual(first.next_backfill_page, 3)
            self.assertEqual(second.conversations_started, 0)
            self.assertEqual(store.get_ndr_backfill_page(), 2)
        finally:
            store.close()

    def test_invalid_page_size_is_rejected(self):
        store = WorkflowStore("sqlite://")
        try:
            with self.assertRaises(ValueError):
                poll_open_ndrs(
                    store,
                    FakeTmsClient(),
                    tms_key_ciphertext="encrypted-key",
                    per_page=51,
                )
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()
