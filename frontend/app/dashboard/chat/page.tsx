'use client';

import React, { useState, useRef, useEffect, useCallback, useSyncExternalStore, Suspense } from 'react';
import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { chatApi } from '@/lib/chat';
import { getUserSession, recordSelfRaisedTicket, UserSession } from '@/lib/auth';
import { describeApiError } from '@/lib/apiErrors';
import { describeOutcome } from '@/lib/chatOutcome';
import { AgentTrace, ChatResponse, ConversationSummary } from '@/types/api';
import { Button } from '@/components/ui/Button';
import { Badge } from '@/components/ui/Badge';
import { Card } from '@/components/ui/Card';
import { LoadingSpinner } from '@/components/ui/LoadingSpinner';

const MAX_MESSAGE_LENGTH = 4000;
const emptySubscribe = () => () => {};
const SERVER_SESSION: UserSession = { username: '', role: 'user' };

type EscalationState =
  | { state: 'idle' }
  | { state: 'creating' }
  | { state: 'created'; ticketId: string }
  | { state: 'error'; message: string };

interface Message {
  id: string;
  role: 'user' | 'ai';
  content: string;
  metadata?: ChatResponse;
  // The employee message this reply answers; sent with "Create Ticket".
  requestMessage?: string;
  escalation?: EscalationState;
  isError?: boolean;
}

const WELCOME_MESSAGE: Message = {
  id: 'welcome',
  role: 'ai',
  content: 'Hello! I am Nexora, your AI IT Service Desk agent. How can I help you today?',
};

const QUICK_START_SCENARIOS = [
  {
    category: 'Policy Q&A',
    title: 'Password & Security Policy',
    prompt: 'What is our company password reset and MFA policy?',
  },
  {
    category: 'Approval Workflow',
    title: 'Software Access Request',
    prompt: 'I need Jira access for my project',
  },
  {
    category: 'IT Troubleshooting',
    title: 'VPN & Network Issue',
    prompt: 'My corporate VPN is failing to connect from home',
  },
] as const;

function createTurnIds() {
  const now = Date.now();
  return {
    clientMessageId: `msg-${now}-${Math.random().toString(36).slice(2, 9)}`,
    userMsgId: now.toString(),
    aiMsgId: (now + 1).toString(),
  };
}

const GOVERNANCE_LABELS: Record<string, string> = {
  grounded_answer: 'Grounded RAG Answer',
  no_kb_match: 'No KB Match (Escalation Offered)',
  slot_prompt: 'Slot-Filling Clarification',
  clarification_prompt: 'Intent Clarification Prompt',
  pending_approval_ticket_created: 'Pending Approval Ticket Created',
  escalation_ticket_created: 'Support Ticket Created',
};

function getTracePipelinePills(
  trace: AgentTrace,
  status?: ChatResponse['status'] | string | null,
  ticketId?: string | null
) {
  const hasSources = (trace.retrieved_docs?.length ?? 0) > 0;
  const ragGrounded = hasSources || trace.governance_action === 'grounded_answer';
  const ragNoMatch = !ragGrounded && (trace.governance_action === 'no_kb_match' || Boolean(trace.rewritten_query));

  let ragLabel = 'RAG: Skipped';
  let ragClass = 'bg-slate-50 text-slate-500 border border-slate-200/80';
  if (ragGrounded) {
    ragLabel = 'RAG: Policy Grounded';
    ragClass = 'bg-blue-50 text-blue-700 border border-blue-200/80';
  } else if (ragNoMatch) {
    ragLabel = 'RAG: No Match';
  }

  let govPill: { label: string; className: string } | null = null;
  if (trace.governance_action === 'pending_approval_ticket_created' || status === 'pending_approval') {
    govPill = {
      label: 'Approval Queued',
      className: 'bg-amber-50 text-amber-800 border border-amber-200/80',
    };
  } else if (trace.governance_action === 'escalation_ticket_created' || Boolean(ticketId)) {
    govPill = {
      label: 'Ticket Created',
      className: 'bg-emerald-50 text-emerald-700 border border-emerald-200/80',
    };
  }

  return {
    intentLabel: `Intent: ${trace.detected_intent}`,
    ragLabel,
    ragClass,
    govPill,
  };
}

