"""Isolated synthetic conversations for the public interactive demo."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Callable

from llm_phraser import LiveReplyUnavailable
from outbox import OutboxWorker
from schema import Address, Customer, NdrEvent
from workflow import ConversationAgent, WorkflowStore


_DEMO_COMPLETION_POLICY = {
    "en": "The simulated update completed in this demo. No real delivery system was changed.",
    "hi": "इस डेमो में सिम्युलेटेड अपडेट पूरा हुआ। किसी वास्तविक डिलीवरी सिस्टम में बदलाव नहीं किया गया।",
    "hinglish": "Is demo mein simulated update complete ho gaya. Kisi real delivery system mein koi change nahi hua.",
    "ta": "இந்த டெமோவில் உருவகப்படுத்தப்பட்ட புதுப்பிப்பு முடிந்தது. உண்மையான விநியோக அமைப்பில் எந்த மாற்றமும் செய்யப்படவில்லை.",
}


class DemoTmsClient:
    """Pretend TMS that accepts demo writes without making network requests."""

    def check_pincode(self, pincode: str):
        return type(
            "PincodeResult",
            (),
            {"pincode": pincode, "valid": True, "serviceable": True},
        )()

    def schedule_reattempt(self, awb: str, *args: Any):
        return self._write(awb)

    def update_address(self, awb: str, *args: Any):
        return self._write(awb)

    def set_prepaid(self, awb: str, *args: Any):
        return self._write(awb)

    def confirm_rto(self, awb: str, *args: Any):
        return self._write(awb)

    def opt_out(self, awb: str, *args: Any):
        return self._write(awb)

    @staticmethod
    def _write(awb: str):
        return type("WriteResult", (), {"awb": awb, "status": "simulated"})()


class DemoRuntime:
    """Owns an in-memory store and fake TMS that cannot access real shipments."""

    def __init__(self, *, llm_phraser: Any | None) -> None:
        self.store = WorkflowStore("sqlite://")
        self.tms = DemoTmsClient()
        self.llm_phraser = llm_phraser
        self.seed_agent = ConversationAgent(self.store, self.tms)
        self.agent = ConversationAgent(
            self.store,
            self.tms,
            llm_phraser=llm_phraser,
            require_live_llm=True,
        )
        self.worker = OutboxWorker(
            self.store,
            self.tms,
            retry_delay_seconds=0,
            emit_customer_completion_message=False,
        )
        self._seed()

    def _seed(self) -> None:
        samples = (
            ("DEMO-UNREACHABLE-EN", "CUSTOMER_NOT_REACHABLE", "en", "Wakefit"),
            ("DEMO-ADDRESS-HI", "ADDRESS_ISSUE", "hi", "Sample Store"),
            ("DEMO-PREPAID-TA", "COD_NOT_READY", "ta", "Demo Brand"),
            ("DEMO-REFUSAL-HINGLISH", "CUSTOMER_REFUSED", "hinglish", "Demo Shop"),
        )
        attempted_at = datetime.now(timezone.utc).isoformat()
        for ndr_id, reason, language, brand in samples:
            event = NdrEvent(
                ndr_id=ndr_id,
                awb=ndr_id.replace("DEMO-", "DEMO-AWB-"),
                brand=brand,
                reason_code=reason,
                courier_remark="Synthetic sample for product demonstration",
                attempt_no=1,
                attempted_at=attempted_at,
                payment_mode="COD",
                cod_amount=499,
                customer=Customer("Demo Customer", "0000000000", language),
                address=Address("Sample Road", "Pune", "411001"),
                items=(),
            )
            self.seed_agent.start(event)

    def list_conversations(self) -> list[dict[str, Any]]:
        return list(self.store.list_ops_conversations(limit=20))

    def get_conversation(self, conversation_id: str) -> dict[str, Any]:
        conversation = self.store.get_conversation(conversation_id)
        return {
            "conversation": {
                "id": conversation.id,
                "awb": conversation.awb,
                "brand": conversation.brand,
                "reason_code": conversation.reason_code,
                "language": conversation.language,
                "status": conversation.status.value,
                "requires_human": conversation.requires_human,
                "opted_out": conversation.opted_out,
            },
            "messages": self.store.messages(conversation_id),
            "timeline": self.store.timeline(conversation_id),
        }

    def handle_message(
        self,
        conversation_id: str,
        text: str,
        *,
        stream_callback: Callable[[str, str], None] | None = None,
    ) -> list[dict[str, str]]:
        conversation = self.store.get_conversation(conversation_id)
        before = len(self.store.messages(conversation_id))
        agent = self.agent
        if stream_callback is not None:
            agent = ConversationAgent(
                self.store,
                self.tms,
                llm_phraser=self.llm_phraser,
                require_live_llm=True,
                on_llm_stream=stream_callback,
            )
        turn = agent.handle_message(conversation_id, text)
        if turn.retryable:
            raise RuntimeError("Demo conversation changed; please retry.")
        if turn.action_queued:
            result = self.worker.process_next(conversation_id=conversation_id)
            if result is None or result.status != "succeeded":
                raise RuntimeError("The simulated demo action did not complete.")
            if not turn.opted_out:
                try:
                    completion = agent.reply_from_policy(
                        conversation_id,
                        _DEMO_COMPLETION_POLICY[conversation.language],
                    )
                except LiveReplyUnavailable as error:
                    raise LiveReplyUnavailable(
                        "The simulated action completed, but a live AI confirmation "
                        "could not be generated.",
                        action_completed=True,
                    ) from error
                self.store.add_agent_message(conversation_id, completion)
        return list(self.store.messages(conversation_id)[before:])

    def close(self) -> None:
        self.store.close()
