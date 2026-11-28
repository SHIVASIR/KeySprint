import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiRequest, clearCsrfToken } from '../api/client';

describe('Cross-Origin CSRF & API Client Security', () => {
  beforeEach(() => {
    clearCsrfToken();
    document.cookie = 'ks_csrf=; Max-Age=0; path=/';
  });

  it('captures X-CSRF-Token from response headers without relying on document.cookie', async () => {
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes('/api/v1/auth/login')) {
        return Promise.resolve(
          new Response(JSON.stringify({ id: 'u1', username: 'alice' }), {
            status: 200,
            headers: { 'X-CSRF-Token': 'header-csrf-token-123' },
          })
        );
      }
      if (url.includes('/api/v1/profile')) {
        const headers = new Headers(init?.headers);
        expect(headers.get('X-CSRF-Token')).toBe('header-csrf-token-123');
        expect(init?.credentials).toBe('include');
        return Promise.resolve(
          new Response(JSON.stringify({ bio: 'updated' }), { status: 200 })
        );
      }
      return Promise.resolve(new Response('{}', { status: 200 }));
    });
    vi.stubGlobal('fetch', fetchMock);

    await apiRequest('/api/v1/auth/login', {
      method: 'POST',
      body: JSON.stringify({ identifier: 'alice', password: 'password123' }),
    });

    // document.cookie intentionally empty (cross-origin environment)
    expect(document.cookie).toBe('');

    const updated = await apiRequest<{ bio: string }>('/api/v1/profile', {
      method: 'PATCH',
      body: JSON.stringify({ bio: 'updated' }),
    });
    expect(updated.bio).toBe('updated');
  });

  it('bootstraps CSRF via /api/v1/auth/csrf if memory token and cookie are absent', async () => {
    const fetchMock = vi.fn().mockImplementation((input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes('/api/v1/auth/csrf')) {
        return Promise.resolve(
          new Response(JSON.stringify({ csrf_token: 'bootstrapped-csrf-456' }), {
            status: 200,
            headers: { 'X-CSRF-Token': 'bootstrapped-csrf-456' },
          })
        );
      }
      if (url.includes('/api/v1/results')) {
        const headers = new Headers(init?.headers);
        expect(headers.get('X-CSRF-Token')).toBe('bootstrapped-csrf-456');
        return Promise.resolve(new Response(JSON.stringify({ id: 'res-1' }), { status: 201 }));
      }
      return Promise.resolve(new Response('{}', { status: 200 }));
    });
    vi.stubGlobal('fetch', fetchMock);

    const saved = await apiRequest<{ id: string }>('/api/v1/results', {
      method: 'POST',
      body: JSON.stringify({ client_record_id: 'rec-1' }),
    });
    expect(saved.id).toBe('res-1');
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });
});
