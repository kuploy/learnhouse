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
    // `undefined` means the real module: those rows read which VALUE login
    // hands the helper, which a stub that discards its argument cannot see.
    ...(stubAnswer === undefined ? {} : { '@services/auth/kuploy': kuployStub(stubAnswer) }),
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

// ── and login hands it the right value ───────────────────────────────────────

/**
 * The rows above stub the helper, and a stub that discards its argument cannot
 * see WHICH value the page passes. `isInstanceTheSignIn(props.org?.name)` would
 * pass every row above and hide the password form on every org alive. These two
 * run against the real module.
 */
t('with no instance name login shows the password form, so it did not pass something else', () => {
  const html = loginMarkup({ kuployName: null })
  assert.equal(passwordBoxes(html) > 0, true, 'login hid the password form on an org with no instance sign-in')
  assert.ok(html.includes('auth.sign_up'), 'login hid the sign-up link on an org with no instance sign-in')
  assert.ok(!html.includes('auth.kuploy_continue_with'), 'login drew an instance button with no instance')
})

t('with an instance name login hides the password form behind a click', () => {
  const html = loginMarkup({ kuployName: 'gokagny.com' })
  assert.equal(passwordBoxes(html), 0, 'the password form is on the page before anyone asked for one')
  assert.ok(
    html.includes('auth.kuploy_continue_with(name=gokagny.com)'),
    'no instance button, so the name never reached the door it names'
  )
})

// ── the third page, and the pair the helper stands in for ────────────────────

/**
 * `/auth/forgot` picks which sentence a learner reads from the same fact, and
 * its server component used to read `configured` while the other two read the
 * name. Nothing rendered: the element's props are what the page hands down, and
 * that is what this pins.
 */
async function forgotProps(kuploy) {
  const page = load('app/auth/forgot/page.tsx', {
    './forgot': { default: () => null },
    '@services/auth/kuploy': kuploy,
    '@services/org/orgResolution': { getOrgSlug: async () => 'academy' },
    '@services/organizations/orgs': { getOrganizationContextInfo: async () => ORG },
    '@components/Objects/StyledElements/Error/OrgNotFound': { default: () => null },
  }).default
  return (await page()).props
}

t('the forgot page asks the helper, and does not read `configured` itself', () => {
  // The helper says yes; `configured` says no. The page must say yes.
  return forgotProps({
    resolveKuploySignIn: () => ({ configured: false, siteName: 'gokagny.com' }),
    isInstanceTheSignIn: () => true,
  }).then((props) =>
    assert.equal(
      props.instanceIsTheSignIn,
      true,
      'the forgot page took `configured` over the helper, so the sentence a learner reads is picked by a second test'
    )
  )
})

t('the forgot page takes the helper\'s no the same way', () => {
  return forgotProps({
    resolveKuploySignIn: () => ({ configured: true, siteName: null }),
    isInstanceTheSignIn: () => false,
  }).then((props) => assert.equal(props.instanceIsTheSignIn, false))
})

/** Run `fn` with the four `LEARNHOUSE_KUPLOY_*` variables set to `vars` and
 *  nothing else, so the real resolver answers for the case a row is about. */
function withKuployEnv(vars, fn) {
  const env = process.env
  process.env = { ...env }
  for (const k of ['LEARNHOUSE_KUPLOY_CLIENT_ID', 'LEARNHOUSE_KUPLOY_ISSUER', 'LEARNHOUSE_KUPLOY_CLIENT_SECRET', 'LEARNHOUSE_KUPLOY_SITE_NAME']) delete process.env[k]
  Object.assign(process.env, vars)
  // NO ROW HOLDS THE RESTORE AT ALL, on either path. Drop `.finally(done)`
  // and the suite is 72/72; replace the whole return with `return out` and it
  // is still 72/72. Two reasons, and neither is "the rows are careful": a row
  // that follows an async one either sets all four variables or deletes them,
  // and the last row reads no environment whatsoever -- it calls the helper
  // with literals. So both paths are insurance. They earn their place the day
  // a row reads the environment without setting it first, and no failing test
  // will tell you if someone takes them away.
  const done = () => {
    process.env = env
  }
  try {
    const out = fn()
    return out && typeof out.finally === 'function' ? out.finally(done) : (done(), out)
  } catch (e) {
    done()
    throw e
  }
}

