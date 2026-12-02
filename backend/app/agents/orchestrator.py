import logging
from pathlib import Path
from typing import Any
from langgraph.graph import StateGraph, END
from langchain_core.prompts import ChatPromptTemplate
from langchain_google_genai import ChatGoogleGenerativeAI

from app.agents.state import AgentState
from app.agents.router import (
    ESCALATION_INTENTS, PRIVILEGED_ACTION_INTENTS, RAG_INTENTS, format_history_for_prompt,
    intent_confidence_threshold, route_intent,
)
from app.agents.errors import AIUnavailableError, AI_UNAVAILABLE_STATUS, LLM_ERROR, NOT_CONFIGURED
from app.agents.gemini import (
    extract_text_content as _extract_text_content,
    gemini_max_retries,
    gemini_timeout_seconds,
    get_gemini_api_key,
)
from app.rag.retriever import (
    answer_from_documents, document_title, no_match_result, retrieve_relevant,
    rewrite_query_for_retrieval,
)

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
        res = route_intent(state, get_llm())
        update = {
            "intent": res.get("intent"),
            "confidence": res.get("confidence", 0.0),
        }
        if "extracted_details" in res:
            update["extracted_details"] = res["extracted_details"]
        if "missing_info" in res:
            update["missing_info"] = res["missing_info"]
        return update
    except AIUnavailableError as exc:
        return ai_unavailable(exc.reason)

CLARIFICATION_QUESTION = (
    "I want to make sure I help with the right thing. Could you tell me a bit more: which system or "
    "application is affected, what you see (for example an error message), and when it started?"
)

SLOT_FALLBACK_QUESTIONS = {
    "software_name": "Which software do you need access to?",
    "application_name": "Which application or system do you need access to?",
    "hardware_item": "Which hardware item or equipment do you need?",
    "account_or_system": "Which account or system needs to be unlocked?",
}

def generate_clarification_question(
    user_message: str,
    history: list,
    llm: ChatGoogleGenerativeAI,
    intent: str | None = None,
    missing_info: list | None = None,
) -> str:
    """Generates a targeted, helpful follow-up question when an IT request is ambiguous or incomplete."""
    try:
        missing_directive = ""
        if missing_info:
            missing_directive = (
                f"\nThe user is requesting {intent or 'an IT action'}, but has not specified: {', '.join(missing_info)}.\n"
                f"Ask a direct, specific question asking ONLY for the missing detail. Do not ask for details already provided."
            )

        history_context = format_history_for_prompt(history)
        history_text = f"\nRecent conversation context:\n{history_context}" if history_context else ""

        prompt = ChatPromptTemplate.from_messages([
            ("system", (
                "You are an IT Service Desk assistant. The user's request is ambiguous or incomplete.\n"
                "Ask a single, helpful, specific follow-up question to identify the exact application, software, "
                "hardware, or error they need assistance with.\n"
                "{missing_directive}\n"
                "{history_text}\n"
                "Examples:\n"
                "- 'I need access.' -> 'Which application or system do you need access to?'\n"
                "- 'I need software access.' -> 'Which software do you need access to?'\n"
                "- 'My system is not working.' -> 'Which system or application is failing, and what error do you see?'\n"
                "- 'I need hardware.' -> 'Which hardware item or equipment do you need?'\n"
                "Keep it concise (1-2 sentences). Do not repeat questions already answered in the conversation context. "
                "Do not invent procedures, URLs, or ticket numbers."
            )),
            ("user", "{user_message}")
        ])
        chain = prompt | llm
        result = chain.invoke({
            "user_message": user_message,
            "missing_directive": missing_directive,
            "history_text": history_text,
        })
        raw_content = result.content if hasattr(result, "content") else result
        text = _extract_text_content(raw_content).strip()
        if text and len(text) >= 10:
            return text
    except Exception:
        pass

    if missing_info:
        for slot in missing_info:
            if slot in SLOT_FALLBACK_QUESTIONS:
                return SLOT_FALLBACK_QUESTIONS[slot]

    return CLARIFICATION_QUESTION

def is_assistant_message(msg: Any) -> bool:
    msg_type = getattr(msg, "type", "")
    if msg_type in ("ai", "assistant"):
        return True
    return type(msg).__name__ in ("AIMessage", "AssistantMessage")

def is_clarification_message(msg: Any) -> bool:
    if not is_assistant_message(msg):
        return False
    additional_kwargs = getattr(msg, "additional_kwargs", {}) or {}
    status = additional_kwargs.get("status")
    if status is not None:
        return status == "needs_clarification"
    content = getattr(msg, "content", "")
    if not isinstance(content, str):
        return False
    content_lower = content.lower()
    if "i've opened" in content_lower or "i have opened" in content_lower:
        return False
    if "?" in content or "which " in content_lower or "what " in content_lower or "please specify" in content_lower or "please provide" in content_lower:
        return True
    if CLARIFICATION_QUESTION.lower() in content_lower:
        return True
    return False

def count_consecutive_clarifications(history: list | None) -> int:
    if not history:
        return 0
    ai_messages = [m for m in history if is_assistant_message(m)]
    count = 0
    for m in reversed(ai_messages):
        if is_clarification_message(m):
            count += 1
        else:
            break
    return count

