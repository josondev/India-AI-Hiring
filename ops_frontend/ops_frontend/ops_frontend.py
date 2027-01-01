from __future__ import annotations

import hmac
import os
from typing import Any
from urllib.parse import urlsplit

import httpx
import reflex as rx


def _api_url() -> str:
    value = os.environ.get("DELLIVERY_API_URL", "").rstrip("/")
    parsed = urlsplit(value)
    if not parsed.hostname or (
        parsed.scheme != "https"
        and not (
            parsed.scheme == "http"
            and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        )
    ):
        raise RuntimeError("The operations API URL is not configured.")
    return value


def _ops_credentials() -> tuple[str, str]:
    username = os.environ.get("OPS_USERNAME", "")
    password = os.environ.get("OPS_PASSWORD", "")
    if not username or not password:
        raise RuntimeError("Operations authentication is not configured.")
    return username, password


class OpsState(rx.State):
    authenticated: bool = False
    error: str = ""
    username: str = ""
    metrics: list[dict[str, str]] = []
    conversations: list[dict[str, str]] = []
    messages: list[dict[str, str]] = []
    timeline: list[dict[str, str]] = []
    selected_id: str = ""
    selected_awb: str = ""
    selected_brand: str = ""
    selected_status: str = ""
    selected_requires_human: bool = False
    selected_opted_out: bool = False
    search: str = ""
    status_filter: str = ""
    language_filter: str = ""
    human_filter: str = ""
    reply_text: str = ""
    customer_link: str = ""

    async def _request(
        self, method: str, path: str, **kwargs: Any
    ) -> dict[str, Any]:
        try:
            credentials = _ops_credentials()
            async with httpx.AsyncClient(
                base_url=_api_url(),
                auth=credentials,
                timeout=httpx.Timeout(120.0, connect=10.0),
            ) as client:
                response = await client.request(method, path, **kwargs)
            if response.status_code == 401:
                self.authenticated = False
                raise PermissionError("Operations sign-in expired. Please sign in again.")
            if response.status_code == 409:
                try:
                    detail = response.json().get("detail")
                except ValueError:
                    detail = None
                if isinstance(detail, str):
                    raise RuntimeError(detail)
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                raise ValueError("The operations API returned an invalid response.")
            return payload
        except httpx.TimeoutException:
            raise RuntimeError("The operations API is warming up — please retry in a moment.") from None
        except httpx.HTTPStatusError as error:
            raise RuntimeError(
                f"The operations API request failed ({error.response.status_code})."
            ) from None
        except httpx.RequestError:
            raise RuntimeError("The operations API is unavailable; please retry.") from None

    @rx.event
    async def login(self, form_data: dict[str, str]):
        try:
            expected_username, expected_password = _ops_credentials()
        except RuntimeError as error:
            self.error = str(error)
            return
        supplied_username = form_data.get("username", "")
        supplied_password = form_data.get("password", "")
        username_matches = hmac.compare_digest(supplied_username, expected_username)
        password_matches = hmac.compare_digest(supplied_password, expected_password)
        if not (username_matches and password_matches):
            self.error = "Invalid operations credentials."
            return
        self.username = supplied_username
        self.authenticated = True
        self.error = ""
        await self.load_dashboard()

    @rx.event
    def logout(self):
        self.authenticated = False
        self.username = ""
        self.metrics = []
        self.conversations = []
        self.messages = []
        self.timeline = []
        self.selected_id = ""
        self.selected_requires_human = False
        self.selected_opted_out = False
        self.customer_link = ""
        self.reply_text = ""
        self.error = ""

    @rx.event
    def set_status_filter(self, value: str):
        self.status_filter = value

    @rx.event
    def set_language_filter(self, value: str):
        self.language_filter = value

    @rx.event
    def set_human_filter(self, value: str):
        self.human_filter = value

    @rx.event
    def set_search(self, value: str):
        self.search = value

    @rx.event
    def set_reply_text(self, value: str):
        self.reply_text = value

    @rx.event
    async def load_dashboard(self):
        if not self.authenticated:
            return
        try:
            metrics, rows = await self._request("GET", "/ops/metrics"), await self._request(
                "GET",
                "/ops/conversations",
                params={
                    key: value
                    for key, value in {
                        "status": self.status_filter,
                        "language": self.language_filter,
                        "requires_human": self.human_filter,
                        "search": self.search,
                        "limit": 200,
                    }.items()
                    if value != ""
                },
            )
            metric_labels = (
                ("total_conversations", "Total conversations"),
                ("chat_links_issued", "Chat links issued"),
                ("customer_replied", "Customer replies"),
                ("resolved", "Resolved (TMS write)"),
                ("median_minutes_to_tms_write", "Median resolve minutes"),
                ("contacted", "Contacted"),
                ("rescued", "Rescued"),
            )
            self.metrics = [
                {
                    "label": label,
                    "value": str(metrics.get(key) if metrics.get(key) is not None else "Not measured"),
                }
                for key, label in metric_labels
            ]
            self.conversations = [
                {
                    "id": str(item["id"]),
                    "awb": str(item["awb"]),
                    "brand": str(item["brand"]),
                    "status": str(item["status"]),
                    "language": str(item["language"]),
                    "requires_human": str(bool(item["requires_human"])),
                }
                for item in rows.get("conversations", [])
            ]
            self.error = ""
        except (PermissionError, RuntimeError, ValueError, KeyError) as error:
            self.error = str(error)

    @rx.event
    async def select_conversation(self, conversation_id: str):
        if not self.authenticated:
            return
        try:
            data = await self._request(
                "GET", f"/ops/conversations/{conversation_id}"
            )
            conversation = data["conversation"]
            self.selected_id = conversation_id
            self.selected_awb = str(conversation["awb"])
            self.selected_brand = str(conversation["brand"])
            self.selected_status = str(conversation["status"])
            self.selected_requires_human = bool(conversation["requires_human"])
            self.selected_opted_out = bool(conversation["opted_out"])
            self.messages = [
                {
                    "direction": str(item["direction"]),
                    "text": str(item["text"]),
                    "created_at": str(item["created_at"]),
                }
                for item in data.get("messages", [])
            ]
            self.timeline = [
                {
                    "event": str(item["event"]),
                    "details": str(item["details"]),
                    "created_at": str(item["created_at"]),
                }
                for item in data.get("timeline", [])
            ]
            self.customer_link = ""
            self.error = ""
        except (PermissionError, RuntimeError, ValueError, KeyError) as error:
            self.error = str(error)

    @rx.event
    async def take_over(self):
        if not self.authenticated or not self.selected_id:
            return
        try:
            await self._request(
                "POST", f"/ops/conversations/{self.selected_id}/takeover"
            )
            await self.select_conversation(self.selected_id)
            await self.load_dashboard()
        except (PermissionError, RuntimeError, ValueError) as error:
            self.error = str(error)

    @rx.event
    async def create_customer_link(self):
        if not self.authenticated or not self.selected_id:
            return
        try:
            result = await self._request(
                "POST", f"/ops/conversations/{self.selected_id}/customer-link"
            )
            self.customer_link = str(result["url"])
            self.error = ""
        except (PermissionError, RuntimeError, ValueError, KeyError) as error:
            self.error = str(error)

    @rx.event
    async def send_ops_message(self):
        if not self.authenticated or not self.selected_id or not self.reply_text.strip():
            return
        try:
            await self._request(
                "POST",
                f"/ops/conversations/{self.selected_id}/messages",
                json={"text": self.reply_text.strip()},
            )
            self.reply_text = ""
            await self.select_conversation(self.selected_id)
        except (PermissionError, RuntimeError, ValueError) as error:
            self.error = str(error)


