// One fetch wrapper for every screen: same timeout, same error shape.
// - Caller cancel (AbortController) rethrows the browser's AbortError so callers can ignore it.
// - Everything else becomes ApiError with a code: 'timeout' | 'network' | 'bad_response' | the server's `error` value.
export class ApiError extends Error {
  constructor(message, {status = 0, code = ''} = {}) {
    super(message || '요청을 완료하지 못했습니다.');
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.serverMessage = message || '';
  }
}

export async function apiFetch(path, {signal, body, timeoutMs = 40000} = {}) {
  const controller = new AbortController();
  let timedOut = false;
  const timer = setTimeout(() => { timedOut = true; controller.abort(); }, timeoutMs);
  const forward = () => controller.abort();
  if (signal) { if (signal.aborted) controller.abort(); else signal.addEventListener('abort', forward, {once: true}); }
  const interrupted = error => {
    if (timedOut) return new ApiError('', {code: 'timeout'});
    if (error?.name === 'AbortError') return error;
    return null;
  };
  try {
    let response;
    try {
      response = await fetch(path, {
        signal: controller.signal, cache: 'no-store',
        ...(body === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})
      });
    } catch (error) {
      throw interrupted(error) || new ApiError('', {code: 'network'});
    }
    let data;
    try { data = await response.json(); }
    catch (error) { throw interrupted(error) || new ApiError('', {status: response.status, code: 'bad_response'}); }
    if (!response.ok) throw new ApiError(typeof data?.message === 'string' ? data.message : '', {status: response.status, code: String(data?.error || 'http_' + response.status)});
    return data;
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', forward);
  }
}

export async function readDuringStartup(path, {signal} = {}) {
  for (const delay of [0, 400, 1000, 2000]) {
    if (delay) await new Promise(resolve => setTimeout(resolve, delay));
    signal?.throwIfAborted();
    try {
      return await apiFetch(path, {signal, timeoutMs: 8000});
    } catch (error) {
      if (error.status !== 503 || delay === 2000) throw error;
    }
  }
}
