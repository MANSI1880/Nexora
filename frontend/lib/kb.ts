import { apiClient } from './api';
import { KbDocumentsResponse, KbUploadResponse } from '../types/api';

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
};
