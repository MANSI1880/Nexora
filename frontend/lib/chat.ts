import { apiClient } from './api';
import {
  ChatRequest,
  ChatResponse,
  EscalationRequest,
  EscalationResponse,
  ChatMessageItem,
  ConversationSummary,
} from '../types/api';

export const chatApi = {
  sendMessage: async (
    message: string,
    conversation_id?: string,
    client_message_id?: string
  ): Promise<ChatResponse> => {
    const payload: ChatRequest = { message };
    if (conversation_id) {
      payload.conversation_id = conversation_id;
    }
    if (client_message_id) {
      payload.client_message_id = client_message_id;
    }
    const response = await apiClient.post<ChatResponse>('/api/chat', payload);
    return response.data;
  },

  getHistory: async (
    conversation_id: string,
    limit: number = 50,
    offset: number = 0
  ): Promise<ChatMessageItem[]> => {
    const response = await apiClient.get<ChatMessageItem[]>('/api/chat/history', {
      params: { conversation_id, limit, offset },
    });
    return response.data;
  },

  getConversations: async (
    limit: number = 20,
    offset: number = 0
  ): Promise<ConversationSummary[]> => {
    const response = await apiClient.get<ConversationSummary[]>('/api/chat/conversations', {
      params: { limit, offset },
    });
    return response.data;
  },

  deleteConversation: async (conversation_id: string): Promise<void> => {
    await apiClient.delete(`/api/chat/conversations/${conversation_id}`);
  },

  // The employee's explicit "Create Ticket" action. The backend returns the existing ticket
  // (duplicate: true) if the same message was escalated moments ago, so a retry is safe.
  escalate: async (message: string, assistantResponse?: string): Promise<EscalationResponse> => {
    const payload: EscalationRequest = { message };
    if (assistantResponse) {
      payload.assistant_response = assistantResponse;
    }
    const response = await apiClient.post<EscalationResponse>('/api/chat/escalate', payload);
    return response.data;
  },
};