t('the forgot page hands the helper the instance name, not the org name', () => {
  // The same gap the two login rows above close, on the third page: a stub
  // that discards its argument cannot see WHICH value is passed, and
  // `isInstanceTheSignIn(org?.name)` is a truthy string on every org. The
  // prop does not decide which form she gets: `forgot.tsx` reads it at :58,
  // inside `onSubmit`, after `sendResetLink` has already fired at :53. It
  // decides the SENTENCE she reads afterwards. So every learner would be told
  // to use the sign-in page, including the ones whose reset really did send a
  // code. This row runs against the real module, with no instance configured.
  return withKuployEnv({}, () =>
    forgotProps(load('services/auth/kuploy.ts')).then((props) =>
      assert.equal(
        props.instanceIsTheSignIn,
        false,
        'the forgot page called the instance the sign-in on an org that has none, so it passed something other than the name'
      )
    )
  )
})

t('and the other direction, so a page passing nothing at all is not a no', () => {
  // Without this, `isInstanceTheSignIn(undefined)` on the third page is green:
  // the row above deletes the variables, so a null name and no argument give
  // the same false. The harm is the sentence, not the form: she submits the
  // same form and the request fires either way, and what she reads afterwards
  // is the check-your-email line instead of `auth.reset_use_sign_in_message`,
  // which is the one that tells her where her account actually lives.
  return withKuployEnv(
    {
      LEARNHOUSE_KUPLOY_CLIENT_ID: 'id',
      LEARNHOUSE_KUPLOY_ISSUER: 'https://gokagny.com',
      LEARNHOUSE_KUPLOY_CLIENT_SECRET: 's',
    },
    () =>
      forgotProps(load('services/auth/kuploy.ts')).then((props) =>
        assert.equal(
          props.instanceIsTheSignIn,
          true,
          'the forgot page said no with the instance configured, so it passed something other than the name'
        )
      )
  )
})

t('`configured` and a name are the same fact, which is what lets the helper stand in for it', () => {
  // Three pages now ask the helper about `siteName` and nothing reads
  // `configured` any more. The two fields standing or falling together is the
  // reason that is not a change in meaning -- so it is asserted here rather
  // than left to the one #84 row that happens to need the name for a button.
  const { resolveKuploySignIn, isInstanceTheSignIn } = load('services/auth/kuploy.ts')
  const cases = [
    {},
    { LEARNHOUSE_KUPLOY_CLIENT_ID: 'id' },
    { LEARNHOUSE_KUPLOY_ISSUER: 'https://gokagny.com' },
    { LEARNHOUSE_KUPLOY_CLIENT_ID: 'id', LEARNHOUSE_KUPLOY_ISSUER: 'https://gokagny.com' },
    { LEARNHOUSE_KUPLOY_CLIENT_ID: 'id', LEARNHOUSE_KUPLOY_ISSUER: 'not a url', LEARNHOUSE_KUPLOY_CLIENT_SECRET: 's' },
    { LEARNHOUSE_KUPLOY_CLIENT_ID: 'id', LEARNHOUSE_KUPLOY_ISSUER: 'https://gokagny.com', LEARNHOUSE_KUPLOY_CLIENT_SECRET: 's' },
    { LEARNHOUSE_KUPLOY_CLIENT_ID: 'id', LEARNHOUSE_KUPLOY_ISSUER: 'https://gokagny.com', LEARNHOUSE_KUPLOY_CLIENT_SECRET: 's', LEARNHOUSE_KUPLOY_SITE_NAME: 'Kagny' },
  ]
  for (const vars of cases) {
    withKuployEnv(vars, () => {
      const { configured, siteName } = resolveKuploySignIn()
      assert.equal(
        isInstanceTheSignIn(siteName),
        configured,
        `the pair came apart on ${JSON.stringify(vars)}: configured=${configured}, siteName=${JSON.stringify(siteName)}`
      )
    })
  }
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
