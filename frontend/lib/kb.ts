import { apiClient } from './api';
import { KbDocumentsResponse, KbUploadResponse } from '../types/api';

export interface KbSearchMatch {
  source: string;
  snippet: string;
}

export interface KbSearchResponse {
  matches: KbSearchMatch[];
}

export interface KbSuggestFixRequest {
  title: string;
  description: string;
  status: string;
}

export interface KbSuggestFixResponse {
  steps: string[];
  policy_used: string | null;
}

export const kbApi = {
  getDocuments: async (): Promise<KbDocumentsResponse> => {
    const response = await apiClient.get<KbDocumentsResponse>('/api/kb/documents');
    return response.data;
  },

  uploadPolicy: async (file: File): Promise<KbUploadResponse> => {
    const formData = new FormData();
    formData.append('file', file);
    const response = await apiClient.post<KbUploadResponse>('/api/kb/upload', formData, {
      headers: {
        'Content-Type': 'multipart/form-data',
      },
    });
    return response.data;
  },

  search: async (query: string, limit = 2): Promise<KbSearchResponse> => {
    const response = await apiClient.get<KbSearchResponse>('/api/kb/search', {
      params: { q: query, limit },
    });
    return response.data;
  },

  suggestFix: async (payload: KbSuggestFixRequest): Promise<KbSuggestFixResponse> => {
    const response = await apiClient.post<KbSuggestFixResponse>('/api/kb/suggest-fix', payload);
    return response.data;
  },
};
