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

# Required slot parameters for privileged actions
REQUIRED_SLOTS_BY_INTENT = {
    "software_access": "software_name",
    "application_access": "application_name",
    "hardware_request": "hardware_item",
    "account_unlock": "account_or_system",
}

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
    extracted_details: dict[str, str] = Field(
        default_factory=dict,
        description="Key-value pairs of extracted IT details, such as software_name, application_name, hardware_item, or account_or_system.",
    )
    missing_info: list[str] = Field(
        default_factory=list,
        description="List of required slots missing from the request for privileged actions (e.g. ['software_name']).",
    )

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
        "You are an IT Service Desk intent classifier and slot extractor. Classify the user's message into one of the following categories: "
        "vpn_troubleshooting, password_reset, account_unlock, email_issue, software_access, application_access, "
        "hardware_request, ticket_creation, general_it_support, unknown.\n"
        "Use 'ticket_creation' only when the user explicitly asks for a ticket or a human.\n"
        "Use 'unknown' when the message is not an IT request or is too vague to classify.\n"
        "If recent conversation context is provided and the user's current message answers a previous question from "
        "the assistant (for example, providing an application name, software title, or device detail), classify the "
        "combined intended action based on that context.\n"
        "Report your confidence honestly as a number between 0.0 and 1.0.\n\n"
        "SLOT EXTRACTION FOR PRIVILEGED ACTIONS:\n"
        "For privileged intents, extract the required slot from the current message or recent conversation context into extracted_details:\n"
        "- software_access: requires 'software_name' (e.g., Jira, Photoshop, Docker, PyCharm)\n"
        "- application_access: requires 'application_name' (e.g., Salesforce, GitHub, Workday, SAP)\n"
        "- hardware_request: requires 'hardware_item' (e.g., laptop, monitor, keyboard, headset)\n"
        "- account_unlock: requires 'account_or_system' (e.g., Active Directory, VPN, corporate email, specific username)\n"
        "If the required detail is present in the current message or conversation history, add it to extracted_details (e.g. software_name: 'Jira') and leave missing_info empty.\n"
        "If the required detail is NOT mentioned anywhere in the message or context, list the missing slot name in missing_info (e.g. ['software_name']).\n"
        "For non-privileged intents, missing_info must be empty."
    )

    messages = [("system", system_text)]
    history_context = format_history_for_prompt(state.get("conversation_history"))
    if history_context:
        safe_history = history_context.replace("{", "{{").replace("}", "}}")
        messages.append(("system", f"Recent conversation context:\n{safe_history}"))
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

    out = {
        "intent": result.intent,
        "confidence": result.confidence,
    }
    if hasattr(result, "extracted_details"):
        ext = getattr(result, "extracted_details")
        if isinstance(ext, dict):
            out["extracted_details"] = ext
        elif ext is not None and type(ext).__name__ != "MagicMock":
            out["extracted_details"] = dict(ext)
        else:
            out["extracted_details"] = {}

    if hasattr(result, "missing_info"):
        mis = getattr(result, "missing_info")
        if isinstance(mis, list):
            out["missing_info"] = mis
        elif mis is not None and type(mis).__name__ != "MagicMock":
            out["missing_info"] = list(mis)
        else:
            out["missing_info"] = []

    # Programmatic check: if privileged intent and missing_info was populated or required slot missing from extracted_details
    if result.intent in REQUIRED_SLOTS_BY_INTENT and "missing_info" in out:
        required_slot = REQUIRED_SLOTS_BY_INTENT[result.intent]
        details = out.get("extracted_details", {})
        if required_slot not in details and not out["missing_info"]:
            out["missing_info"] = [required_slot]

    return out
