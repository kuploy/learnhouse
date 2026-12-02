/**
 * Do `/login` and `/auth/signup` ask the SAME question about the instance
 * (learnhouse#96)?
 *
 * The Pain is a learner who signs up by a door she cannot come back through.
 * Both pages decide which doors to show from one fact -- is the Kuploy
 * instance this Academy's sign-in -- and each used to work it out itself, in
 * its own spelling: `kuployName !== null` on login, `(props.kuployName ??
 * null) !== null` on sign-up. Nothing held the two together.
 *
 * SO THESE ROWS PIN THE CALL, NOT THE TEXT OF THE PREDICATE. Each one hands
 * the page a `@services/auth/kuploy` whose `isInstanceTheSignIn` answers the
 * OPPOSITE of what the prop says, and then reads the markup. A page that
 * calls the helper follows the stub. A page that works the answer out again
 * -- in any spelling, including one identical to the helper's -- follows the
 * prop, and the row fails.
 *
 * A row that greps for the call would pass on a call whose answer is thrown
 * away, which is the whole of what this issue is about.
 *
 * `t` returns its key, so a row reads WHICH string the page chose.
 */
import { after, test } from 'node:test'
import assert from 'node:assert/strict'

import { load, React, renderToStaticMarkup, i18nStub, iconStub } from './load-tsx.mjs'

const TESTS_WRITTEN = 7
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

const ORG = { id: 7, slug: 'academy', name: 'Kagny Academy' }

const orgForJoin = (joinMethod) => ({
  ...ORG,
  config: { config: { config_version: '2.0', admin_toggles: { members: { signup_mode: joinMethod } } } },
})

/**
 * The real `@services/auth/kuploy`, with `isInstanceTheSignIn` replaced by one
 * that always says `answer`. `orgAllowsAcademyPasswords` is left real: the
 * pages do not call it, their server components do, and a stub that dropped
 * it would hide an import that moved.
 */
const kuployStub = (answer) => ({
  ...load('services/auth/kuploy.ts'),
  isInstanceTheSignIn: () => answer,
})

/** Render the real sign-up page as a signed-out visitor sees it. */
function signUpMarkup({ joinMethod = 'open', inviteCode = '', stubAnswer, ...props }) {
  const SignUpClient = load('app/auth/signup/signup.tsx', {
    'react-i18next': i18nStub,
    'lucide-react': iconStub,
    'next/navigation': {
      useRouter: () => ({ replace: () => {}, push: () => {} }),
      useParams: () => ({ orgslug: 'academy' }),
      usePathname: () => '/signup',
      useSearchParams: () => new URLSearchParams(inviteCode ? { inviteCode } : {}),
    },
    'next/link': ({ children, ...rest }) => React.createElement('a', rest, children),
    '@components/Contexts/LHSessionContext': { useLHSession: () => ({ status: 'unauthenticated', data: null }) },
    '@components/Contexts/OrgContext': { useOrg: () => orgForJoin(joinMethod) },
    '@components/Contexts/AuthContext': { useAuth: () => ({ signIn: () => {} }), signIn: () => {} },
    '@components/Auth/AuthLayout': ({ children }) => React.createElement('div', null, children),
    '@services/analytics': {
      useLHAnalytics: () => ({ track: () => {} }),
      AnalyticsEvent: new Proxy({}, { get: (_t, k) => k }),
    },
    '@services/auth/auth': { signup: () => {}, signUpWithInviteCode: () => {} },
    '@services/auth/kuploy': kuployStub(stubAnswer),
    '@services/organizations/invites': { validateInviteCode: () => {} },
    '@services/organizations/orgs': { joinOrg: () => {} },
  }).default

  return renderToStaticMarkup(
    React.createElement(SignUpClient, { org: orgForJoin(joinMethod), ...props })
  )
}

