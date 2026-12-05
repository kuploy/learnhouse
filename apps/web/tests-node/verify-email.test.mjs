/**
 * What a learner reads after confirming their email address.
 *
 * learnhouse#85: the page believed verification always signs you in. It said
 * "Email verified", waited 1.2 seconds and moved them to the home page, where
 * they arrived signed out with nothing on screen telling them why. The org
 * had Academy passwords off, so the API withheld the session on purpose (#58).
 * learnhouse#84 asked the same page to say so plainly.
 *
 * The thing that broke is which branch runs, so these rows mount the real
 * page in a DOM, let its effect run against a stubbed `fetch`, and read the
 * markup it settles on. `t` returns its key, so a row says WHICH string the
 * page chose.
 */
import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'

import { load, React, nodeRequire, i18nStub, iconStub, readable } from './load-tsx.mjs'

const TESTS_WRITTEN = 6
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

const { Window } = nodeRequire('happy-dom')
const { createRoot } = nodeRequire('react-dom/client')
const { act } = nodeRequire('react')

let win
before(() => {
  win = new Window({
    url: 'https://academy.example.com/auth/verify-email?token=tok&user=u1&org=o1',
  })
  for (const key of [
    'window', 'document', 'navigator', 'location', 'HTMLElement', 'Element', 'Node',
    'Event', 'CustomEvent', 'MessageChannel', 'getComputedStyle',
    'requestAnimationFrame', 'cancelAnimationFrame', 'localStorage', 'SVGElement',
  ]) {
    if (win[key] !== undefined) globalThis[key] = win[key]
  }
  globalThis.IS_REACT_ACT_ENVIRONMENT = true
})

const analytics = { track: () => {} }

const stubs = () => ({
  'react-i18next': i18nStub,
  'lucide-react': iconStub,
  // `__esModule` matters: without it the transpiler's interop wraps the stub
  // again and the default import arrives as an object, not a component.
  'next/link': {
    __esModule: true,
    default: ({ href, children, ...rest }) => React.createElement('a', { href, ...rest }, children),
  },
  'next/navigation': {
    useSearchParams: () => new URLSearchParams('token=tok&user=u1&org=o1'),
  },
  '@services/analytics': {
    // Stable, for the same reason `t` is — see `i18nStub`.
    useLHAnalytics: () => analytics,
    AnalyticsEvent: { EmailVerificationCompleted: 'EmailVerificationCompleted' },
  },
  '@components/Auth/AuthLayout': {
    __esModule: true,
    default: ({ children }) => React.createElement('main', null, children),
  },
})

/**
 * Answer the one call the page makes, mount it, and return what it rendered.
 * `body` is the JSON the verify-email endpoint replies with — the real
 * `verifyEmail()` reads it, so what `signedIn` means is pinned here too.
 */
async function verified(status, body) {
  const calls = []
  globalThis.fetch = async (url, init) => {
    calls.push({ url, init })
    return new Response(JSON.stringify(body), {
      status,
      headers: { 'content-type': 'application/json' },
    })
  }
  const navigated = []
  Object.defineProperty(win.location, 'assign', {
    configurable: true,
    value: (to) => navigated.push(to),
  })

  const Page = load('app/auth/verify-email/verify-email.tsx', stubs()).default
  const host = win.document.createElement('div')
  win.document.body.appendChild(host)
  const root = createRoot(host)
  await act(async () => {
    root.render(React.createElement(Page, { org: { id: 1, slug: 'academy' } }))
  })
  // Let the awaited fetch and the state it sets flush.
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0))
  })

  const html = readable(host.innerHTML)
  return { html, calls, navigated, root, host }
}

// ── #85: verified, but no session came with it ───────────────────────────────

t('a verification with no session does not send them to the home page', async () => {
  const { navigated } = await verified(200, { message: 'ok', user: {}, tokens: null })
  assert.deepEqual(
    navigated,
    [],
    'sent them to `/` with no session, which is the whole of #85 — they arrive signed out'
  )
})

t('it says plainly how to sign in from now on', async () => {
  const { html } = await verified(200, { message: 'ok', user: {}, tokens: null })
  assert.ok(
    html.includes('auth.verified_use_site_sign_in'),
    `nothing on screen tells them what to do next:\n${html}`
  )
  assert.ok(
    !html.includes('auth.email_verified_message'),
    'the old "you can now sign in to your account" is still there, and it is not true here'
  )
})

t('its only button goes to the sign-in page', async () => {
  const { html } = await verified(200, { message: 'ok', user: {}, tokens: null })
  const hrefs = [...html.matchAll(/href="([^"]*)"/g)].map((m) => m[1])
  assert.ok(hrefs.length > 0, 'no link at all')
  assert.deepEqual(
    [...new Set(hrefs)],
    ['/login'],
    `a link still points at the home page: ${hrefs.join(' ')}`
  )
})

// ── the half that still works ────────────────────────────────────────────────

t('a verification that does sign them in still goes into the app', async () => {
  const { html, navigated } = await verified(200, {
    message: 'ok',
    user: {},
    tokens: { access_token: 'a', refresh_token: 'r' },
  })
  assert.ok(html.includes('auth.email_verified_message'), html)
  assert.ok(!html.includes('auth.verified_use_site_sign_in'), 'told a signed-in learner to go and sign in')
  await new Promise((r) => setTimeout(r, 1400))
  assert.deepEqual(navigated, ['/'], 'a session came and the page did not use it')
})

t('a refused verification shows the sentence the API wrote', async () => {
  // Measured live on 2026-12-02: /api/auth/verify-email answers
  // 400 {"detail":"Invalid or expired verification token"} — a STRING.
  const sentence = 'Invalid or expired verification token'
  const { html, navigated } = await verified(400, { detail: sentence })
  assert.ok(html.includes(sentence), `the API's wording is not on screen:\n${html}`)
  assert.deepEqual(navigated, [], 'navigated away from a failure')
})

t('it asks the same-origin proxy, so the cookies can be mirrored', async () => {
  const { calls } = await verified(200, { message: 'ok', user: {}, tokens: null })
  assert.equal(calls.length, 1)
  assert.equal(calls[0].url, '/api/auth/verify-email')
  assert.equal(calls[0].init.credentials, 'include')
})
