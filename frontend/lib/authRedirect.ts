// Endpoints where a 401 means "wrong credentials", not "session expired".
const CREDENTIAL_ENDPOINTS = ['/api/auth/login', '/api/auth/register'];

export function shouldRedirectOnUnauthorized(status: number | undefined, requestUrl: string | undefined): boolean {
  if (status !== 401) return false;
  const path = (requestUrl ?? '').split('?')[0];
  return !CREDENTIAL_ENDPOINTS.some((endpoint) => path.endsWith(endpoint));
}
