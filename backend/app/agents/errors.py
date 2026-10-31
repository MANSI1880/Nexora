AI_UNAVAILABLE_STATUS = "ai_unavailable"

# Reasons reported to clients; never include provider error text, which may echo request details.
NOT_CONFIGURED = "not_configured"
LLM_ERROR = "llm_error"
RETRIEVAL_ERROR = "retrieval_error"

class AIUnavailableError(Exception):
    """The AI pipeline could not produce a trustworthy result (missing credentials, outage, quota, retrieval failure)."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason
