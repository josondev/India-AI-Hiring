"""Evaluation API routes; disabled unless ENABLE_EVAL_ENDPOINTS is enabled."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import hmac
import secrets
import threading
import time
from typing import Callable

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.encoders import jsonable_encoder
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.exceptions import RequestValidationError
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field, SecretStr

from chat_security import ChatTokenSigner
from credential_protection import TmsKeyProtector
from demo import DemoRuntime
from llm_phraser import LiveReplyUnavailable, LlmPhraser
from outbox import OutboxWorker
from rate_limiter import DatabaseSlidingWindowRateLimiter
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
from web_pages import (
    CUSTOMER_CHAT_HTML,
    DEMO_CHAT_HTML,
    DEMO_CONSOLE_HTML,
    OPS_CONSOLE_HTML,
)


_ops_basic = HTTPBasic(auto_error=False)
logger = logging.getLogger(__name__)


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


TmsClientFactory = Callable[[str], TmsClient]
WorkerFactory = Callable[[WorkflowStore, TmsClient], OutboxWorker]


def _eval_enabled() -> bool:
    return os.environ.get("ENABLE_EVAL_ENDPOINTS", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def _demo_enabled() -> bool:
    return os.environ.get("ENABLE_DEMO_MODE", "").strip().lower() in {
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


def _ops_user(
    credentials: HTTPBasicCredentials | None = Depends(_ops_basic),
) -> str:
    username = os.environ.get("OPS_USERNAME")
    password = os.environ.get("OPS_PASSWORD")
    if not username or not password or len(password) < 24:
        raise HTTPException(
            status_code=503,
            detail="Operations authentication is not configured",
        )
    if credentials is None or not (
        hmac.compare_digest(credentials.username, username)
        and hmac.compare_digest(credentials.password, password)
    ):
        raise HTTPException(
            status_code=401,
            detail="Operations authentication required",
            headers={"WWW-Authenticate": "Basic"},
        )
    return username


def create_app(
    *,
    eval_enabled: bool | None = None,
    store: WorkflowStore | None = None,
    client_factory: TmsClientFactory | None = None,
    key_protector: TmsKeyProtector | None = None,
    worker_factory: WorkerFactory | None = None,
    llm_phraser: LlmPhraser | None = None,
    demo_enabled: bool | None = None,
) -> FastAPI:
    enabled = _eval_enabled() if eval_enabled is None else eval_enabled
    workflow_store = store
    owns_workflow_store = store is None
    tms_base_url = os.environ.get(
        "TMS_API_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net"
    )
    make_tms_client = client_factory or (
        lambda api_key: TmsClient(
            tms_base_url,
            api_key,
            limiter=DatabaseSlidingWindowRateLimiter(
                get_workflow_store().engine, api_key
            ),
        )
    )
    make_worker = worker_factory or (
        lambda workflow_db, client: OutboxWorker(workflow_db, client)
    )
    # Resolve LLM phraser: use the injected one (tests can pass None explicitly
    # to stay deterministic), otherwise auto-detect from environment.
    phraser: LlmPhraser | None = llm_phraser if llm_phraser is not None else LlmPhraser.from_environment()
    protector = key_protector
    if enabled and protector is None:
        protector = TmsKeyProtector.from_environment()

    app = FastAPI(title="Dellivery NDR Rescue", docs_url=None, redoc_url=None)
    app.state.workflow_store = workflow_store
    app.state.eval_enabled = enabled
    workflow_store_lock = threading.Lock()

    def get_workflow_store() -> WorkflowStore:
        nonlocal workflow_store
        if workflow_store is None:
            with workflow_store_lock:
                if workflow_store is None:
                    workflow_store = WorkflowStore()
                    app.state.workflow_store = workflow_store
        resolved_store = workflow_store
        if resolved_store is None:
            raise RuntimeError("The workflow store failed to initialize.")
        return resolved_store

    demo_mode_enabled = (
        _demo_enabled() if demo_enabled is None else demo_enabled
    )
    demo_sessions: dict[str, tuple[DemoRuntime, float]] = {}
    demo_sessions_lock = threading.RLock()
    app.state.demo_sessions = demo_sessions

    @app.get("/healthz")
    def health():
        return {"status": "ok"}

    def get_demo_session(
        request: Request,
        *,
        create_if_missing: bool = False,
    ) -> tuple[DemoRuntime, str, bool]:
        if not demo_mode_enabled:
            raise HTTPException(status_code=404, detail="Demo is not enabled")
        session_id = request.cookies.get("demo_session")
        now = time.monotonic()
        with demo_sessions_lock:
            expired = [
                key
                for key, (_runtime, last_access) in demo_sessions.items()
                if now - last_access > 1800
            ]
            for key in expired:
                demo_sessions.pop(key)[0].close()

            if session_id in demo_sessions:
                runtime, _ = demo_sessions[session_id]
                demo_sessions[session_id] = (runtime, now)
                return runtime, session_id, False
            if not create_if_missing:
                raise HTTPException(
                    status_code=401,
                    detail="Demo session expired. Reload the demo to start a new one.",
                )

            if len(demo_sessions) >= 100:
                oldest_id = min(
                    demo_sessions,
                    key=lambda key: demo_sessions[key][1],
                )
                demo_sessions.pop(oldest_id)[0].close()

            session_id = secrets.token_urlsafe(32)
            runtime = DemoRuntime(llm_phraser=phraser)
            demo_sessions[session_id] = (runtime, now)
            return runtime, session_id, True

    @app.on_event("shutdown")
    def close_demo_sessions() -> None:
        with demo_sessions_lock:
            for runtime, _last_access in demo_sessions.values():
                runtime.close()
            demo_sessions.clear()
        if owns_workflow_store and workflow_store is not None:
            workflow_store.close()

    if demo_mode_enabled:
        @app.get("/demo", response_class=HTMLResponse)
        def demo_console(request: Request):
            _runtime, session_id, new_session = get_demo_session(
                request,
                create_if_missing=True,
            )
            response = HTMLResponse(
                DEMO_CONSOLE_HTML,
                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
            )
            if new_session:
                response.set_cookie(
                    "demo_session",
                    session_id,
                    max_age=1800,
                    httponly=True,
                    secure=request.url.scheme == "https",
                    samesite="lax",
                    path="/",
                )
            return response

        @app.get("/demo/chat/{conversation_id}", response_class=HTMLResponse)
        def demo_customer_chat(request: Request, conversation_id: str):
            demo_runtime, _session_id, _new_session = get_demo_session(request)
            try:
                demo_runtime.get_conversation(conversation_id)
            except KeyError as error:
                raise HTTPException(
                    status_code=404, detail="Demo conversation not found"
                ) from error
            return HTMLResponse(
                DEMO_CHAT_HTML,
                headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
            )

        @app.get("/api/demo/conversations")
        def demo_conversations(request: Request):
            demo_runtime, _session_id, _new_session = get_demo_session(request)
            return {"conversations": demo_runtime.list_conversations()}

        @app.get("/api/demo/conversations/{conversation_id}")
        def demo_conversation(request: Request, conversation_id: str):
            demo_runtime, _session_id, _new_session = get_demo_session(request)
            try:
                return demo_runtime.get_conversation(conversation_id)
            except KeyError as error:
                raise HTTPException(
                    status_code=404, detail="Demo conversation not found"
                ) from error

        @app.post("/api/demo/conversations/{conversation_id}/messages")
        def demo_customer_message(
            request: Request,
            conversation_id: str, body: EvalMessageRequest
        ):
            demo_runtime, _session_id, _new_session = get_demo_session(request)
            try:
                messages = demo_runtime.handle_message(conversation_id, body.text)
            except KeyError as error:
                raise HTTPException(
                    status_code=404, detail="Demo conversation not found"
                ) from error
            except LiveReplyUnavailable as error:
                action_completed = error.action_completed
                return JSONResponse(
                    status_code=503,
                    content={
                        "error": "live_ai_unavailable",
                        "message": (
                            str(error)
                            if action_completed
                            else (
                                "Live AI replies are temporarily unavailable. "
                                "No canned response was sent; please try again shortly."
                            )
                        ),
                        "retryable": True,
                        "action_completed": action_completed,
                    },
                    headers={"Retry-After": "5"},
                )
            except RuntimeError as error:
                raise HTTPException(status_code=409, detail=str(error)) from error
            return {"messages": messages}

        @app.post(
            "/api/demo/conversations/{conversation_id}/messages/stream"
        )
        async def demo_customer_message_stream(
            request: Request,
            conversation_id: str,
            body: EvalMessageRequest,
        ):
            demo_runtime, _session_id, _new_session = get_demo_session(request)
            try:
                demo_runtime.get_conversation(conversation_id)
            except KeyError as error:
                raise HTTPException(
                    status_code=404, detail="Demo conversation not found"
                ) from error

            loop = asyncio.get_running_loop()
            events: asyncio.Queue[dict[str, object]] = asyncio.Queue()

            def emit(event: dict[str, object]) -> None:
                loop.call_soon_threadsafe(events.put_nowait, event)

            def stream_callback(event_type: str, text: str) -> None:
                emit({"type": event_type, "text": text})

            async def process_message() -> None:
                try:
                    messages = await asyncio.to_thread(
                        demo_runtime.handle_message,
                        conversation_id,
                        body.text,
                        stream_callback=stream_callback,
                    )
                    emit({"type": "complete", "messages": messages})
                except LiveReplyUnavailable as error:
                    emit(
                        {
                            "type": "error",
                            "message": str(error),
                            "action_completed": error.action_completed,
                            "retryable": True,
                        }
                    )
                except RuntimeError as error:
                    emit(
                        {
                            "type": "error",
                            "message": str(error),
                            "action_completed": False,
                            "retryable": True,
                        }
                    )
                except Exception as error:
                    logger.exception(
                        "Demo message stream failed (%s)", type(error).__name__
                    )
                    emit(
                        {
                            "type": "error",
                            "message": "The demo could not complete this message. Please try again.",
                            "action_completed": False,
                            "retryable": True,
                        }
                    )
                finally:
                    emit({"type": "end"})

            async def stream_events():
                yield (
                    "data: "
                    + json.dumps(
                        {"type": "customer", "text": body.text},
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    + "\n\n"
                )
                processing = asyncio.create_task(process_message())
                while True:
                    event = await events.get()
                    yield (
                        "data: "
                        + json.dumps(
                            jsonable_encoder(event),
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )
                        + "\n\n"
                    )
                    if event["type"] == "end":
                        await processing
                        break

            return StreamingResponse(
                stream_events(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache, no-transform",
                    "X-Accel-Buffering": "no",
                },
            )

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

    if enabled and protector is None:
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
        store = get_workflow_store()
        agent = ConversationAgent(store, client, llm_phraser=phraser)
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
        store = get_workflow_store()
        try:
            conversation = store.get_conversation(conversation_id)
        except KeyError as error:
            raise HTTPException(
                status_code=404,
                detail={"error": "conversation_not_found"},
            ) from error
        tms_key = _get_tms_key(conversation, protector)
        client = make_tms_client(tms_key)
        agent = ConversationAgent(store, client, llm_phraser=phraser)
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
                result = make_worker(store, client).process_next(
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

    def get_chat_signer() -> ChatTokenSigner:
        try:
            return ChatTokenSigner.from_environment()
        except RuntimeError as error:
            raise HTTPException(
                status_code=503,
                detail={"error": "customer_chat_not_configured"},
            ) from error

    def get_chat_conversation(request: Request) -> tuple[str, ConversationRecord]:
        authorization = request.headers.get("authorization", "")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(
                status_code=401,
                detail={"error": "customer_chat_token_required"},
                headers={"WWW-Authenticate": "Bearer"},
            )
        store = get_workflow_store()
        try:
            conversation_id = get_chat_signer().verify(token)
        except ValueError as error:
            raise HTTPException(
                status_code=401,
                detail={"error": "customer_chat_token_invalid_or_expired"},
            ) from error
        try:
            conversation = store.get_conversation(conversation_id)
        except KeyError as error:
            raise HTTPException(
                status_code=404,
                detail={"error": "conversation_not_found"},
            ) from error
        return conversation_id, conversation

    def process_customer_turn(
        conversation_id: str, conversation: ConversationRecord, text: str
    ) -> JSONResponse | EvalMessagesResponse:
        store = get_workflow_store()
        if protector is None:
            key = os.environ.get("TMS_KEY_ENCRYPTION_KEY")
            if not key:
                raise HTTPException(
                    status_code=503,
                    detail={"error": "tms_credential_protection_not_configured"},
                )
            active_protector = TmsKeyProtector(key)
        else:
            active_protector = protector
        tms_key = _get_tms_key(conversation, active_protector)
        client = make_tms_client(tms_key)
        agent = ConversationAgent(store, client, llm_phraser=phraser)
        try:
            turn = agent.handle_message(conversation_id, text)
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
                result = make_worker(store, client).process_next(
                    conversation_id=conversation_id
                )
            except TmsClientError as error:
                return _tms_error_response(error)
            if result is None or result.status == "pending":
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
            messages=[EvalMessage(text=message) for message in messages]
        )

    @app.get("/chat", response_class=HTMLResponse)
    def customer_chat_page():
        return HTMLResponse(
            CUSTOMER_CHAT_HTML,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    @app.get("/api/customer/conversation")
    def customer_conversation(request: Request):
        _, conversation = get_chat_conversation(request)
        return {
            "messages": get_workflow_store().messages(conversation.id),
            "opted_out": conversation.opted_out,
        }

    @app.post("/api/customer/messages")
    def customer_message(request: Request, body: EvalMessageRequest):
        conversation_id, conversation = get_chat_conversation(request)
        result = process_customer_turn(conversation_id, conversation, body.text)
        if isinstance(result, JSONResponse):
            return result
        return {"messages": [message.model_dump() for message in result.messages]}

    @app.get("/ops", response_class=HTMLResponse)
    def ops_console(_username: str = Depends(_ops_user)):
        return HTMLResponse(
            OPS_CONSOLE_HTML,
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    @app.get("/ops/metrics")
    def ops_metrics(_username: str = Depends(_ops_user)):
        return get_workflow_store().ops_metrics()

    @app.get("/ops/conversations")
    def ops_conversations(
        status: str | None = None,
        language: str | None = None,
        reason_code: str | None = None,
        requires_human: bool | None = None,
        search: str | None = Query(default=None, max_length=128),
        limit: int = Query(default=100, ge=1, le=200),
        _username: str = Depends(_ops_user),
    ):
        if status and status not in {
            "active",
            "action_pending",
            "resolved",
            "opted_out",
            "closed",
            "human_required",
        }:
            raise HTTPException(status_code=422, detail="Invalid status filter")
        if language and language not in {"en", "hi", "hinglish", "ta"}:
            raise HTTPException(status_code=422, detail="Invalid language filter")
        return {
            "conversations": get_workflow_store().list_ops_conversations(
                status=status,
                language=language,
                reason_code=reason_code,
                requires_human=requires_human,
                search=search,
                limit=limit,
            )
        }

    @app.get("/ops/conversations/{conversation_id}")
    def ops_conversation(
        conversation_id: str, _username: str = Depends(_ops_user)
    ):
        store = get_workflow_store()
        try:
            conversation = store.get_conversation(conversation_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail="Conversation not found") from error
        return {
            "conversation": {
                "id": conversation.id,
                "awb": conversation.awb,
                "brand": conversation.brand,
                "reason_code": conversation.reason_code,
                "language": conversation.language,
                "city": conversation.city,
                "status": conversation.status.value,
                "requires_human": conversation.requires_human,
                "opted_out": conversation.opted_out,
                "created_at": conversation.created_at,
            },
            "messages": store.messages(conversation_id),
            "timeline": store.timeline(conversation_id),
        }

    @app.post("/ops/conversations/{conversation_id}/takeover")
    def ops_takeover(conversation_id: str, _username: str = Depends(_ops_user)):
        try:
            conversation = get_workflow_store().take_over_conversation(conversation_id)
        except KeyError as error:
            raise HTTPException(status_code=404, detail="Conversation not found") from error
        return {
            "conversation_id": conversation.id,
            "status": conversation.status.value,
            "requires_human": conversation.requires_human,
        }

    @app.post("/ops/conversations/{conversation_id}/messages")
    def ops_message(
        conversation_id: str,
        body: EvalMessageRequest,
        _username: str = Depends(_ops_user),
    ):
        try:
            get_workflow_store().add_ops_message(conversation_id, body.text)
        except KeyError as error:
            raise HTTPException(status_code=404, detail="Conversation not found") from error
        except PermissionError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {"status": "message_recorded"}

    @app.post("/ops/conversations/{conversation_id}/customer-link")
    def ops_customer_link(
        conversation_id: str,
        _username: str = Depends(_ops_user),
    ):
        base_url = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
        if not base_url.startswith(("https://", "http://")):
            raise HTTPException(
                status_code=503,
                detail={"error": "public_base_url_not_configured"},
            )
        store = get_workflow_store()
        try:
            signer = get_chat_signer()
            conversation = store.get_conversation(conversation_id)
            if conversation.opted_out:
                raise PermissionError("customer opted out")
            token = signer.issue(conversation_id)
            store.record_chat_link_issued(conversation_id)
        except RuntimeError as error:
            raise HTTPException(
                status_code=503, detail={"error": "customer_chat_not_configured"}
            ) from error
        except KeyError as error:
            raise HTTPException(status_code=404, detail="Conversation not found") from error
        except PermissionError as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        return {
            "url": f"{base_url}/chat#{token}",
            "expires_in_seconds": 7 * 24 * 60 * 60,
        }

    @app.post("/internal/reminders/run")
    def run_reminders(request: Request):
        expected = os.environ.get("REMINDER_WORKER_TOKEN")
        authorization = request.headers.get("authorization", "")
        scheme, _, supplied = authorization.partition(" ")
        if not expected or len(expected) < 32:
            raise HTTPException(
                status_code=503,
                detail={"error": "reminder_worker_not_configured"},
            )
        if (
            scheme.lower() != "bearer"
            or not supplied
            or not hmac.compare_digest(supplied, expected)
        ):
            raise HTTPException(
                status_code=401,
                detail={"error": "reminder_worker_auth_required"},
                headers={"WWW-Authenticate": "Bearer"},
            )
        sent = get_workflow_store().send_due_reminders()
        return {"reminders_queued": sent}

    if not enabled:
        eval_paths = {
            "/api/eval/conversations",
            "/api/eval/conversations/{conversation_id}/messages",
        }
        app.router.routes = [
            route
            for route in app.router.routes
            if getattr(route, "path", None) not in eval_paths
        ]
    return app


app = create_app()
