/**
 * One reader for every refusal the auth API sends back.
 *
 * FastAPI writes `detail` two different ways and the difference is invisible
 * at the call site:
 *
 *   HTTPException(401, detail={"code": "...", "message": "..."})   -> an object
 *   HTTPException(503, detail="Service temporarily unavailable")   -> a string
 *
 * The sign-in path used to read `data.detail || data` and then ask for
 * `.code` and `.message`. On a string both are `undefined`, so a worded
 * refusal became "Login failed" — the same words a wrong password gives
 * (learnhouse#87). Sign-up and password reset never had the bug because they
 * print `detail` directly.
 *
 * So a string `detail` IS the message here. The code is only ever used to
 * pick an icon, a colour and a retry hint, so a string gets one derived from
 * the status rather than a cliff into the generic wording.
 *
 * `retry_after` is seconds. An object body may carry it; a string body cannot,
 * and for those the number lives in the `Retry-After` response header — which
 * the Next auth proxy has to forward for this to see anything
 * (`app/api/auth/[...path]/route.ts`).
 */

export interface AuthError {
  code: string
  message: string
  email?: string
  retry_after?: number
}

/** The code a string `detail` gets, by status. Drives icon and colour only. */
function codeForStatus(status: number): string {
  if (status === 429) return 'RATE_LIMITED'
  if (status === 503) return 'SERVICE_UNAVAILABLE'
  return 'REQUEST_REFUSED'
}

function toSeconds(value: unknown): number | undefined {
  const n = typeof value === 'string' ? Number(value) : value
  return typeof n === 'number' && Number.isFinite(n) && n > 0 ? n : undefined
}

/**
 * Read a failed auth response into the shape the pages render.
 *
 * `body` is the parsed JSON, `retryAfterHeader` the `Retry-After` header value
 * when the response carried one.
 */
export function normalizeAuthError(
  status: number,
  body: unknown,
  retryAfterHeader?: string | null
): AuthError {
  const detail = (body as any)?.detail
  const headerRetry = toSeconds(retryAfterHeader)

  // A string detail IS the sentence the API wrote for the learner.
  if (typeof detail === 'string' && detail.trim() !== '') {
    return {
      code: codeForStatus(status),
      message: detail,
      retry_after: headerRetry,
    }
  }

  const data = (detail && typeof detail === 'object' ? detail : body) as any
  const message =
    typeof data?.message === 'string' && data.message.trim() !== ''
      ? data.message
      : ''

  return {
    code: typeof data?.code === 'string' && data.code ? data.code : codeForStatus(status),
    // Empty means "we have nothing better than the page's own wording", and
    // the page falls back to its generic string. Never invent one here.
    message,
    email: typeof data?.email === 'string' ? data.email : undefined,
    retry_after: toSeconds(data?.retry_after) ?? headerRetry,
  }
}

/**
 * Read the JSON `signIn` puts in `error` back into an AuthError.
 *
 * AuthContext stringifies a normalizeAuthError result, so the happy path is a
 * parse. The fallbacks are for anything else that lands in that field — a
 * next-auth style bare string, or nothing at all.
 */
export function parseSignInError(raw: unknown): AuthError {
  if (typeof raw !== 'string' || raw.trim() === '') {
    return { code: 'UNKNOWN_ERROR', message: '' }
  }

  try {
    const parsed = JSON.parse(raw)
    if (parsed && typeof parsed === 'object') {
      return {
        code: typeof parsed.code === 'string' && parsed.code ? parsed.code : 'UNKNOWN_ERROR',
        message: typeof parsed.message === 'string' ? parsed.message : '',
        email: typeof parsed.email === 'string' ? parsed.email : undefined,
        retry_after: toSeconds(parsed.retry_after),
      }
    }
  } catch {
    // Not JSON — fall through to the bare-string reading below.
  }

  for (const code of ['EMAIL_NOT_VERIFIED', 'ACCOUNT_LOCKED', 'RATE_LIMITED']) {
    if (raw.includes(code)) return { code, message: '' }
  }
  return { code: 'UNKNOWN_ERROR', message: '' }
}
