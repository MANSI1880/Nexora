'use client';

import React, { useState, useRef, useEffect, useCallback, Suspense } from 'react';
import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { chatApi } from '@/lib/chat';
import { describeApiError } from '@/lib/apiErrors';
import { describeOutcome } from '@/lib/chatOutcome';
import { ChatResponse, ConversationSummary } from '@/types/api';
import { Button } from '@/components/ui/Button';
import { Badge } from '@/components/ui/Badge';
import { Card } from '@/components/ui/Card';
import { LoadingSpinner } from '@/components/ui/LoadingSpinner';

const MAX_MESSAGE_LENGTH = 4000;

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

  const [messages, setMessages] = useState<Message[]>([WELCOME_MESSAGE]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [showHistory, setShowHistory] = useState(false);
  const [input, setInput] = useState('');
  const [isLoading, setIsLoading] = useState(false);
  const [isLoadingHistory, setIsLoadingHistory] = useState(false);
  const messagesEndRef = useRef<HTMLDivElement>(null);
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

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!input.trim() || isLoading) return;

    const userText = input.trim();
    const clientMessageId = `msg-${Date.now()}-${Math.random().toString(36).slice(2, 9)}`;
    const userMessage: Message = {
      id: Date.now().toString(),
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
      }

      const aiMessage: Message = {
        id: (Date.now() + 1).toString(),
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
        id: (Date.now() + 1).toString(),
        role: 'ai',
        content: describeApiError(err, 'Unable to connect to Nexora. Please try again.').message,
        isError: true,
      };
      setMessages((prev) => [...prev, errorMessage]);
    } finally {
      setIsLoading(false);
    }
  };

  const handleCreateTicket = async (message: Message) => {
    if (!message.requestMessage || escalating.current.has(message.id)) return;
    if (message.escalation?.state === 'creating' || message.escalation?.state === 'created') return;
    escalating.current.add(message.id);
    updateMessage(message.id, { escalation: { state: 'creating' } });
    try {
      const result = await chatApi.escalate(message.requestMessage, message.content);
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
    <div className="flex h-[calc(100vh-4rem)] bg-white max-w-6xl mx-auto border-x border-gray-200 shadow-sm overflow-hidden">
      {/* Conversation Sidebar (Collapsible on mobile) */}
      <aside
        className={`${
          showHistory ? 'block' : 'hidden'
        } md:flex flex-col w-72 border-r border-gray-200 bg-gray-50/70 shrink-0 z-20`}
      >
        <div className="p-3 border-b border-gray-200 flex items-center justify-between">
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
            className="md:hidden ml-2 p-1 text-gray-500 hover:text-gray-700"
            aria-label="Close conversation list"
          >
            &times;
          </button>
        </div>

        <div className="flex-1 overflow-y-auto p-2 space-y-1">
          <div className="px-2 py-1 text-xs font-semibold text-gray-500 uppercase tracking-wider">
            Recent Chats
          </div>
          {conversations.length === 0 ? (
            <p className="px-3 py-4 text-xs text-gray-400 text-center">No past conversations</p>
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
                      ? 'bg-blue-100/70 text-blue-900 font-medium'
                      : 'hover:bg-gray-200/60 text-gray-700'
                  }`}
                >
                  <div className="truncate mr-2 flex-1">
                    <p className="truncate font-medium">{conv.title || 'Support Session'}</p>
                    <p className="text-[10px] text-gray-500 truncate">
                      {new Date(conv.updated_at).toLocaleDateString([], { month: 'short', day: 'numeric' })}
                    </p>
                  </div>
                  <button
                    type="button"
                    title="Delete chat"
                    onClick={(e) => handleDeleteConversation(conv.id, e)}
                    className="opacity-0 group-hover:opacity-100 text-gray-400 hover:text-red-600 transition-opacity p-1"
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
        <div className="px-4 py-3 border-b border-gray-200 flex items-center justify-between bg-white shrink-0">
          <div className="flex items-center space-x-2 truncate">
            <button
              type="button"
              onClick={() => setShowHistory(!showHistory)}
              className="md:hidden p-1.5 rounded-md text-gray-500 hover:bg-gray-100"
              aria-label="Toggle conversations"
            >
              <svg className="w-5 h-5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2" d="M4 6h16M4 12h16M4 18h16" />
              </svg>
            </button>
            <div className="truncate">
              <h2 className="text-sm font-semibold text-gray-900 truncate">
                {activeTitle || 'Nexora IT Support Desk'}
              </h2>
              <p className="text-xs text-gray-500">Autonomous IT Service Desk</p>
            </div>
          </div>
          <Button
            type="button"
            variant="secondary"
            onClick={handleNewChat}
            className="text-xs px-3 py-1.5"
          >
            New Session
          </Button>
        </div>

        {/* Message Stream */}
        <div className="flex-1 overflow-y-auto p-4 sm:p-6 space-y-6" aria-live="polite">
          {isLoadingHistory ? (
            <div className="flex justify-center items-center h-32 text-xs text-gray-500">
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
                          : 'bg-gray-100 text-gray-900 rounded-bl-none'
                    }`}
                  >
                    <div className="whitespace-pre-wrap text-sm leading-relaxed">
                      {message.content}
                    </div>

                    {message.metadata && outcome && message.role === 'ai' && (
                      <div className="mt-3 pt-3 border-t border-gray-200 space-y-2 text-xs">
                        <div className="flex flex-wrap gap-2">
                          <Badge color={outcome.color}>{outcome.label}</Badge>
                          <Badge color="gray">{Math.round(message.metadata.confidence * 100)}% confidence</Badge>
                        </div>

                        {message.metadata.ticket_id && (
                          <Card className="mt-2 bg-white/80 p-2 text-gray-800">
                            <TicketLink ticketId={message.metadata.ticket_id} />
                            {outcome.ticketNote && <span className="block mt-1 text-gray-600">{outcome.ticketNote}</span>}
                          </Card>
                        )}

                        {message.metadata.sources && message.metadata.sources.length > 0 && (
                          <div className="mt-2 text-gray-500">
                            <span className="font-medium">Sources: </span>
                            {message.metadata.sources.join(', ')}
                          </div>
                        )}

                        {outcome.canCreateTicket && !message.metadata.ticket_id && escalation && (
                          <div className="mt-2">
                            {escalation.state === 'created' ? (
                              <Card className="bg-white/80 p-2 text-gray-800">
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
                      </div>
                    )}
                  </div>
                </div>
              );
            })
          )}
          {isLoading && (
            <div className="flex justify-start" role="status" aria-label="Nexora is replying">
              <div className="bg-gray-100 rounded-lg px-4 py-3 rounded-bl-none flex space-x-2">
                <div className="w-2 h-2 bg-gray-400 rounded-full animate-bounce"></div>
                <div className="w-2 h-2 bg-gray-400 rounded-full animate-bounce delay-75"></div>
                <div className="w-2 h-2 bg-gray-400 rounded-full animate-bounce delay-150"></div>
              </div>
            </div>
          )}
          <div ref={messagesEndRef} />
        </div>

        {/* Input Bar */}
        <div className="p-4 bg-white border-t border-gray-200">
          <form onSubmit={handleSubmit} className="flex space-x-4">
            <label htmlFor="chat-message" className="sr-only">Describe your IT issue</label>
            <input
              id="chat-message"
              type="text"
              value={input}
              maxLength={MAX_MESSAGE_LENGTH}
              onChange={(e) => setInput(e.target.value)}
              placeholder="Type your issue here..."
              className="flex-1 appearance-none block w-full px-4 py-3 border border-gray-300 rounded-lg shadow-sm placeholder-gray-400 focus:outline-none focus:ring-blue-500 focus:border-blue-500 sm:text-sm"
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
