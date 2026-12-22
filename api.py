"""Evaluation API routes; disabled unless ENABLE_EVAL_ENDPOINTS is enabled."""

from __future__ import annotations

import os
from typing import Callable

from cryptography.fernet import Fernet, InvalidToken
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, SecretStr

from outbox import OutboxWorker
from tms_client import (
    RateLimitWaitTimeout,
    TmsApiError,
    TmsClient,
    TmsClientError,
)
from workflow import (
    ConversationAgent,
    ConversationRecord,
    WorkflowStore,
    action_completion_message,
)


class EvalStartRequest(BaseModel):
    awb: str = Field(min_length=1, max_length=128)
    tms_api_key: SecretStr = Field(min_length=1, max_length=4096)


class EvalMessageRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


class EvalMessage(BaseModel):
    text: str


class EvalStartResponse(BaseModel):
    conversation_id: str
    messages: list[EvalMessage]


class EvalMessagesResponse(BaseModel):
    messages: list[EvalMessage]


class TmsKeyProtector:
    """Encrypt tenant keys in PostgreSQL using an app key sourced from Key Vault."""

    def __init__(self, encryption_key: str):
        try:
            self._fernet = Fernet(encryption_key.encode("ascii"))
        except (ValueError, UnicodeEncodeError) as error:
            raise ValueError("TMS key encryption key is invalid") from error

    @classmethod
    def from_environment(cls) -> TmsKeyProtector:
        key = os.environ.get("TMS_KEY_ENCRYPTION_KEY")
        if not key:
            raise RuntimeError(
                "TMS_KEY_ENCRYPTION_KEY must be configured from Azure Key Vault"
            )
        return cls(key)

    def encrypt(self, secret: str) -> str:
        return self._fernet.encrypt(secret.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except (InvalidToken, UnicodeEncodeError, UnicodeDecodeError) as error:
            raise RuntimeError("Stored TMS credential cannot be decrypted") from error


TmsClientFactory = Callable[[str], TmsClient]
WorkerFactory = Callable[[WorkflowStore, TmsClient], OutboxWorker]


def _eval_enabled() -> bool:
    return os.environ.get("ENABLE_EVAL_ENDPOINTS", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def _tms_error_response(error: TmsClientError) -> JSONResponse:
    if isinstance(error, RateLimitWaitTimeout):
        retry_after = error.retry_after_seconds
        return JSONResponse(
            status_code=503,
            content={
                "error": "tms_rate_limit_wait_exhausted",
                "retryable": True,
                "retry_after_seconds": retry_after,
            },
            headers={"Retry-After": str(max(1, int(retry_after + 0.999)))},
        )
    if isinstance(error, TmsApiError):
        if error.status_code == 404:
            return JSONResponse(
                status_code=404,
                content={"error": "shipment_or_ndr_not_found", "retryable": False},
            )
        retryable = error.retryable
        status_code = 503 if retryable else 502
        retry_after = error.retry_after_seconds
        headers = (
            {"Retry-After": str(max(1, int(retry_after + 0.999)))}
            if retry_after is not None
            else {}
        )
        return JSONResponse(
            status_code=status_code,
            content={
                "error": "tms_unavailable" if retryable else "tms_request_rejected",
                "retryable": retryable,
                "upstream_status": error.status_code,
                **(
                    {"retry_after_seconds": retry_after}
                    if retry_after is not None
                    else {}
                ),
            },
            headers=headers,
        )
    return JSONResponse(
        status_code=503,
        content={"error": "tms_transport_unavailable", "retryable": True},
    )


def _get_tms_key(conversation: ConversationRecord, protector: TmsKeyProtector) -> str:
    if not conversation.tms_key_ciphertext:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "tms_credential_unavailable",
                "retryable": False,
            },
        )
    try:
        return protector.decrypt(conversation.tms_key_ciphertext)
    except RuntimeError as error:
        raise HTTPException(
            status_code=503,
            detail={"error": "tms_credential_unavailable", "retryable": False},
        ) from error


