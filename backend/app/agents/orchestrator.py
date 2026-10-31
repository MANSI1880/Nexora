import logging
from langgraph.graph import StateGraph, END
from langchain_google_genai import ChatGoogleGenerativeAI

from app.agents.state import AgentState
from app.agents.router import route_intent
from app.agents.errors import AIUnavailableError, AI_UNAVAILABLE_STATUS, LLM_ERROR, NOT_CONFIGURED
from app.agents.gemini import get_gemini_api_key, gemini_max_retries, gemini_timeout_seconds
from app.rag.retriever import get_rag_answer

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

def rag_node(state: AgentState):
    try:
        result = get_rag_answer(state["user_message"], state.get("intent", ""), get_llm())
    except AIUnavailableError as exc:
        return ai_unavailable(exc.reason)
    return {
        "generated_answer": result["answer"],
        "retrieved_documents": result["sources"],
        "final_status": "resolved"
    }

def action_node(state: AgentState):
    return {
        "generated_answer": "I have created an IT request for this action. It is pending approval.",
        "requested_action": state.get("intent"),
        "approval_requirement": True,
        "final_status": "pending_approval"
    }

def unknown_node(state: AgentState):
    return {
        "generated_answer": "I'm sorry, I couldn't understand your request or don't have enough information. Would you like me to open a general support ticket?",
        "intent": "unknown",
        "final_status": "needs_escalation"
    }

def route_after_intent(state: AgentState):
    if state.get("error"):
        return "unavailable"

    intent = state.get("intent")
    conf = state.get("confidence", 0.0)

    if intent == "unknown" or conf < 0.7:
        return "unknown"

    rag_intents = ["vpn_troubleshooting", "password_reset", "email_issue", "general_it_support"]
    if intent in rag_intents:
        return "rag"

    return "action"

def create_orchestrator():
    workflow = StateGraph(AgentState)

    workflow.add_node("router", router_node)
    workflow.add_node("rag", rag_node)
    workflow.add_node("action", action_node)
    workflow.add_node("unknown", unknown_node)

    workflow.set_entry_point("router")

    workflow.add_conditional_edges(
        "router",
        route_after_intent,
        {
            "rag": "rag",
            "action": "action",
            "unknown": "unknown",
            "unavailable": END
        }
    )

    workflow.add_edge("rag", END)
    workflow.add_edge("action", END)
    workflow.add_edge("unknown", END)

    return workflow.compile()

app_workflow = create_orchestrator()

def process_chat_request(message: str) -> dict:
    initial_state = {
        "user_message": message,
        "conversation_history": [],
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

    # Ensure source paths are safe/stringified
    sources = []
    for doc in result.get("retrieved_documents", []):
        meta = doc.get("metadata", {})
        source_val = meta.get("source", "")
        sources.append(str(source_val))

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
