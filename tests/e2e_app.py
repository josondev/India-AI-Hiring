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
    ):
        return f"Live test response with prior context. {approved_reply}"


app = create_app(
    eval_enabled=False,
    demo_enabled=True,
    llm_phraser=E2ePhraser(),
)