def create_app(
    *,
    eval_enabled: bool | None = None,
    store: WorkflowStore | None = None,
    client_factory: TmsClientFactory | None = None,
    key_protector: TmsKeyProtector | None = None,
    worker_factory: WorkerFactory | None = None,
) -> FastAPI:
    enabled = _eval_enabled() if eval_enabled is None else eval_enabled
    workflow_store = store or WorkflowStore()
    tms_base_url = os.environ.get(
        "TMS_API_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net"
    )
    make_tms_client = client_factory or (
        lambda api_key: TmsClient(tms_base_url, api_key)
    )
    make_worker = worker_factory or (
        lambda workflow_db, client: OutboxWorker(workflow_db, client)
    )
    protector = key_protector
    if enabled and protector is None:
        protector = TmsKeyProtector.from_environment()

    app = FastAPI(title="Dellivery NDR Rescue", docs_url=None, redoc_url=None)
    app.state.workflow_store = workflow_store
    app.state.eval_enabled = enabled

    @app.get("/healthz")
    def health():
        return {"status": "ok"}

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        _request: Request, error: RequestValidationError
    ):
        return JSONResponse(
            status_code=422,
            content={
                "detail": [
                    {
                        "loc": list(item["loc"]),
                        "msg": item["msg"],
                        "type": item["type"],
                    }
                    for item in error.errors()
                ]
            },
        )

    if not enabled:
        return app
    if protector is None:
        raise RuntimeError("TMS key protector is required when evaluation is enabled")

    @app.post(
        "/api/eval/conversations",
        response_model=EvalStartResponse,
    )
    def start_eval_conversation(body: EvalStartRequest):
        tms_api_key = body.tms_api_key.get_secret_value()
        client = make_tms_client(tms_api_key)
        try:
            ndr = client.get_ndr(body.awb)
        except TmsClientError as error:
            return _tms_error_response(error)
        encrypted_key = protector.encrypt(tms_api_key)
        agent = ConversationAgent(workflow_store, client)
        turn = agent.start(ndr, tms_key_ciphertext=encrypted_key)
        return EvalStartResponse(
            conversation_id=turn.conversation_id,
            messages=[EvalMessage(text=text) for text in turn.messages],
        )

    @app.post(
        "/api/eval/conversations/{conversation_id}/messages",
        response_model=EvalMessagesResponse,
    )
    def post_eval_message(conversation_id: str, body: EvalMessageRequest):
        try:
            conversation = workflow_store.get_conversation(conversation_id)
        except KeyError as error:
            raise HTTPException(
                status_code=404,
                detail={"error": "conversation_not_found"},
            ) from error
        tms_key = _get_tms_key(conversation, protector)
        client = make_tms_client(tms_key)
        agent = ConversationAgent(workflow_store, client)
        try:
            turn = agent.handle_message(conversation_id, body.text)
        except TmsClientError as error:
            return _tms_error_response(error)
        if turn.retryable:
            return JSONResponse(
                status_code=409,
                content={
                    "error": "conversation_changed_retry_message",
                    "retryable": True,
                },
            )

        messages = list(turn.messages)
        if turn.action_queued:
            try:
                result = make_worker(workflow_store, client).process_next(
                    conversation_id=conversation_id
                )
            except TmsClientError as error:
                return _tms_error_response(error)
            if result is None:
                return JSONResponse(
                    status_code=503,
                    content={
                        "error": "action_waiting_for_worker",
                        "retryable": True,
                    },
                    headers={"Retry-After": "2"},
                )
            if result.status == "pending":
                return JSONResponse(
                    status_code=503,
                    content={
                        "error": "tms_write_retry_scheduled",
                        "retryable": True,
                    },
                    headers={"Retry-After": "2"},
                )
            if result.status == "failed":
                return JSONResponse(
                    status_code=502,
                    content={
                        "error": "tms_write_failed_ops_handoff",
                        "retryable": False,
                    },
                )
            if result.status == "succeeded" and not turn.opted_out:
                messages.append(action_completion_message(conversation.language))
        return EvalMessagesResponse(
            messages=[EvalMessage(text=text) for text in messages]
        )

    return app


app = create_app()