def metric_card(item: rx.Var[dict[str, str]]) -> rx.Component:
    return rx.card(
        rx.text(item["label"], color="gray"),
        rx.heading(item["value"], size="5"),
        width="100%",
    )


def conversation_row(item: rx.Var[dict[str, str]]) -> rx.Component:
    return rx.box(
        rx.flex(
            rx.text(
                item["awb"],
                weight="bold",
                size="3",
                line_height="1.4",
                overflow_wrap="anywhere",
                width="100%",
            ),
            rx.flex(
                rx.text(item["brand"], size="2", color="gray"),
                rx.badge(item["status"], variant="soft", size="1"),
                rx.badge(item["language"], variant="outline", size="1"),
                rx.cond(
                    item["requires_human"] == "True",
                    rx.badge("Needs ops", color_scheme="orange", size="1"),
                    rx.fragment(),
                ),
                wrap="wrap",
                gap="2",
                align="center",
                width="100%",
            ),
            direction="column",
            gap="0.5rem",
            align="stretch",
            width="100%",
        ),
        on_click=OpsState.select_conversation(item["id"]),
        width="100%",
        min_height="5rem",
        padding="0.75rem 1rem",
        border_radius="var(--radius-2)",
        border="1px solid var(--gray-a5)",
        background="var(--gray-a2)",
        cursor="pointer",
        display="flex",
        flex_direction="column",
        justify_content="center",
        _hover={"background": "var(--gray-a4)"},
    )


def message_row(item: rx.Var[dict[str, str]]) -> rx.Component:
    return rx.card(
        rx.text(item["direction"], weight="bold"),
        rx.text(item["text"], white_space="pre-wrap"),
        rx.text(item["created_at"], size="1", color="gray"),
        width="100%",
    )


def timeline_row(item: rx.Var[dict[str, str]]) -> rx.Component:
    return rx.text(
        item["created_at"] + " · " + item["event"] + " · " + item["details"],
        size="2",
    )


def login_view() -> rx.Component:
    return rx.center(
        rx.card(
            rx.form(
                rx.vstack(
                    rx.heading("Dellivery Ops", size="7"),
                    rx.text("Sign in to manage delivery conversations."),
                    rx.link(
                        "Try the interactive demo — no signup required",
                        href=_api_url() + "/demo",
                        is_external=True,
                    ),
                    rx.input(
                        name="username",
                        placeholder="Username",
                        auto_complete="username",
                        required=True,
                        width="100%",
                    ),
                    rx.input(
                        name="password",
                        placeholder="Password",
                        type="password",
                        auto_complete="current-password",
                        required=True,
                        width="100%",
                    ),
                    rx.button("Sign in", type="submit", width="100%"),
                    rx.text(OpsState.error, color="red"),
                    width="100%",
                    spacing="4",
                ),
                on_submit=OpsState.login,
                reset_on_submit=True,
                width="100%",
            ),
            width="min(100%, 28rem)",
        ),
        min_height="100vh",
        padding="1.5rem",
    )


