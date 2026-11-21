import logging
from langgraph.graph import StateGraph, END
from langchain_core.prompts import ChatPromptTemplate
from langchain_google_genai import ChatGoogleGenerativeAI

from app.agents.state import AgentState
from app.agents.router import (
    ESCALATION_INTENTS, PRIVILEGED_ACTION_INTENTS, RAG_INTENTS, intent_confidence_threshold, route_intent,
)
from app.agents.errors import AIUnavailableError, AI_UNAVAILABLE_STATUS, LLM_ERROR, NOT_CONFIGURED
from app.agents.gemini import get_gemini_api_key, gemini_max_retries, gemini_timeout_seconds
from app.rag.retriever import answer_from_documents, document_title, no_match_result, retrieve_relevant

logger = logging.getLogger(__name__)

def get_llm():
    api_key = get_gemini_api_key()
    if not api_key:
        raise AIUnavailableError(NOT_CONFIGURED)
    # The client's defaults are no timeout and 6 retries; bound both.
    return ChatGoogleGenerativeAI(
        model="gemini-2.5-flash",
        temperature=0,
        google_api_key=api_key,
        timeout=gemini_timeout_seconds(),
        max_retries=gemini_max_retries()
    )

def ai_unavailable(reason: str) -> dict:
    return {
        "generated_answer": "",
        "final_status": AI_UNAVAILABLE_STATUS,
        "error": reason
    }

def router_node(state: AgentState):
    try:
        return route_intent(state, get_llm())
    except AIUnavailableError as exc:
        return ai_unavailable(exc.reason)

CLARIFICATION_QUESTION = (
    "I want to make sure I help with the right thing. Could you tell me a bit more: which system or "
    "application is affected, what you see (for example an error message), and when it started?"
)

def generate_clarification_question(user_message: str, history: list, llm: ChatGoogleGenerativeAI) -> str:
    """Generates a targeted, helpful follow-up question when an IT request is ambiguous or incomplete."""
    try:
        prompt = ChatPromptTemplate.from_messages([
            ("system", (
                "You are an IT Service Desk assistant. The user's request is ambiguous or incomplete.\n"
                "Ask a single, helpful, specific follow-up question to identify the exact application, software, "
                "hardware, or error they need assistance with.\n"
                "Examples:\n"
                "- 'I need access.' -> 'Which application or system do you need access to?'\n"
                "- 'My system is not working.' -> 'Which system or application is failing, and what error do you see?'\n"
                "- 'I need software.' -> 'Which software do you need installed or access to?'\n"
                "Keep it concise (1-2 sentences). Do not invent procedures, URLs, or ticket numbers."
            )),
            ("user", "{user_message}")
        ])
        chain = prompt | llm
        result = chain.invoke({"user_message": user_message})
        text = result.content.strip() if hasattr(result, "content") else str(result).strip()
        if text and len(text) >= 10:
            return text
    except Exception:
        pass
    return CLARIFICATION_QUESTION

def rag_node(state: AgentState):
    try:
        docs = retrieve_relevant(state["user_message"])
        if not docs:
            # Nothing relevant: no LLM call, and no ticket (the employee can still escalate).
            result = no_match_result()
        else:
            result = answer_from_documents(
                state["user_message"], docs, get_llm(), history=state.get("conversation_history", [])
            )
    except AIUnavailableError as exc:
        return ai_unavailable(exc.reason)
    return {
        "generated_answer": result["answer"],
        "retrieved_documents": result["sources"],
        "final_status": result["status"]
    }

def action_node(state: AgentState):
    # Opening the approval ticket performs nothing; any change needs an approval decision by staff.
    return {
        "generated_answer": (
            "I've opened an approval request for this. An IT administrator has to approve it before "
            "anything is changed, and you can follow its status under My Tickets."
        ),
        "requested_action": state.get("intent"),
        "approval_requirement": True,
        "final_status": "pending_approval"
    }

def escalate_node(state: AgentState):
    return {
        "generated_answer": "I've opened a support ticket for you. IT support will follow up.",
        "final_status": "escalated"
    }

def clarify_node(state: AgentState):
    # Uncertain intent never creates a ticket; the employee answers or uses "Create Ticket".
    question = CLARIFICATION_QUESTION
    try:
        question = generate_clarification_question(
            state["user_message"],
            state.get("conversation_history", []),
            get_llm()
        )
    except Exception:
        question = CLARIFICATION_QUESTION
    return {
        "generated_answer": question,
        "final_status": "needs_clarification"
    }

def route_after_intent(state: AgentState):
    if state.get("error"):
        return "unavailable"

    intent = state.get("intent")
    conf = state.get("confidence", 0.0)

    if intent == "unknown" or conf < intent_confidence_threshold():
        return "clarify"
    if intent in RAG_INTENTS:
        return "rag"
    if intent in PRIVILEGED_ACTION_INTENTS:
        return "action"
    if intent in ESCALATION_INTENTS:
        return "escalate"
    return "clarify"

def create_orchestrator():
    workflow = StateGraph(AgentState)

    workflow.add_node("router", router_node)
    workflow.add_node("rag", rag_node)
    workflow.add_node("action", action_node)
    workflow.add_node("escalate", escalate_node)
    workflow.add_node("clarify", clarify_node)

    workflow.set_entry_point("router")

    workflow.add_conditional_edges(
        "router",
        route_after_intent,
        {
            "rag": "rag",
            "action": "action",
            "escalate": "escalate",
            "clarify": "clarify",
            "unavailable": END
        }
    )

    workflow.add_edge("rag", END)
    workflow.add_edge("action", END)
    workflow.add_edge("escalate", END)
    workflow.add_edge("clarify", END)

    return workflow.compile()

app_workflow = create_orchestrator()

def process_chat_request(message: str, conversation_history: list | None = None) -> dict:
    initial_state = {
        "user_message": message,
        "conversation_history": conversation_history or [],
        "intent": None,
        "confidence": 0.0,
        "retrieved_documents": [],
        "generated_answer": "",
        "requested_action": None,
        "ticket_info": None,
        "approval_requirement": False,
        "final_status": "processing",
        "error": None
    }

    try:
        result = app_workflow.invoke(initial_state)
    except Exception as exc:
        logger.exception("AI workflow failed unexpectedly: %s", type(exc).__name__)
        result = {**initial_state, **ai_unavailable(LLM_ERROR)}

    # Titles only: server file paths never leave the API.
    sources = []
    for doc in result.get("retrieved_documents", []):
        title = document_title(doc)
        if title not in sources:
            sources.append(title)

    return {
        "response": result.get("generated_answer", ""),
        "intent": result.get("intent") or "unknown",
        "confidence": result.get("confidence", 0.0),
        "sources": sources,
        "ticket_id": result.get("ticket_info", {}).get("id") if result.get("ticket_info") else None,
        "action": result.get("requested_action"),
        "status": result.get("final_status", "resolved"),
        "error": result.get("error")
    }
