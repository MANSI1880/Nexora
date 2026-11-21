import logging
import os

from langchain_core.prompts import ChatPromptTemplate
from langchain_google_genai import ChatGoogleGenerativeAI
from pydantic import BaseModel, Field

from app.agents.errors import AIUnavailableError, LLM_ERROR

logger = logging.getLogger(__name__)

KNOWN_INTENTS = {
    "vpn_troubleshooting", "password_reset", "account_unlock", "email_issue", "software_access",
    "application_access", "hardware_request", "ticket_creation", "general_it_support", "unknown",
}
# Intents answered from the knowledge base.
RAG_INTENTS = {"vpn_troubleshooting", "password_reset", "email_issue", "general_it_support"}
# Clear requests for a privileged change: an approval ticket is opened, nothing is executed.
PRIVILEGED_ACTION_INTENTS = {"account_unlock", "software_access", "application_access", "hardware_request"}
# The employee explicitly asked for a ticket.
ESCALATION_INTENTS = {"ticket_creation"}

DEFAULT_INTENT_CONFIDENCE_THRESHOLD = 0.7

def intent_confidence_threshold() -> float:
    """The single confidence cut-off: below it, the assistant asks a clarifying question."""
    value = float(os.getenv("INTENT_CONFIDENCE_THRESHOLD", DEFAULT_INTENT_CONFIDENCE_THRESHOLD))
    if not 0.0 < value <= 1.0:
        raise ValueError("INTENT_CONFIDENCE_THRESHOLD must be in (0, 1]")
    return value

class IntentClassification(BaseModel):
    intent: str = Field(
        description="The classified intent of the user request. Must be one of: vpn_troubleshooting, password_reset, account_unlock, email_issue, software_access, application_access, hardware_request, ticket_creation, general_it_support, unknown."
    )
    confidence: float = Field(description="Confidence score between 0.0 and 1.0")

def format_history_for_prompt(history: list | None, max_turns: int = 6) -> str:
    """Formats the most recent dialogue turns for prompt context."""
    if not history:
        return ""
    lines = []
    for msg in history[-max_turns:]:
        msg_type = getattr(msg, "type", "")
        role = "User" if msg_type in ("human", "user") or type(msg).__name__ == "HumanMessage" else "Assistant"
        content = getattr(msg, "content", "")
        if content and isinstance(content, str):
            lines.append(f"{role}: {content.strip()}")
    return "\n".join(lines)

def route_intent(state: dict, llm: ChatGoogleGenerativeAI) -> dict:
    """Classifies the user intent using the LLM. Raises AIUnavailableError if the LLM call fails."""
    system_text = (
        "You are an IT Service Desk intent classifier. Classify the user's message into one of the following categories: "
        "vpn_troubleshooting, password_reset, account_unlock, email_issue, software_access, application_access, "
        "hardware_request, ticket_creation, general_it_support, unknown.\n"
        "Use 'ticket_creation' only when the user explicitly asks for a ticket or a human.\n"
        "Use 'unknown' when the message is not an IT request or is too vague to classify.\n"
        "If recent conversation context is provided and the user's current message answers a previous question from "
        "the assistant (for example, providing an application name, software title, or device detail), classify the "
        "combined intended action based on that context.\n"
        "Report your confidence honestly as a number between 0.0 and 1.0."
    )

    messages = [("system", system_text)]
    history_context = format_history_for_prompt(state.get("conversation_history"))
    if history_context:
        messages.append(("system", f"Recent conversation context:\n{history_context}"))
    messages.append(("user", "{user_message}"))

    prompt = ChatPromptTemplate.from_messages(messages)

    chain = prompt | llm.with_structured_output(IntentClassification)

    try:
        result = chain.invoke({"user_message": state.get("user_message", "")})
    except Exception as exc:
        # An outage is not the same as an unclassifiable request; don't let it become an escalation.
        logger.warning("Intent classification failed: %s", type(exc).__name__)
        raise AIUnavailableError(LLM_ERROR) from exc

    if result is None or result.intent not in KNOWN_INTENTS:
        return {"intent": "unknown", "confidence": 0.0}
    return {
        "intent": result.intent,
        "confidence": result.confidence
    }
