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
- **Request:** `{ "message": "My VPN is not working" }` (1-4,000 characters after trimming)
- **Response:** 
```json
{
  "response": "Restart Cisco AnyConnect and sign in again...",
  "intent": "vpn_troubleshooting",
  "confidence": 0.95,
  "sources": ["VPN Troubleshooting Guide"],
  "ticket_id": null,
  "action": null,
  "status": "resolved"
}
```

`status` is one of (intent confidence below `INTENT_CONFIDENCE_THRESHOLD`, default 0.7, counts as uncertain):

| status | when | ticket |
|---|---|---|
| `resolved` | a relevant knowledge-base article answered the question | none |
| `needs_clarification` | intent unknown or uncertain; `response` is a clarifying question | **none** |
| `no_match` | no article scored at least `RAG_MIN_RELEVANCE`; the answer LLM is **not** called | **none** |
| `escalated` | the employee clearly asked for a ticket | `OPEN` |
| `pending_approval` | a clear privileged-action request (account unlock, software/application access, hardware) | `PENDING_APPROVAL`; **nothing is executed** until staff approve |

- `sources` are article titles, never server file paths.
- **AI unavailable** (missing `GEMINI_API_KEY`, Gemini outage/quota/timeout, knowledge-base retrieval failure): HTTP `503`, no ticket is created:
```json
{ "detail": { "code": "AI_UNAVAILABLE", "reason": "not_configured | llm_error | retrieval_error", "message": "..." } }
```

`POST /api/chat/escalate` — the employee's explicit "Create Ticket" action (no AI involved)
- **Request:** `{ "message": "...", "assistant_response": "..." }` (`assistant_response` optional, ≤ 4,000 characters)
- **Response:** `201 { "ticket_id": "42", "status": "escalated", "duplicate": false, "response": "..." }`. Repeating the same escalation within 10 minutes returns the existing ticket with `200` and `"duplicate": true`.

**Rate limits and quotas** (Postgres-backed, shared by all workers; configurable as `RATE_LIMIT_<RULE>=<limit>/<window seconds>`):

| rule | default | applies to |
|---|---|---|
| `login_ip` / `login_username` | 20 / 10 per 10 min | `POST /api/auth/login` (checked before any password hashing) |
| `register_ip` | 5 per hour | `POST /api/auth/register` |
| `chat_user` | 20 per minute | `POST /api/chat` (before any AI call) |
| `ai_daily_quota` | 200 per UTC day | `POST /api/chat` (before any AI call) |
| `ticket_create_user` | 20 per hour | `POST /api/tickets`, `POST /api/chat/escalate`, AI-created tickets |

Exceeding a limit returns `429` with a `Retry-After` header:
```json
{ "detail": { "code": "RATE_LIMITED | AI_QUOTA_EXCEEDED", "limit": "login_ip", "message": "...", "retry_after_seconds": 120 } }
```
Client IPs come from the TCP peer; `X-Forwarded-For` is honoured only from `TRUSTED_PROXIES`. If the limiter store is unreachable, requests fail closed with `503 RATE_LIMITER_UNAVAILABLE`.

**Other request rules:** bodies over `MAX_REQUEST_BODY_BYTES` (128 KiB) → `413 REQUEST_TOO_LARGE`; field validation errors → `422` (FastAPI's standard `detail` list).

`POST /api/auth/register` / `POST /api/auth/login`
- Passwords: at least 12 characters, at most 72 UTF-8 bytes, not whitespace-only. Usernames: 3-50 characters of letters, digits, `.`, `_`, `-`, starting with a letter or digit.
- A taken username or email → `409` with one generic message (it does not say which).
- Wrong credentials → `401`; a disabled account → `403` (also on every authenticated request).

`GET /api/tickets`
- **Request:** Headers (Auth Token)
- **Response:** `[ { "id": "TKT-123", "status": "OPEN", "created_at": "..." } ]`

`POST /api/tickets`
- `title` 3-200 characters, `description` 1-10,000 characters (both trimmed, neither may be blank).

`PUT /api/tickets/{id}` (ticket rules)
- `status` ∈ `OPEN, IN_PROGRESS, PENDING_APPROVAL, APPROVED, REJECTED, RESOLVED, CLOSED`; `priority` ∈ `LOW, MEDIUM, HIGH, CRITICAL` (case-insensitive, stored uppercase). Other values → `422`.
- Only IT Support/Admin may change `status`/`priority` (`403` otherwise).
- `PENDING_APPROVAL`, `APPROVED`, `REJECTED` are set only by the approval workflow (`POST /api/tickets/{id}/approve|reject`); setting them here → `400`.
- A ticket pending approval cannot be modified at all (`409`); after an approval decision its title/description stay locked (`409`).
- Staff status changes follow a fixed transition table (e.g. `REJECTED` → `CLOSED` only); invalid transitions → `400`.

### AI Architecture inside Backend
The AI layer (Mansi) is integrated directly into the FastAPI backend to avoid complex microservices overhead and simplify deployment. The API routes (`backend/app/api`) will call the LangGraph orchestrator (`backend/app/agents/orchestrator.py`).