def detail_view() -> rx.Component:
    return rx.vstack(
        rx.heading(OpsState.selected_awb + " · " + OpsState.selected_brand, size="5"),
        rx.text("Status: " + OpsState.selected_status),
        rx.hstack(
            rx.button("Take over", on_click=OpsState.take_over),
            rx.button("Create customer chat link", on_click=OpsState.create_customer_link),
            rx.button("Refresh", on_click=OpsState.select_conversation(OpsState.selected_id)),
            wrap="wrap",
        ),
        rx.cond(
            OpsState.customer_link != "",
            rx.link("Open customer chat link", href=OpsState.customer_link, is_external=True),
            rx.fragment(),
        ),
        rx.heading("Messages", size="4"),
        rx.foreach(OpsState.messages, message_row),
        rx.cond(
            OpsState.selected_opted_out,
            rx.callout("This customer has opted out. Do not send further messages.", color="orange"),
            rx.cond(
                OpsState.selected_requires_human,
                rx.hstack(
                    rx.input(
                        value=OpsState.reply_text,
                        on_change=OpsState.set_reply_text,
                        placeholder="Operator message",
                        max_length=4000,
                        width="100%",
                    ),
                    rx.button("Send", on_click=OpsState.send_ops_message),
                    width="100%",
                ),
                rx.callout(
                    "Take over this conversation before sending an operator message.",
                    color="blue",
                ),
            ),
        ),
        rx.heading("Timeline", size="4"),
        rx.foreach(OpsState.timeline, timeline_row),
        align="stretch",
        width="100%",
    )


def dashboard_view() -> rx.Component:
    return rx.container(
        rx.vstack(
            rx.hstack(
                rx.heading("Dellivery operations", size="7"),
                rx.spacer(),
                rx.link(
                    "Try public demo",
                    href=_api_url() + "/demo",
                    is_external=True,
                ),
                rx.button("Refresh", on_click=OpsState.load_dashboard),
                rx.button("Sign out", on_click=OpsState.logout, variant="soft"),
                width="100%",
            ),
            rx.text(OpsState.error, color="red"),
            rx.grid(
                rx.foreach(OpsState.metrics, metric_card),
                columns=rx.breakpoints(initial="2", md="4"),
                spacing="3",
                width="100%",
            ),
            rx.hstack(
                rx.input(
                    value=OpsState.status_filter,
                    on_change=OpsState.set_status_filter,
                    placeholder="Status filter",
                ),
                rx.input(
                    value=OpsState.language_filter,
                    on_change=OpsState.set_language_filter,
                    placeholder="Language filter",
                ),
                rx.input(
                    value=OpsState.human_filter,
                    on_change=OpsState.set_human_filter,
                    placeholder="Needs human: true/false",
                ),
                rx.input(
                    value=OpsState.search,
                    on_change=OpsState.set_search,
                    placeholder="AWB or brand",
                ),
                rx.button("Apply filters", on_click=OpsState.load_dashboard),
                wrap="wrap",
                width="100%",
            ),
            rx.grid(
                rx.card(
                    rx.heading("Shipments", size="4"),
                    rx.vstack(
                        rx.foreach(OpsState.conversations, conversation_row),
                        align="stretch",
                        max_height="65vh",
                        overflow_y="auto",
                        width="100%",
                    ),
                ),
                rx.card(
                    rx.cond(
                        OpsState.selected_id != "",
                        detail_view(),
                        rx.text("Select a shipment to review its conversation and timeline."),
                    ),
                    width="100%",
                ),
                columns=rx.breakpoints(initial="1", lg="2"),
                spacing="4",
                width="100%",
            ),
            align="stretch",
            spacing="4",
            width="100%",
        ),
        size="4",
        padding_y="2rem",
    )


def index() -> rx.Component:
    return rx.fragment(
        rx.el.link(
            rel="preconnect",
            href="https://fonts.googleapis.com",
        ),
        rx.el.link(
            rel="preconnect",
            href="https://fonts.gstatic.com",
            crossorigin="",
        ),
        rx.el.link(
            rel="stylesheet",
            href="https://fonts.googleapis.com/css2?family=Noto+Sans:wght@400;700&family=Noto+Sans+Devanagari:wght@400;700&family=Noto+Sans+Tamil:wght@400;700&display=swap",
        ),
        rx.el.style(
            """
            body, .reflex-app, [class*="rt-"] {
                font-family: 'Noto Sans', 'Noto Sans Devanagari', 'Noto Sans Tamil', sans-serif !important;
            }
            """
        ),
        rx.cond(OpsState.authenticated, dashboard_view(), login_view()),
    )


app = rx.App()
app.add_page(index, title="Dellivery Ops")