/** Render the real login page as a signed-out visitor sees it. */
function loginMarkup({ stubAnswer, ...props }) {
  const LoginClient = load('app/auth/login/login.tsx', {
    'react-i18next': i18nStub,
    'lucide-react': iconStub,
    'next/navigation': { useRouter: () => ({ replace: () => {}, push: () => {} }) },
    'next/link': ({ children, ...rest }) => React.createElement('a', rest, children),
    '@components/Contexts/LHSessionContext': { useLHSession: () => ({ status: 'unauthenticated', data: null }) },
    '@components/Contexts/AuthContext': { useAuth: () => ({ signIn: () => {} }), signIn: () => {} },
    '@components/Auth/AuthLayout': ({ children }) => React.createElement('div', null, children),
    '@services/analytics': {
      useLHAnalytics: () => ({ track: () => {} }),
      AnalyticsEvent: new Proxy({}, { get: (_t, k) => k }),
    },
    '@services/auth/auth': { resendVerificationEmail: () => {} },
    '@services/auth/sso': { checkSSOEnabled: async () => false, redirectToSSOLogin: () => {} },
    '@services/auth/kuploy': kuployStub(stubAnswer),
    '@services/config/config': {
      getLEARNHOUSE_TOP_DOMAIN_VAL: () => 'localhost',
      getDeploymentMode: () => 'multi',
    },
  }).default

  return renderToStaticMarkup(React.createElement(LoginClient, { org: ORG, ...props }))
}

const googleButtons = (html) => html.split('auth.sign_in_with_google').length - 1
const passwordBoxes = (html) => html.split('type="password"').length - 1

// ── sign-up asks the helper ──────────────────────────────────────────────────

for (const joinMethod of ['open', 'inviteOnly']) {
  const extra = joinMethod === 'inviteOnly' ? { inviteCode: 'ABC123' } : {}

  t(`a ${joinMethod} sign-up takes the helper's no over an instance name`, () => {
    // The prop says the instance signs people in. The helper says it does not.
    // Google is drawn, so the page read the helper.
    const html = signUpMarkup({ joinMethod, passwordsAllowed: true, kuployName: 'gokagny.com', stubAnswer: false, ...extra })
    assert.equal(passwordBoxes(html) > 0, true, `not the password form at all: ${html.slice(0, 400)}`)
    assert.equal(
      googleButtons(html),
      1,
      'sign-up hid Google although the helper said the instance is not the sign-in, so it worked the answer out itself'
    )
  })

  t(`a ${joinMethod} sign-up takes the helper's yes over an absent name`, () => {
    const html = signUpMarkup({ joinMethod, passwordsAllowed: true, kuployName: null, stubAnswer: true, ...extra })
    assert.equal(passwordBoxes(html) > 0, true, `not the password form at all: ${html.slice(0, 400)}`)
    assert.equal(
      googleButtons(html),
      0,
      'sign-up drew Google although the helper said the instance IS the sign-in, so it worked the answer out itself'
    )
  })
}

// ── login asks the same helper ───────────────────────────────────────────────

t("login takes the helper's no over an instance name", () => {
  // With a name and no helper, login hides the password form behind a click
  // and drops the sign-up link. The helper says no, so both come back.
  const html = loginMarkup({ kuployName: 'gokagny.com', stubAnswer: false })
  assert.equal(passwordBoxes(html) > 0, true, 'login hid the password form against the helper')
  assert.equal(googleButtons(html), 1, 'login hid Google against the helper')
  assert.ok(html.includes('auth.sign_up'), 'login hid the sign-up link against the helper')
})

t("login takes the helper's yes over an absent name", () => {
  const html = loginMarkup({ kuployName: null, stubAnswer: true })
  assert.equal(passwordBoxes(html), 0, 'login drew the password form against the helper')
  assert.equal(googleButtons(html), 0, 'login drew Google against the helper')
  assert.ok(!html.includes('auth.sign_up'), 'login drew the sign-up link against the helper')
  assert.ok(html.includes('auth.kuploy_continue_with'), 'login drew no instance button')
})

// ── the helper itself ────────────────────────────────────────────────────────

t('an absent name is a no, so a page that forgot the prop is not a yes', () => {
  const { isInstanceTheSignIn } = load('services/auth/kuploy.ts')
  assert.equal(isInstanceTheSignIn(undefined), false)
  assert.equal(isInstanceTheSignIn(null), false)
  assert.equal(isInstanceTheSignIn('gokagny.com'), true)
  // The one value that would separate the two old spellings. `resolveKuploySignIn`
  // cannot return it -- `||` sends an empty name to the hostname -- but a name
  // is a name, and both spellings called this a yes.
  assert.equal(isInstanceTheSignIn(''), true)
})
