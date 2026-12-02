from typing import TypedDict, List, Optional, Any
from langchain_core.messages import BaseMessage

class AgentState(TypedDict):
    # Input
    user_message: str
    conversation_history: List[BaseMessage]
    
    # Intent classification
    intent: Optional[str]
    confidence: float
    extracted_details: dict[str, str]
    missing_info: List[str]
    
    # RAG
    rewritten_query: Optional[str]
    retrieved_documents: List[dict]
    
    # Final Output
    generated_answer: str
    requested_action: Optional[str]
    ticket_info: Optional[dict]
    approval_requirement: bool
    final_status: str
    governance_action: Optional[str]
    # Set (to a reason from app.agents.errors) when the AI pipeline could not run
    error: Optional[str]
