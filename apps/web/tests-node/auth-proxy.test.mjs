/**
 * The same-origin auth proxy, and what it lets through.
 *
 * learnhouse#87 named two droppers for one fault, and this is the half that
 * is not in the browser: the proxy copied `content-type` and nothing else, so
 * a rate-limited or unavailable response arrived with its sentence but
 * without the number saying how long to wait. The sign-in page then had
 * nothing to put in the retry hint.
 *
 * These rows drive the real route handler with a stubbed backend `fetch`,
 * and read the response it builds.
 */
import { after, test } from 'node:test'
import assert from 'node:assert/strict'

import { load } from './load-tsx.mjs'

const TESTS_WRITTEN = 5
let ran = 0
const t = (name, fn) => {
  ran += 1
  test(name, fn)
}
after(() => {
  assert.equal(
    ran,
    TESTS_WRITTEN,
    `${ran} of ${TESTS_WRITTEN} rows ran. Deleting a row is how a pin quietly stops pinning — change the count on purpose.`
  )
})

/** Just enough of NextResponse: real headers, and a cookie jar we can read. */
class FakeResponse {
  constructor(body, init = {}) {
    this.body = body
    this.status = init.status ?? 200
    this.statusText = init.statusText ?? ''
    this.headers = new Headers()
    this.jar = new Map()
    this.cookies = {
      set: (name, value, opts) => this.jar.set(name, { value, opts }),
      delete: (name) => this.jar.set(name, { deleted: true }),
    }
  }
  static json(data, init) {
    const r = new FakeResponse(JSON.stringify(data), init)
    r.headers.set('content-type', 'application/json')
    return r
  }
}

const route = load('app/api/auth/[...path]/route.ts', {
  'next/server': { NextResponse: FakeResponse },
  'next/headers': { cookies: async () => ({ get: () => undefined }) },
  '@services/config/config': {
    getConfig: (k) =>
      k === 'NEXT_PUBLIC_LEARNHOUSE_BACKEND_URL' ? 'http://backend.test' : undefined,
  },
})

/** A POST to `/api/auth/<path>`, answered by `backend`. */
async function proxy(path, backend) {
  const seen = []
  globalThis.fetch = async (url, init) => {
    seen.push({ url, init })
    return new Response(backend.body, { status: backend.status, headers: backend.headers })
  }
  const request = {
    url: `https://academy.example.com/api/auth/${path}`,
    nextUrl: { pathname: `/api/auth/${path}`, searchParams: new URLSearchParams() },
    method: 'POST',
    headers: new Headers({ 'content-type': 'application/json' }),
    json: async () => ({}),
    cookies: { get: () => undefined },
  }
  const response = await route.POST(request)
  return { response, seen }
}

const OUTAGE = {
  status: 503,
  body: JSON.stringify({ detail: 'Service temporarily unavailable. Please try again in a minute.' }),
  headers: { 'content-type': 'application/json', 'retry-after': '60' },
}

t('it forwards Retry-After, which is the only place a string refusal carries it', async () => {
  const { response } = await proxy('login', OUTAGE)
  assert.equal(
    response.headers.get('retry-after'),
    '60',
    'the number is gone, so the sign-in page has no hint to show — this is #87 half two'
  )
})

t('it still forwards the body and the status', async () => {
  const { response } = await proxy('login', OUTAGE)
  assert.equal(response.status, 503)
  assert.match(response.body, /Service temporarily unavailable/)
  assert.equal(response.headers.get('content-type'), 'application/json')
})

t('it invents no Retry-After when the backend sent none', async () => {
  const { response } = await proxy('login', {
    status: 401,
    body: JSON.stringify({ detail: { code: 'INVALID_CREDENTIALS', message: 'no' } }),
    headers: { 'content-type': 'application/json' },
  })
  assert.equal(response.headers.get('retry-after'), null)
})

t('a verification that carries no tokens writes no session cookie', async () => {
  // #85's premise: the cookies are the only honest signal a session exists.
  const { response } = await proxy('verify-email', {
    status: 200,
    body: JSON.stringify({ message: 'ok', user: {}, tokens: null }),
    headers: { 'content-type': 'application/json' },
  })
  assert.deepEqual([...response.jar.keys()], [], 'signed them in on a refusal')
})

t('a verification that carries tokens does write them', async () => {
  const { response } = await proxy('verify-email', {
    status: 200,
    body: JSON.stringify({ message: 'ok', user: {}, tokens: { access_token: 'a', refresh_token: 'r' } }),
    headers: { 'content-type': 'application/json' },
  })
  const names = [...response.jar.keys()]
  assert.ok(names.includes('LH_session'), `no session marker written: ${names.join(' ')}`)
})
