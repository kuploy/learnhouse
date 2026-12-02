/**
 * What a learner reads when the sign-in door says no.
 *
 * learnhouse#83 and #87 were both "which branch runs": the page had the
 * API's own sentence in hand and rendered "Login failed" or "Wrong email or
 * password" instead. A test that greps the source for a string cannot see
 * that, so every row here walks the real chain —
 *
 *   the response the API sent
 *     -> normalizeAuthError        (AuthContext does this)
 *     -> JSON.stringify            (AuthContext returns it in `error`)
 *     -> parseSignInError          (login.tsx does this)
 *     -> SignInRefusalBar          (rendered to markup)
 *
 * — and reads the markup. The bodies are the shapes the live API answers
 * with, measured against academy.gokagny.com on 2026-12-02:
 *   /api/auth/login 401 -> {"detail":{"code":"INVALID_CREDENTIALS","message":"Incorrect Email or password"}}
 *   rate limiter    503 -> {"detail":"Service temporarily unavailable. Please try again in a minute."}
 *
 * `t` returns its key, so a row says WHICH string was chosen. The icons are
 * stubbed to `<i data-icon="Name">`: the name is the component's choice, the
 * markup around it is the stub's.
 */
import { after, test } from 'node:test'
import assert from 'node:assert/strict'

import { load, React, readable, renderToStaticMarkup, i18nStub, iconStub } from './load-tsx.mjs'

const TESTS_WRITTEN = 14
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

const { normalizeAuthError, parseSignInError } = load('services/auth/authErrors.ts')
const SignInRefusalBar = load('components/Auth/SignInRefusalBar.tsx', {
  'react-i18next': i18nStub,
  'lucide-react': iconStub,
}).default

/** The whole browser path, from the API's response to the markup on screen. */
function refusalMarkup(status, body, { retryAfterHeader = null, ...barProps } = {}) {
  const error = JSON.stringify(normalizeAuthError(status, body, retryAfterHeader))
  const refusal = parseSignInError(error)
  return {
    refusal,
    html: readable(
      renderToStaticMarkup(
      React.createElement(SignInRefusalBar, {
        refusal,
        verificationResent: false,
        isResendingVerification: false,
        onResend: () => {},
        onDismiss: () => {},
        ...barProps,
      })
      )
    ),
  }
}

const GENERIC = 'auth.wrong_email_password'

/**
 * How many sentences the bar put on screen. A refusal the API worded gets
 * ONE: when the "nothing of our own to say" branch stopped excluding the
 * worded codes, the bar rendered the worded line AND the generic one beside
 * it, and no row that only looked for its own key could see it.
 */
const sentences = (html) => html.split('text-sm font-medium').length - 1

// ── #87: a refusal whose `detail` is a plain string ──────────────────────────

t('a 503 the API worded is not reported as a failed login', () => {
  const { html } = refusalMarkup(503, {
    detail: 'Service temporarily unavailable. Please try again in a minute.',
  })
  assert.ok(
    !html.includes(GENERIC),
    'the generic wording is back: a service outage reads as a wrong password, which is #87'
  )
  assert.ok(html.includes('auth.service_unavailable'), html)
  assert.ok(html.includes('data-icon="Clock"'), 'an outage should not wear the warning triangle')
  assert.equal(sentences(html), 1, `two sentences in one bar: ${html}`)
})

t('the retry hint comes from the Retry-After header for a string detail', () => {
  const { refusal, html } = refusalMarkup(
    503,
    { detail: 'Service temporarily unavailable. Please try again in a minute.' },
    { retryAfterHeader: '90' }
  )
  assert.equal(refusal.retry_after, 90)
  assert.ok(
    html.includes('auth.try_again_in(minutes=2)'),
    'no retry hint rendered, so forwarding the header through the proxy bought nothing'
  )
})

t('a string detail with no header renders no retry hint', () => {
  const { html } = refusalMarkup(503, { detail: 'Service temporarily unavailable.' })
  assert.ok(!html.includes('auth.try_again_in'), 'invented a retry hint from nothing')
})

t('a 429 keeps its own wording and its hint', () => {
  const { html } = refusalMarkup(
    429,
    { detail: 'Too many attempts. Please slow down.' },
    { retryAfterHeader: '45' }
  )
  assert.ok(html.includes('auth.rate_limited'), html)
  assert.ok(html.includes('auth.try_again_in(minutes=1)'), 'a 45-second wait must round up to 1')
  assert.ok(!html.includes(GENERIC), html)
  assert.equal(sentences(html), 1, `two sentences in one bar: ${html}`)
})

t('a refusal we have no wording for shows the sentence the API sent', () => {
  const sentence = 'Sign-in is closed for maintenance until 14:00.'
  const { refusal, html } = refusalMarkup(403, { detail: sentence })
  assert.equal(refusal.code, 'REQUEST_REFUSED')
  assert.ok(html.includes(sentence), 'the API wrote a sentence and the page dropped it')
  assert.ok(!html.includes(GENERIC), html)
})

// ── #83: a refusal whose `detail` is an object ───────────────────────────────

t('a wrong password shows the API message, not the page\'s own', () => {
  const { html } = refusalMarkup(401, {
    detail: { code: 'INVALID_CREDENTIALS', message: 'Incorrect Email or password' },
  })
  assert.ok(html.includes('Incorrect Email or password'), html)
  assert.ok(!html.includes(GENERIC), 'the precise refusal was replaced by the generic one, which is #83')
})

t('the Academy-password refusal reaches the learner in their own language', () => {
  // apps/api/src/routers/auth.py:450 words this one in English. It is the
  // refusal the whole page is about, and the verify-email page already says
  // the same thing in 22 languages, so this one does too (PR 90 review).
  const sentence = "Sign in with this site's account. Email and password are turned off here."
  const { html } = refusalMarkup(403, {
    detail: { code: 'PASSWORD_SIGN_IN_DISABLED', message: sentence },
  })
  assert.ok(
    html.includes('auth.password_sign_in_disabled'),
    `the learner is reading the API's English instead of their own language: ${html}`
  )
  assert.ok(!html.includes(sentence), 'the API sentence is shown beside the localised one')
  assert.ok(!html.includes(GENERIC), html)
  assert.equal(sentences(html), 1, `two sentences in one bar: ${html}`)
  // #83's Pain is that this refusal LOOKED like a wrong password, and a red
  // bar with a warning triangle is what that looks like.
  assert.ok(!html.includes('bg-red-500'), 'it wears the wrong-password red')
  assert.ok(html.includes('data-icon="Shield"'), `no shield, so it reads as an error: ${html}`)
})

t('an unverified email keeps its amber bar, its resend button and the address', () => {
  const { refusal, html } = refusalMarkup(403, {
    detail: { code: 'EMAIL_NOT_VERIFIED', message: 'Verify your email', email: 'pat@example.com' },
  })
  assert.equal(refusal.email, 'pat@example.com', 'the page needs the address to resend to')
  assert.ok(html.includes('bg-amber-500'), html)
  assert.ok(html.includes('auth.resend_verification_email'), 'no way to resend')
  assert.ok(html.includes('data-icon="Mail"'), html)
  assert.ok(!html.includes(GENERIC), html)
  assert.equal(sentences(html), 1, `two sentences in one bar: ${html}`)
})

t('a locked account reads its retry from the body', () => {
  const { html } = refusalMarkup(403, {
    detail: { code: 'ACCOUNT_LOCKED', message: 'Locked', retry_after: 600 },
  })
  assert.ok(html.includes('auth.account_locked'), html)
  assert.ok(html.includes('auth.try_again_in(minutes=10)'), html)
  assert.ok(html.includes('data-icon="Lock"'), html)
  assert.ok(!html.includes(GENERIC), html)
  assert.equal(sentences(html), 1, `two sentences in one bar: ${html}`)
})

t('a body retry_after beats the header', () => {
  const { refusal } = refusalMarkup(
    429,
    { detail: { code: 'RATE_LIMITED', message: 'slow down', retry_after: 300 } },
    { retryAfterHeader: '30' }
  )
  assert.equal(refusal.retry_after, 300, 'the body is the more specific of the two')
})

// ── the floor: nothing to say still says something ───────────────────────────

t('a refusal with nothing in it falls back to the generic wording', () => {
  const { html } = refusalMarkup(500, {})
  assert.ok(
    html.includes(GENERIC),
    'an empty refusal must still put a sentence on screen, or the bar is blank'
  )
})

t('a bare non-JSON error string still picks its branch', () => {
  // Not a shape this app sends any more, but `error` is a free-text field and
  // the three codes used to be matched by hand. Losing this is a regression.
  const refusal = parseSignInError('Error: EMAIL_NOT_VERIFIED')
  assert.equal(refusal.code, 'EMAIL_NOT_VERIFIED')
  assert.equal(parseSignInError('ACCOUNT_LOCKED').code, 'ACCOUNT_LOCKED')
  assert.equal(parseSignInError('').code, 'UNKNOWN_ERROR')
})

t('whitespace is not a sentence', () => {
  // A 503 keeps its own wording whatever the body holds, so the floor shows
  // on a status we have no wording for.
  const { refusal, html } = refusalMarkup(500, { detail: '   ' })
  assert.equal(refusal.message, '', 'whitespace was taken for the sentence to show')
  assert.ok(html.includes(GENERIC), 'nothing to say left the bar blank')

  // And the 503 case: own wording, never the blank string.
  const outage = refusalMarkup(503, { detail: '  ' })
  assert.ok(outage.html.includes('auth.service_unavailable'), outage.html)
})

t('a resent verification replaces the refusal, it does not sit beside it', () => {
  const { html } = refusalMarkup(
    403,
    { detail: { code: 'EMAIL_NOT_VERIFIED', message: 'Verify your email' } },
    { verificationResent: true }
  )
  assert.ok(html.includes('auth.verification_email_resent'), html)
  assert.ok(html.includes('bg-green-500'), 'good news in a red bar')
  assert.ok(!html.includes('auth.resend_verification_email'), 'still offering to resend')
  assert.ok(!html.includes(GENERIC), html)
})
