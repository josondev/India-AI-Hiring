import time

from api import create_app
from llm_phraser import LlmPhraser


class E2ePhraser(LlmPhraser):
    def __init__(self) -> None:
        super().__init__(api_key="test-only")

    def respond_contextually(
        self,
        approved_reply,
        language,
        *,
        conversation_state,
        reason_code,
        history,
        current_customer_message,
        on_token=None,
    ):
        reply = f"Live test response with prior context. {approved_reply}"
        if on_token is not None:
            for token in ("Live test response", reply[18:42], reply[42:]):
                if token:
                    on_token(token)
                    time.sleep(0.05)
        return reply


app = create_app(
    eval_enabled=False,
    demo_enabled=True,
    llm_phraser=E2ePhraser(),
)
