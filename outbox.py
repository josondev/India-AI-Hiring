"""Transactional TMS outbox worker with safe retries and duplicate delivery."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Mapping, Protocol

from tms_client import TmsApiError, TmsClient, TmsClientError
from workflow import OutboxRecord, OutboxResult, WorkflowStore


class ActionWriter(Protocol):
    def schedule_reattempt(self, awb, date, slot, note, idempotency_key): ...
    def update_address(self, awb, line1, landmark, city, pincode, idempotency_key): ...
    def set_prepaid(self, awb, idempotency_key): ...
    def confirm_rto(self, awb, reason, idempotency_key): ...
    def opt_out(self, awb, idempotency_key): ...


@dataclass(frozen=True)
class ServiceBusMessage:
    """Only an outbox ID crosses the queue; action payload stays in Azure SQL."""

    outbox_id: str


class OutboxQueue(Protocol):
    def send(self, message: ServiceBusMessage) -> None: ...


class AzureServiceBusQueue:
    """Azure Service Bus queue adapter authenticated with managed identity."""

    def __init__(
        self,
        fully_qualified_namespace: str,
        queue_name: str,
        *,
        credential: Any | None = None,
    ):
        if not fully_qualified_namespace or not queue_name:
            raise ValueError("Service Bus namespace and queue name are required")
        try:
            from azure.identity import DefaultAzureCredential
            from azure.servicebus import ServiceBusClient
        except ImportError as error:
            raise RuntimeError(
                "Install azure-identity and azure-servicebus to use Service Bus"
            ) from error
        self._credential = credential or DefaultAzureCredential()
        self._client = ServiceBusClient(
            fully_qualified_namespace,
            credential=self._credential,
        )
        self._sender = self._client.get_queue_sender(queue_name=queue_name)

    def send(self, message: ServiceBusMessage) -> None:
        try:
            from azure.servicebus import ServiceBusMessage as AzureMessage
        except ImportError as error:
            raise RuntimeError(
                "Install azure-servicebus to use Service Bus"
            ) from error
        body = json.dumps({"outbox_id": message.outbox_id}, separators=(",", ":"))
        azure_message = AzureMessage(
            body,
            message_id=message.outbox_id,
            content_type="application/json",
        )
        self._sender.send_messages(azure_message)

    def close(self) -> None:
        self._sender.close()
        self._client.close()
        close_credential = getattr(self._credential, "close", None)
        if close_credential:
            close_credential()


class AzureServiceBusConsumer:
    """Receive outbox IDs and complete only after durable processing returns."""

    def __init__(
        self,
        fully_qualified_namespace: str,
        queue_name: str,
        *,
        credential: Any | None = None,
    ):
        if not fully_qualified_namespace or not queue_name:
            raise ValueError("Service Bus namespace and queue name are required")
        try:
            from azure.identity import DefaultAzureCredential
            from azure.servicebus import ServiceBusClient
        except ImportError as error:
            raise RuntimeError(
                "Install azure-identity and azure-servicebus to use Service Bus"
            ) from error
        self._credential = credential or DefaultAzureCredential()
        self._client = ServiceBusClient(
            fully_qualified_namespace,
            credential=self._credential,
        )
        self._queue_name = queue_name

    def receive_and_process(
        self, worker: OutboxWorker, *, max_messages: int = 1
    ) -> int:
        if max_messages < 1:
            raise ValueError("max_messages must be positive")
        with self._client.get_queue_receiver(
            queue_name=self._queue_name,
            max_wait_time=5,
        ) as receiver:
            messages = receiver.receive_messages(
                max_message_count=max_messages,
                max_wait_time=5,
            )
            for message in messages:
                body = b"".join(message.body)
                try:
                    payload = json.loads(body.decode("utf-8"))
                    outbox_id = payload["outbox_id"]
                except (UnicodeDecodeError, json.JSONDecodeError, KeyError, TypeError) as error:
                    receiver.dead_letter_message(
                        message,
                        reason="InvalidOutboxMessage",
                        error_description="Message did not contain an outbox identifier",
                    )
                    continue
                worker.process_message(ServiceBusMessage(outbox_id=str(outbox_id)))
                receiver.complete_message(message)
            return len(messages)

    def close(self) -> None:
        self._client.close()
        close_credential = getattr(self._credential, "close", None)
        if close_credential:
            close_credential()


class OutboxDispatcher:
    """Publish newly committed outbox IDs to a queue such as Azure Service Bus."""

    def __init__(self, store: WorkflowStore, queue: OutboxQueue):
        self.store = store
        self.queue = queue

    def dispatch_pending(self, limit: int = 100) -> int:
        if limit < 1:
            raise ValueError("limit must be positive")
        records = self.store.pending_outbox_ids(limit=limit)
        sent = 0
        for outbox_id in records:
            self.queue.send(ServiceBusMessage(outbox_id=outbox_id))
            sent += 1
        return sent


class OutboxWorker:
    def __init__(
        self,
        store: WorkflowStore,
        tms_client: ActionWriter,
        *,
        max_attempts: int = 4,
        retry_delay_seconds: float = 5.0,
        emit_customer_completion_message: bool = True,
    ):
        if max_attempts < 1 or retry_delay_seconds < 0:
            raise ValueError("invalid outbox retry configuration")
        self.store = store
        self.tms_client = tms_client
        self.max_attempts = max_attempts
        self.retry_delay_seconds = retry_delay_seconds
        self.emit_customer_completion_message = emit_customer_completion_message

    def process_next(
        self, *, conversation_id: str | None = None, outbox_id: str | None = None
    ) -> OutboxResult | None:
        record = self.store.claim_next_outbox(
            conversation_id=conversation_id,
            outbox_id=outbox_id,
        )
        if record is None:
            return None
        try:
            self._write(record)
        except TmsClientError as error:
            retryable = bool(getattr(error, "retryable", False))
            retry_delay_seconds = self.retry_delay_seconds
            if isinstance(error, TmsApiError):
                retryable = error.retryable
                if error.retry_after_seconds is not None:
                    retry_delay_seconds = max(
                        retry_delay_seconds, error.retry_after_seconds
                    )
            return self.store.finish_outbox(
                record,
                succeeded=False,
                retryable=retryable,
                retry_delay_seconds=retry_delay_seconds,
                max_attempts=self.max_attempts,
                error_code=self._error_code(error),
            )
        except (KeyError, TypeError, ValueError):
            return self.store.finish_outbox(
                record,
                succeeded=False,
                retryable=False,
                max_attempts=self.max_attempts,
                error_code="invalid_outbox_action",
            )
        return self.store.finish_outbox(
            record,
            succeeded=True,
            emit_customer_completion_message=self.emit_customer_completion_message,
        )

    def process_message(self, message: ServiceBusMessage) -> OutboxResult | None:
        """Process a queue delivery; duplicate/late IDs are harmless no-ops."""
        return self.process_next(outbox_id=message.outbox_id)

    def _write(self, record: OutboxRecord) -> None:
        payload: Mapping[str, Any] = record.payload
        if record.action_type == "reattempt":
            self.tms_client.schedule_reattempt(
                record.awb,
                str(payload["date"]),
                str(payload["slot"]),
                str(payload.get("note", "")),
                record.idempotency_key,
            )
        elif record.action_type == "address":
            self.tms_client.update_address(
                record.awb,
                str(payload["line1"]),
                str(payload["landmark"]),
                str(payload["city"]),
                str(payload["pincode"]),
                record.idempotency_key,
            )
        elif record.action_type == "prepaid":
            self.tms_client.set_prepaid(record.awb, record.idempotency_key)
        elif record.action_type == "rto":
            self.tms_client.confirm_rto(
                record.awb,
                str(payload["reason"]),
                record.idempotency_key,
            )
        elif record.action_type == "opt_out":
            self.tms_client.opt_out(record.awb, record.idempotency_key)
        else:
            raise ValueError("unsupported outbox action")

    @staticmethod
    def _error_code(error: TmsClientError) -> str:
        if isinstance(error, TmsApiError):
            return f"http_{error.status_code}"
        return type(error).__name__.lower()
