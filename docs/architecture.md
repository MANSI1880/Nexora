# System Architecture - Nexora

## High-Level Flow
```
User
 ↓
React Frontend
 ↓
FastAPI Backend
 ↓
LangGraph Orchestrator
 ↓
Router / Intent Agent
 ↓
 ├── Knowledge / RAG Agent
 ├── Diagnostic Agent
 └── Action Agent
          ↓
     Secure Tool Layer
          ↓
     RBAC / Approval
          ↓
     IT Operation
          ↓
      Audit Log
          ↓
     Final Response
```

## Directory Structure
```text
Nexora/
├── frontend/           # Shreya: React, Tailwind, Next.js/Vite
├── backend/            # Yukti & Mansi (Python Backend & AI)
│   └── app/
│       ├── api/        # Yukti: FastAPI routes
│       ├── agents/     # Mansi: LangGraph agents & AI router
│       ├── rag/        # Mansi: Knowledge retrieval & vector DB integrations
│       ├── tools/      # Yukti/Mansi: Defined secure tools for AI
│       ├── auth/       # Yukti: JWT & RBAC
│       ├── database/   # Yukti: DB connection & setup
│       ├── models/     # Yukti: SQLAlchemy models
│       ├── schemas/    # Yukti/Mansi: Pydantic schemas (data contracts)
│       ├── services/   # Yukti: Core business logic
│       └── main.py     # Application entrypoint
├── knowledge-base/     # Raw knowledge files for RAG
├── tests/              # Shared test suite
├── docs/               # Team documentation
├── docker-compose.yml  # Shreya: Local development orchestration
├── .env.example        # Shared environment variables
└── README.md
```

## API Boundaries

### Frontend <-> Backend

`POST /api/chat`
- **Request:** `{ "message": "My VPN is not working" }`
- **Response:** 
```json
{
  "response": "I see you are having VPN issues. I have created a ticket...",
  "intent": "vpn_troubleshooting",
  "confidence": 0.95,
  "sources": ["kb/vpn-troubleshooting.md"],
  "ticket_id": "TKT-123",
  "action": "CREATE_TICKET",
  "status": "resolved"
}
```

- A ticket is created only when the workflow ends in `pending_approval` (ticket status `PENDING_APPROVAL`) or `needs_escalation` (status `OPEN`).
- **AI unavailable** (missing `GEMINI_API_KEY`, Gemini outage/quota/timeout, knowledge-base retrieval failure): HTTP `503`, no ticket is created:
```json
{ "detail": { "code": "AI_UNAVAILABLE", "reason": "not_configured | llm_error | retrieval_error", "message": "..." } }
```

`GET /api/tickets`
- **Request:** Headers (Auth Token)
- **Response:** `[ { "id": "TKT-123", "status": "OPEN", "created_at": "..." } ]`

`PUT /api/tickets/{id}` (ticket rules)
- `status` ∈ `OPEN, IN_PROGRESS, PENDING_APPROVAL, APPROVED, REJECTED, RESOLVED, CLOSED`; `priority` ∈ `LOW, MEDIUM, HIGH, CRITICAL` (case-insensitive, stored uppercase). Other values → `422`.
- Only IT Support/Admin may change `status`/`priority` (`403` otherwise).
- `PENDING_APPROVAL`, `APPROVED`, `REJECTED` are set only by the approval workflow (`POST /api/tickets/{id}/approve|reject`); setting them here → `400`.
- A ticket pending approval cannot be modified at all (`409`); after an approval decision its title/description stay locked (`409`).
- Staff status changes follow a fixed transition table (e.g. `REJECTED` → `CLOSED` only); invalid transitions → `400`.

### AI Architecture inside Backend
The AI layer (Mansi) is integrated directly into the FastAPI backend to avoid complex microservices overhead and simplify deployment. The API routes (`backend/app/api`) will call the LangGraph orchestrator (`backend/app/agents/orchestrator.py`).