def rag_node(state: AgentState):
    try:
        history = state.get("conversation_history", [])
        rewrite_llm = None
        if history:
            try:
                rewrite_llm = get_llm()
            except Exception:
                rewrite_llm = None
        search_query = rewrite_query_for_retrieval(state["user_message"], history, rewrite_llm)
        docs = retrieve_relevant(search_query)
        if not docs:
            # Nothing relevant: no LLM call, and no ticket (the employee can still escalate).
            result = no_match_result()
            gov_action = "no_kb_match"
        else:
            result = answer_from_documents(
                state["user_message"], docs, get_llm(), history=history
            )
            gov_action = "grounded_answer"
    except AIUnavailableError as exc:
        return ai_unavailable(exc.reason)
    return {
        "generated_answer": result["answer"],
        "retrieved_documents": result["sources"],
        "final_status": result["status"],
        "rewritten_query": search_query,
        "governance_action": gov_action,
    }

def action_node(state: AgentState):
    # Opening the approval ticket performs nothing; any change needs an approval decision by staff.
    details = state.get("extracted_details") or {}
    items = [f"{v}" for k, v in details.items() if v]
    detail_str = f" for {', '.join(items)}" if items else " for this"
    return {
        "generated_answer": (
            f"I've opened an approval request{detail_str}. An IT administrator has to approve it before "
            "anything is changed, and you can follow its status under My Tickets."
        ),
        "requested_action": state.get("intent"),
        "approval_requirement": True,
        "final_status": "pending_approval",
        "governance_action": "pending_approval_ticket_created",
    }

def escalate_node(state: AgentState):
    return {
        "generated_answer": "I've opened a support ticket for you. IT support will follow up.",
        "final_status": "escalated",
        "governance_action": "escalation_ticket_created",
    }

def clarify_node(state: AgentState):
    # Uncertain intent never creates a ticket; the employee answers or uses "Create Ticket".
    question = CLARIFICATION_QUESTION
    try:
        question = generate_clarification_question(
            state["user_message"],
            state.get("conversation_history", []),
            get_llm(),
            intent=state.get("intent"),
            missing_info=state.get("missing_info", []),
        )
    except Exception:
        if state.get("missing_info"):
            for slot in state["missing_info"]:
                if slot in SLOT_FALLBACK_QUESTIONS:
                    question = SLOT_FALLBACK_QUESTIONS[slot]
                    break
        else:
            question = CLARIFICATION_QUESTION
    gov_action = (
        "slot_prompt"
        if (state.get("intent") in PRIVILEGED_ACTION_INTENTS and state.get("missing_info"))
        else "clarification_prompt"
    )
    return {
        "generated_answer": question,
        "final_status": "needs_clarification",
        "governance_action": gov_action,
    }

def route_after_intent(state: AgentState):
    if state.get("error"):
        return "unavailable"

    intent = state.get("intent")
    conf = state.get("confidence", 0.0)

    if intent == "unknown" or conf < intent_confidence_threshold():
        return "clarify"

    if intent in PRIVILEGED_ACTION_INTENTS and state.get("missing_info"):
        if count_consecutive_clarifications(state.get("conversation_history")) >= 2:
            return "escalate"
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
        "extracted_details": {},
        "missing_info": [],
        "rewritten_query": None,
        "retrieved_documents": [],
        "generated_answer": "",
        "requested_action": None,
        "ticket_info": None,
        "approval_requirement": False,
        "final_status": "processing",
        "governance_action": None,
        "error": None
    }

    try:
        result = app_workflow.invoke(initial_state)
    except Exception as exc:
        logger.exception("AI workflow failed unexpectedly: %s", type(exc).__name__)
        result = {**initial_state, **ai_unavailable(LLM_ERROR)}

    # Titles only: server file paths never leave the API.
    sources = []
    retrieved_docs = []
    for doc in result.get("retrieved_documents", []):
        if isinstance(doc, str):
            title = doc
            source_name = doc
            score_val = None
        else:
            title = document_title(doc)
            metadata = getattr(doc, "metadata", None) or (doc.get("metadata", {}) if isinstance(doc, dict) else {})
            raw_source = str(metadata.get("source", ""))
            source_name = Path(raw_source).name if raw_source else title
            raw_score = metadata.get("score")
            score_val = round(float(raw_score), 4) if isinstance(raw_score, (int, float)) else None
        if title not in sources:
            sources.append(title)
        retrieved_docs.append({
            "source": source_name,
            "title": title,
            "score": score_val,
        })

    final_status = result.get("final_status", "resolved")
    governance_action = result.get("governance_action")
    if not governance_action:
        if final_status == "resolved":
            governance_action = "grounded_answer"
        elif final_status == "no_match":
            governance_action = "no_kb_match"
        elif final_status == "pending_approval":
            governance_action = "pending_approval_ticket_created"
        elif final_status == "escalated":
            governance_action = "escalation_ticket_created"
        elif final_status == "needs_clarification":
            governance_action = "slot_prompt" if result.get("missing_info") else "clarification_prompt"
        else:
            governance_action = final_status

    detected_intent = result.get("intent") or "unknown"
    extracted_details = dict(result.get("extracted_details") or {})

    return {
        "response": _extract_text_content(result.get("generated_answer", "")),
        "intent": detected_intent,
        "confidence": result.get("confidence", 0.0),
        "sources": sources,
        "ticket_id": result.get("ticket_info", {}).get("id") if result.get("ticket_info") else None,
        "action": result.get("requested_action"),
        "status": final_status,
        "error": result.get("error"),
        "extracted_details": extracted_details,
        "agent_trace": {
            "rewritten_query": result.get("rewritten_query"),
            "detected_intent": detected_intent,
            "retrieved_docs": retrieved_docs,
            "extracted_slots": extracted_details,
            "governance_action": governance_action,
        },
    }
