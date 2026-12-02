export interface UserResponse {
  id: number;
  username: string;
  email: string;
}

export interface Token {
  access_token: string;
  token_type: string;
}

export interface ChatRequest {
  message: string;
  conversation_id?: string;
  client_message_id?: string;
}

// Only "escalated" (OPEN) and "pending_approval" (PENDING_APPROVAL) come with a ticket.
export type ChatStatus = 'resolved' | 'needs_clarification' | 'no_match' | 'escalated' | 'pending_approval';

export interface RetrievedDocTrace {
  source: string;
  title: string;
  score?: number | null;
}

export interface AgentTrace {
  rewritten_query?: string | null;
  detected_intent: string;
  retrieved_docs: RetrievedDocTrace[];
  extracted_slots: Record<string, string>;
  governance_action: string;
}

export interface ChatResponse {
  response: string;
  intent: string;
  confidence: number;
  sources: string[];
  ticket_id?: string | null;
  action?: string | null;
  status: ChatStatus;
  conversation_id?: string;
  agent_trace?: AgentTrace | null;
}

export interface KbDocumentItem {
  source: string;
  title: string;
  chunk_count: number;
  file_type: string;
  uploaded: boolean;
}

export interface KbDocumentsResponse {
  documents: KbDocumentItem[];
  total_documents: number;
  total_chunks: number;
}

export interface KbUploadResponse {
  filename: string;
  title: string;
  file_type: string;
  chunk_count: number;
  status: string;
  message: string;
}

export interface ChatMessageItem {
  id: number;
  conversation_id: string;
  role: 'user' | 'assistant';
  content: string;
  intent?: string | null;
  confidence?: number | null;
  status?: ChatStatus | string | null;
  sources?: string[];
  ticket_id?: string | null;
  action?: string | null;
  client_message_id?: string | null;
  created_at?: string | null;
  agent_trace?: AgentTrace | null;
}

export interface ConversationSummary {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
  last_message?: string | null;
}

export interface EscalationRequest {
  message: string;
  assistant_response?: string;
}

export interface EscalationResponse {
  ticket_id: string;
  status: 'escalated';
  duplicate: boolean;
  response: string;
}

// Structured error bodies returned by the API (429, 503, 413).
export interface ApiErrorDetail {
  code: string;
  message: string;
  limit?: string;
  reason?: string | null;
  retry_after_seconds?: number;
}

// FastAPI's 422 validation error items.
export interface ValidationErrorItem {
  loc: (string | number)[];
  msg: string;
  type?: string;
}

export interface TicketCreate {
  title: string;
  description: string;
  priority?: string;
}

export interface TicketUpdate {
  status?: string;
  priority?: string;
}

export interface TicketResponse {
  id: number;
  title: string;
  description: string;
  priority: string;
  status: string;
  user_id: number;
  created_at: string;
  updated_at: string;
}