function AgentXRayPanel({
  trace,
  confidence,
  fallbackSources,
}: {
  trace: AgentTrace;
  confidence: number;
  fallbackSources?: string[];
}) {
  const [copied, setCopied] = useState(false);
  const copyTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
    };
  }, []);

  const slots = Object.entries(trace.extracted_slots || {}).filter(([, v]) => Boolean(v));
  const govLabel = GOVERNANCE_LABELS[trace.governance_action] || trace.governance_action;

  const citedSources: { key: string; label: string; score?: number | null }[] = [];
  const seenKeys = new Set<string>();
  for (const doc of trace.retrieved_docs || []) {
    const label = (doc.title || doc.source || '').trim();
    if (!label) continue;
    const dedupeKey = `${doc.source}:${label}`;
    if (seenKeys.has(dedupeKey)) continue;
    seenKeys.add(dedupeKey);
    citedSources.push({ key: dedupeKey, label, score: doc.score });
  }
  if (citedSources.length === 0 && fallbackSources && fallbackSources.length > 0) {
    for (const src of fallbackSources) {
      const cleaned = src.trim();
      if (!cleaned || seenKeys.has(cleaned)) continue;
      seenKeys.add(cleaned);
      citedSources.push({ key: cleaned, label: cleaned });
    }
  }

  const handleCopyTrace = async () => {
    const formatted = JSON.stringify(trace, null, 2);
    try {
      await navigator.clipboard.writeText(formatted);
    } catch {
      // Clipboard API may be unavailable in non-HTTPS contexts
    }
    setCopied(true);
    if (copyTimerRef.current) clearTimeout(copyTimerRef.current);
    copyTimerRef.current = setTimeout(() => {
      setCopied(false);
    }, 1500);
  };

  return (
    <div className="mt-2.5 rounded-lg border border-slate-200/90 bg-white p-3.5 text-xs text-slate-700 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200/80 pb-2.5">
        <div className="flex items-center gap-2">
          <span className="font-semibold text-[#0F172A] uppercase tracking-wider text-[10px]">
            Observability Trace
          </span>
          <span className="text-[10px] font-mono text-slate-400">LangGraph Pipeline</span>
        </div>
        <button
          type="button"
          onClick={handleCopyTrace}
          className={
            copied
              ? 'text-xs text-emerald-700 border border-emerald-200 bg-emerald-50 px-2.5 py-1 rounded transition-colors cursor-pointer'
              : 'text-xs text-slate-500 hover:text-slate-900 border border-slate-200 bg-white px-2.5 py-1 rounded transition-colors cursor-pointer'
          }
        >
          {copied ? 'Copied' : 'Copy Trace'}
        </button>
      </div>

      {/* Cited Knowledge Sources */}
      {citedSources.length > 0 && (
        <div className="space-y-1.5">
          <p className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">
            Cited Knowledge Sources
          </p>
          <div className="flex flex-wrap gap-1.5">
            {citedSources.map((item) => (
              <span
                key={item.key}
                className="inline-flex items-center gap-1.5 bg-blue-50 text-blue-700 border border-blue-200/80 text-xs font-medium px-2.5 py-0.5 rounded"
              >
                <span>{item.label}</span>
                {typeof item.score === 'number' && (
                  <span className="text-[10px] font-mono text-blue-600/80 tabular-nums">
                    {Math.round(item.score * 100)}%
                  </span>
                )}
              </span>
            ))}
          </div>
        </div>
      )}

      {/* Pipeline Steps */}
      <div className="space-y-2 pt-0.5">
        {/* Step 1: Intent Routing */}
        <div className="flex flex-col sm:flex-row sm:items-center gap-1 sm:gap-2">
          <span className="text-[11px] font-medium text-slate-500 w-28 shrink-0">Intent Router</span>
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="inline-flex items-center px-2 py-0.5 rounded bg-slate-100 text-slate-800 border border-slate-200/80 font-mono text-[11px] font-medium">
              {trace.detected_intent}
            </span>
            <span className="text-[11px] text-slate-500 tabular-nums">
              {Math.round(confidence * 100)}% confidence
            </span>
          </div>
        </div>

        {/* Step 2: Query Rewriting */}
        {trace.rewritten_query && (
          <div className="flex flex-col sm:flex-row sm:items-start gap-1 sm:gap-2">
            <span className="text-[11px] font-medium text-slate-500 w-28 shrink-0">Search Query</span>
            <span className="font-mono text-[11px] bg-slate-50 text-slate-800 px-2 py-0.5 rounded border border-slate-200/80 break-words">
              &ldquo;{trace.rewritten_query}&rdquo;
            </span>
          </div>
        )}

        {/* Step 3: Retrieval Status when no chunks cited */}
        {citedSources.length === 0 && (
          <div className="flex flex-col sm:flex-row sm:items-center gap-1 sm:gap-2">
            <span className="text-[11px] font-medium text-slate-500 w-28 shrink-0">Retrieval</span>
            <span className="text-[11px] text-slate-400">
              {trace.rewritten_query ? 'No chunks met relevance threshold' : 'Retrieval skipped for this route'}
            </span>
          </div>
        )}

        {/* Step 4: Extracted Slots */}
        {slots.length > 0 && (
          <div className="flex flex-col sm:flex-row sm:items-center gap-1 sm:gap-2">
            <span className="text-[11px] font-medium text-slate-500 w-28 shrink-0">Slots Filled</span>
            <div className="flex flex-wrap gap-1.5">
              {slots.map(([key, val]) => (
                <span
                  key={key}
                  className="inline-flex items-center px-2 py-0.5 rounded bg-slate-50 text-slate-700 border border-slate-200/80 text-[11px] font-mono"
                >
                  {key}: <strong className="ml-1 font-semibold text-slate-900">{val}</strong>
                </span>
              ))}
            </div>
          </div>
        )}

        {/* Step 5: Governance Decision */}
        <div className="flex flex-col sm:flex-row sm:items-center gap-1 sm:gap-2">
          <span className="text-[11px] font-medium text-slate-500 w-28 shrink-0">Governance</span>
          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex items-center px-2 py-0.5 rounded bg-slate-100 text-[#0F172A] border border-slate-200/80 text-[11px] font-medium">
              {govLabel}
            </span>
            <span className="text-[10px] font-mono text-slate-400">{trace.governance_action}</span>
          </div>
        </div>
      </div>
    </div>
  );
}

function TicketLink({ ticketId }: { ticketId: string }) {
  return (
    <Link href={`/dashboard/tickets/${ticketId}`} className="font-medium text-blue-700 hover:underline">
      Ticket #{ticketId}
    </Link>
  );
}

function ChatContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const conversationParam = searchParams.get('conversation');
  const session = useSyncExternalStore(
    emptySubscribe,
    () => getUserSession(),
    () => SERVER_SESSION
  );

  const [messages, setMessages] = useState<Message[]>([WELCOME_MESSAGE]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [showHistory, setShowHistory] = useState(false);
  const [showRecentMenu, setShowRecentMenu] = useState(false);
  const [input, setInput] = useState('');
  const [isLoading, setIsLoading] = useState(false);
  const [isLoadingHistory, setIsLoadingHistory] = useState(false);
  const [expandedTraces, setExpandedTraces] = useState<Record<string, boolean>>({});
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const recentMenuRef = useRef<HTMLDivElement>(null);

  const toggleTrace = (messageId: string) => {
    setExpandedTraces((prev) => ({ ...prev, [messageId]: !prev[messageId] }));
  };
  const activeConvRef = useRef<string | null>(null);
  // Guards against double clicks before React re-renders the disabled button.
  const escalating = useRef(new Set<string>());

  const scrollToBottom = () => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  };

  useEffect(() => {
    scrollToBottom();
  }, [messages]);

  useEffect(() => {
    activeConvRef.current = conversationId;
  }, [conversationId]);

  useEffect(() => {
    if (!showRecentMenu) return;
    const handleClickOutside = (e: MouseEvent) => {
      if (recentMenuRef.current && !recentMenuRef.current.contains(e.target as Node)) {
        setShowRecentMenu(false);
      }
    };
    const handleEscape = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setShowRecentMenu(false);
      }
    };
    document.addEventListener('mousedown', handleClickOutside);
    window.addEventListener('keydown', handleEscape);
    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
      window.removeEventListener('keydown', handleEscape);
    };
  }, [showRecentMenu]);

  const updateMessage = (id: string, patch: Partial<Message>) => {
    setMessages((prev) => prev.map((m) => (m.id === id ? { ...m, ...patch } : m)));
  };

  const updateUrlConversation = useCallback(
    (convId: string | null) => {
      const currentParam = searchParams.get('conversation');
      if (convId) {
        if (currentParam !== convId) {
          router.replace(`/dashboard/chat?conversation=${encodeURIComponent(convId)}`, { scroll: false });
        }
      } else {
        if (currentParam) {
          router.replace('/dashboard/chat', { scroll: false });
        }
      }
    },
    [router, searchParams]
  );

  const refreshConversations = useCallback(async () => {
    try {
      const list = await chatApi.getConversations();
      setConversations(list);
    } catch {
      // Non-critical background refresh failure
    }
  }, []);

  const loadConversation = useCallback(
    async (convId: string) => {
      setIsLoadingHistory(true);
      setShowHistory(false);
      try {
        const history = await chatApi.getHistory(convId);
        setConversationId(convId);
        updateUrlConversation(convId);
        if (history.length === 0) {
          setMessages([WELCOME_MESSAGE]);
          return;
        }
        const mapped: Message[] = history.map((item) => {
          const isUser = item.role === 'user';
          return {
            id: String(item.id),
            role: isUser ? 'user' : 'ai',
            content: item.content,
            metadata: !isUser
              ? {
                  response: item.content,
                  intent: item.intent || 'unknown',
                  confidence: item.confidence ?? 1.0,
                  sources: item.sources || [],
                  ticket_id: item.ticket_id,
                  action: item.action,
                  status: (item.status as ChatResponse['status']) || 'resolved',
                  conversation_id: item.conversation_id,
                  agent_trace: item.agent_trace ?? {
                    rewritten_query: null,
                    detected_intent: item.intent || 'unknown',
                    retrieved_docs: (item.sources || []).map((s) => ({ source: s, title: s, score: null })),
                    extracted_slots: {},
                    governance_action: item.status || 'resolved',
                  },
                }
              : undefined,
            escalation: { state: 'idle' },
          };
        });
        setMessages(mapped);
      } catch (err) {
        console.error('Failed to load conversation history:', err);
        // If that conversation no longer exists (404/error), gracefully clear query param and fall back to fresh chat
        setConversationId(null);
        setMessages([WELCOME_MESSAGE]);
        updateUrlConversation(null);
      } finally {
        setIsLoadingHistory(false);
      }
    },
    [updateUrlConversation]
  );

  // Sync active conversation with URL query param on mount and navigation changes
  useEffect(() => {
    if (conversationParam) {
      if (conversationParam !== activeConvRef.current) {
        loadConversation(conversationParam);
      }
    } else if (activeConvRef.current !== null) {
      setConversationId(null);
      setMessages([WELCOME_MESSAGE]);
    }
  }, [conversationParam, loadConversation]);

  useEffect(() => {
    let isMounted = true;
    chatApi
      .getConversations()
      .then((list) => {
        if (isMounted) {
          setConversations(list);
        }
      })
      .catch(() => {});
    return () => {
      isMounted = false;
    };
  }, []);

  const handleNewChat = () => {
    setConversationId(null);
    setMessages([WELCOME_MESSAGE]);
    setShowHistory(false);
    updateUrlConversation(null);
  };

  const handleDeleteConversation = async (convId: string, e: React.MouseEvent) => {
    e.stopPropagation();
    try {
      await chatApi.deleteConversation(convId);
      setConversations((prev) => prev.filter((c) => c.id !== convId));
      if (conversationId === convId) {
        handleNewChat();
      }
    } catch (err) {
      console.error('Failed to delete conversation:', err);
    }
  };

  const sendMessageText = async (rawText: string) => {
    const userText = rawText.trim();
    if (!userText || isLoading || isLoadingHistory) return;

    const { clientMessageId, userMsgId, aiMsgId } = createTurnIds();
    const userMessage: Message = {
      id: userMsgId,
      role: 'user',
      content: userText,
    };

    setMessages((prev) => [...prev, userMessage]);
    setInput('');
    setIsLoading(true);

    try {
      const response = await chatApi.sendMessage(
        userMessage.content,
        conversationId || undefined,
        clientMessageId
      );

      if (response.conversation_id && response.conversation_id !== conversationId) {
        setConversationId(response.conversation_id);
        updateUrlConversation(response.conversation_id);
        refreshConversations();
      } else if (response.conversation_id) {
        refreshConversations();
      }

      if (response.ticket_id) {
        recordSelfRaisedTicket(response.ticket_id, session.username);
      }

      const aiMessage: Message = {
        id: aiMsgId,
        role: 'ai',
        content: response.response,
        metadata: response,
        requestMessage: userMessage.content,
        escalation: { state: 'idle' },
      };

      setMessages((prev) => [...prev, aiMessage]);
    } catch (err) {
      // 422 validation, 429 rate limit / quota, 503 AI unavailable, network errors.
      const errorMessage: Message = {
        id: aiMsgId,
        role: 'ai',
        content: describeApiError(err, 'Unable to connect to Nexora. Please try again.').message,
        isError: true,
      };
      setMessages((prev) => [...prev, errorMessage]);
    } finally {
      setIsLoading(false);
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    await sendMessageText(input);
  };

  const handleCreateTicket = async (message: Message) => {
    if (!message.requestMessage || escalating.current.has(message.id)) return;
    if (message.escalation?.state === 'creating' || message.escalation?.state === 'created') return;
    escalating.current.add(message.id);
    updateMessage(message.id, { escalation: { state: 'creating' } });
    try {
      const result = await chatApi.escalate(message.requestMessage, message.content);
      recordSelfRaisedTicket(result.ticket_id, session.username);
      updateMessage(message.id, { escalation: { state: 'created', ticketId: result.ticket_id } });
    } catch (err) {
      updateMessage(message.id, {
        escalation: { state: 'error', message: describeApiError(err, 'Could not create the ticket. Please try again.').message },
      });
    } finally {
      escalating.current.delete(message.id);
    }
  };

  const activeTitle = conversations.find((c) => c.id === conversationId)?.title;

  return (
    <div className="flex h-[calc(100vh-3rem)] bg-white max-w-6xl mx-auto md:border-x border-slate-200 shadow-none overflow-hidden">
      {/* Conversation Sidebar (Collapsible on mobile) */}
      <aside
        className={`${
          showHistory ? 'block' : 'hidden'
        } md:flex flex-col w-72 border-r border-slate-200 bg-slate-50 shrink-0 z-20`}
      >
        <div className="p-3 border-b border-slate-200 flex items-center justify-between">
          <Button
            type="button"
            variant="primary"
            onClick={handleNewChat}
            className="w-full text-xs py-2 flex items-center justify-center space-x-1"
          >
            <span className="text-base font-bold leading-none">+</span>
            <span>New Chat</span>
          </Button>
          <button
            onClick={() => setShowHistory(false)}
            className="md:hidden ml-2 p-1 text-slate-500 hover:text-slate-700"
            aria-label="Close conversation list"
          >
            &times;
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-2 space-y-1">
          <div className="px-2 py-1 text-xs font-semibold text-slate-500 uppercase tracking-wider">
            Recent Chats
          </div>
          {conversations.length === 0 ? (
            <p className="px-3 py-4 text-xs text-slate-400 text-center">No past conversations</p>
          ) : (
            conversations.map((conv) => {
              const isSelected = conv.id === conversationId;
              return (
                <div
                  key={conv.id}
                  onClick={() => {
                    if (conv.id !== conversationId) {
                      loadConversation(conv.id);
                    }
                  }}
                  className={`group flex items-center justify-between px-3 py-2.5 rounded-lg text-xs cursor-pointer transition-colors ${
                    isSelected
                      ? 'bg-blue-50 text-blue-900 border border-blue-200 font-medium'
                      : 'hover:bg-slate-200/60 text-slate-700'
                  }`}
                >
                  <div className="truncate mr-2 flex-1">
                    <p className="truncate font-medium">{conv.title || 'Support Session'}</p>
                    <p className="text-[10px] text-slate-500 truncate">
                      {new Date(conv.updated_at).toLocaleDateString([], { month: 'short', day: 'numeric' })}
                    </p>
                  </div>
                  <button
                    type="button"
                    title="Delete chat"
                    onClick={(e) => handleDeleteConversation(conv.id, e)}
                    className="opacity-0 group-hover:opacity-100 text-slate-400 hover:text-red-600 transition-opacity p-1"
                  >
                    <svg className="w-3.5 h-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
                    </svg>
                  </button>
                </div>
              );
            })
          )}
        </div>
      </aside>

      {/* Main Chat Area */}
      <div className="flex-1 flex flex-col min-w-0 bg-white">
        {/* Chat Header Bar */}
        <div className="px-4 py-3 border-b border-slate-200 flex items-center justify-between bg-white shrink-0">
          <div className="flex items-center space-x-2 truncate">
            <button
              type="button"
              onClick={() => setShowHistory(!showHistory)}
              className="md:hidden p-1.5 rounded-md text-slate-500 hover:bg-slate-100"
              aria-label="Toggle conversations"
            >
              <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M4 6h16M4 12h16M4 18h16" />
              </svg>
            </button>
            <div className="truncate">
              <h2 className="text-sm font-semibold text-slate-900 truncate">
                {activeTitle || 'Nexora IT Support Desk'}
              </h2>
              <p className="text-xs text-slate-500">Autonomous IT Service Desk</p>
            </div>
          </div>
          <div className="relative flex items-center gap-2 shrink-0" ref={recentMenuRef}>
            <button
              type="button"
              onClick={() => {
                const next = !showRecentMenu;
                setShowRecentMenu(next);
                if (next) refreshConversations();
              }}
              aria-expanded={showRecentMenu}
              aria-haspopup="menu"
              className="border border-slate-200 bg-white hover:bg-slate-50 text-slate-700 text-xs font-medium px-3 py-1.5 rounded-md inline-flex items-center gap-1.5 transition-colors cursor-pointer"
            >
              <span>Recent Chats</span>
              {conversations.length > 0 && (
                <span className="text-[11px] tabular-nums text-slate-400">{conversations.length}</span>
              )}
            </button>

            <Button
              type="button"
              variant="secondary"
              onClick={() => {
                setShowRecentMenu(false);
                handleNewChat();
              }}
              className="text-xs px-3 py-1.5"
            >
              New Chat
            </Button>

            {showRecentMenu && (
              <div
                role="menu"
                aria-label="Saved Conversations"
                className="absolute right-0 top-full mt-2 w-72 bg-white border border-slate-200/90 rounded-lg shadow-sm z-30 py-1.5"
              >
                <div className="px-3 py-1.5 border-b border-slate-100 flex items-center justify-between">
                  <span className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                    Saved Conversations
                  </span>
                  <span className="text-[11px] tabular-nums text-slate-400">
                    {conversations.length}
                  </span>
                </div>

                {conversations.length === 0 ? (
                  <p className="px-3 py-4 text-xs text-slate-400 text-center">
                    No saved conversations yet
                  </p>
                ) : (
                  <ul className="max-h-64 overflow-y-auto py-1">
                    {conversations.map((conv) => {
                      const isActive = conv.id === conversationId;
                      return (
                        <li key={conv.id}>
                          <button
                            type="button"
                            role="menuitem"
                            onClick={() => {
                              setShowRecentMenu(false);
                              if (conv.id !== conversationId) {
                                loadConversation(conv.id);
                              }
                            }}
                            className={`w-full text-left px-3 py-2 flex items-center justify-between gap-2 text-xs transition-colors cursor-pointer ${
                              isActive
                                ? 'bg-blue-50 text-blue-700 font-medium'
                                : 'text-slate-700 hover:bg-slate-50'
                            }`}
                          >
                            <div className="min-w-0 flex items-center gap-2">
                              <span
                                className={`w-1.5 h-1.5 rounded-full shrink-0 ${
                                  isActive ? 'bg-blue-600' : 'bg-slate-300'
                                }`}
                              />
                              <span className="truncate">{conv.title || 'Support Session'}</span>
                            </div>
                            <span className="text-[10px] tabular-nums text-slate-400 shrink-0">
                              {new Date(conv.updated_at).toLocaleDateString([], {
                                month: 'short',
                                day: 'numeric',
                              })}
                            </span>
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </div>
            )}
          </div>
        </div>

        {/* Message Stream */}
        <div className="flex-1 overflow-y-auto p-4 sm:p-6 space-y-6 bg-white" aria-live="polite">
          {isLoadingHistory ? (
            <div className="flex justify-center items-center h-32 text-xs text-slate-500">
              Loading conversation history...
            </div>
          ) : (
            messages.map((message) => {
              const outcome = message.metadata ? describeOutcome(message.metadata.status) : null;
              const escalation = message.escalation;
              return (
                <div
                  key={message.id}
                  className={`flex ${message.role === 'user' ? 'justify-end' : 'justify-start'}`}
                >
                  <div
                    className={`max-w-[85%] rounded-lg px-4 py-3 ${
                      message.role === 'user'
                        ? 'bg-blue-600 text-white rounded-br-none'
                        : message.isError
                          ? 'bg-red-50 text-red-800 border border-red-200 rounded-bl-none'
                          : 'bg-slate-100 text-slate-900 rounded-bl-none'
                    }`}
                  >
                    <div className="whitespace-pre-wrap text-sm leading-relaxed">
                      {message.content}
                    </div>

                    {message.metadata && outcome && message.role === 'ai' && (
                      <div className="mt-3 pt-3 border-t border-slate-200 space-y-2 text-xs">
                        <div className="flex flex-wrap gap-2">
                          <Badge color={outcome.color}>{outcome.label}</Badge>
                          <Badge color="gray">{Math.round(message.metadata.confidence * 100)}% confidence</Badge>
                        </div>

                        {message.metadata.ticket_id && (
                          <Card className="mt-2 bg-white p-2.5 text-slate-800">
                            <TicketLink ticketId={message.metadata.ticket_id} />
                            {outcome.ticketNote && <span className="block mt-1 text-slate-600">{outcome.ticketNote}</span>}
                          </Card>
                        )}

                        {!message.metadata.agent_trace && message.metadata.sources && message.metadata.sources.length > 0 && (
                          <div className="mt-2 text-slate-500">
                            <span className="font-medium">Sources: </span>
                            {message.metadata.sources.join(', ')}
                          </div>
                        )}

                        {outcome.canCreateTicket && !message.metadata.ticket_id && escalation && (
                          <div className="mt-2">
                            {escalation.state === 'created' ? (
                              <Card className="bg-white p-2.5 text-slate-800">
                                <TicketLink ticketId={escalation.ticketId} /> opened. IT support will follow up.
                              </Card>
                            ) : (
                              <div className="flex flex-wrap items-center gap-2">
                                <Button
                                  type="button"
                                  variant="secondary"
                                  className="px-3 py-1.5 text-xs"
                                  isLoading={escalation.state === 'creating'}
                                  disabled={escalation.state === 'creating'}
                                  onClick={() => handleCreateTicket(message)}
                                >
                                  Create Ticket
                                </Button>
                                {escalation.state === 'error' && (
                                  <span role="alert" className="text-red-700">{escalation.message}</span>
                                )}
                              </div>
                            )}
                          </div>
                        )}

                        {message.metadata.agent_trace && (() => {
                          const pills = getTracePipelinePills(
                            message.metadata.agent_trace,
                            message.metadata.status,
                            message.metadata.ticket_id
                          );
                          return (
                            <div className="pt-1.5">
                              <div className="flex flex-wrap items-center gap-2">
                                <button
                                  type="button"
                                  onClick={() => toggleTrace(message.id)}
                                  aria-expanded={Boolean(expandedTraces[message.id])}
                                  className="inline-flex items-center gap-1.5 text-[11px] font-medium text-blue-700 hover:text-blue-900 transition-colors py-0.5 cursor-pointer"
                                >
                                  <svg className="w-3.5 h-3.5 text-blue-600" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M9 3v2m6-2v2M9 19v2m6-2v2M5 9H3m2 6H3m18-6h-2m2 6h-2M7 19h10a2 2 0 002-2V7a2 2 0 00-2-2H7a2 2 0 00-2 2v10a2 2 0 002 2zM9 9h6v6H9V9z" />
                                  </svg>
                                  <span>Agent X-Ray</span>
                                  <svg
                                    className={`w-3 h-3 transition-transform ${expandedTraces[message.id] ? 'rotate-180' : ''}`}
                                    fill="none"
                                    viewBox="0 0 24 24"
                                    stroke="currentColor"
                                  >
                                    <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M19 9l-7 7-7-7" />
                                  </svg>
                                </button>

                                <div className="flex flex-wrap items-center gap-1.5">
                                  <span className="inline-flex items-center px-2 py-0.5 rounded bg-slate-100 text-slate-700 border border-slate-200/80 text-[11px] font-medium">
                                    {pills.intentLabel}
                                  </span>
                                  <span
                                    className={`inline-flex items-center px-2 py-0.5 rounded text-[11px] font-medium ${pills.ragClass}`}
                                  >
                                    {pills.ragLabel}
                                  </span>
                                  {pills.govPill && (
                                    <span
                                      className={`inline-flex items-center px-2 py-0.5 rounded text-[11px] font-medium ${pills.govPill.className}`}
                                    >
                                      {pills.govPill.label}
                                    </span>
                                  )}
                                </div>
                              </div>

                              {expandedTraces[message.id] && (
                                <AgentXRayPanel
                                  trace={message.metadata.agent_trace}
                                  confidence={message.metadata.confidence}
                                  fallbackSources={message.metadata.sources}
                                />
                              )}
                            </div>
                          );
                        })()}
                      </div>
                    )}
                  </div>
                </div>
              );
            })
          )}
          {isLoading && (
            <div className="flex justify-start" role="status" aria-label="Nexora is replying">
              <div className="bg-slate-100 rounded-lg px-4 py-3 rounded-bl-none flex space-x-2">
                <div className="w-2 h-2 bg-slate-400 rounded-full animate-bounce"></div>
                <div className="w-2 h-2 bg-slate-400 rounded-full animate-bounce delay-75"></div>
                <div className="w-2 h-2 bg-slate-400 rounded-full animate-bounce delay-150"></div>
              </div>
            </div>
          )}
          <div ref={messagesEndRef} />
        </div>

        {/* Quick-Start IT Scenario Cards (Empty Chat State) */}
        {!isLoadingHistory && !isLoading && !messages.some((m) => m.role === 'user') && (
          <div className="px-4 sm:px-6 pb-4 bg-white">
            <p className="text-[11px] font-semibold uppercase tracking-wider text-slate-400 mb-2.5">
              Quick-Start Scenarios
            </p>
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              {QUICK_START_SCENARIOS.map((scenario) => (
                <button
                  key={scenario.title}
                  type="button"
                  onClick={() => sendMessageText(scenario.prompt)}
                  className="text-left p-3.5 rounded-lg border border-slate-200/90 bg-white hover:border-blue-300 hover:bg-blue-50/40 transition-colors cursor-pointer space-y-1.5"
                >
                  <span className="inline-block bg-blue-50 text-blue-700 border border-blue-200/80 text-[10px] font-semibold uppercase tracking-wider px-2 py-0.5 rounded">
                    {scenario.category}
                  </span>
                  <p className="text-xs font-semibold text-[#0F172A]">{scenario.title}</p>
                  <p className="text-[11px] text-slate-500 leading-relaxed">{scenario.prompt}</p>
                </button>
              ))}
            </div>
          </div>
        )}

        {/* Input Bar */}
        <div className="p-4 bg-white border-t border-slate-200">
          <form onSubmit={handleSubmit} className="flex space-x-4">
            <label htmlFor="chat-message" className="sr-only">Describe your IT issue</label>
            <input
              id="chat-message"
              type="text"
              value={input}
              maxLength={MAX_MESSAGE_LENGTH}
              autoComplete="off"
              onChange={(e) => setInput(e.target.value)}
              placeholder="Type your issue here..."
              className="flex-1 appearance-none block w-full px-4 py-2.5 border border-slate-200 rounded-md bg-white text-slate-900 placeholder:text-slate-400 caret-slate-900 focus:outline-none focus:ring-2 focus:ring-blue-600/20 focus:border-blue-600 sm:text-sm"
              disabled={isLoading || isLoadingHistory}
            />
            <Button type="submit" isLoading={isLoading} disabled={isLoadingHistory} className="px-6 py-3 shrink-0">
              Send
            </Button>
          </form>
        </div>
      </div>
    </div>
  );
}

export default function ChatPage() {
  return (
    <Suspense
      fallback={
        <div className="flex h-[calc(100vh-4rem)] items-center justify-center bg-white">
          <LoadingSpinner />
        </div>
      }
    >
      <ChatContent />
    </Suspense>
  );
}
