/**
 * What a learner is offered on the sign-up form when the org's
 * `allow_academy_passwords` switch is off (learnhouse#84).
 *
 * The Pain is three wasted steps: someone picks a password, confirms their
 * address, and only at the sign-in form learns the org never accepts it. So
 * every row here RENDERS the real `signup.tsx` -- with the real
 * `OpenSignup.tsx` and `InviteOnlySignUp.tsx` behind it -- and counts the
 * password inputs in the markup. A row that greps the source for a flag
 * cannot see which branch ran, and the branch is the whole of this issue.
 *
 * The other half is the resolver, `orgAllowsAcademyPasswords`, which mirrors
 * `org_allows_academy_passwords` (`apps/api/src/services/auth/kuploy.py:135`).
 * It is asked directly, because "off whenever we cannot see a yes" is a
 * claim about six different absent things and the form only shows two of them.
 *
 * `t` returns its key, so a row reads WHICH string the card chose.
 */
import { after, test } from 'node:test'
import assert from 'node:assert/strict'

import { load, React, renderToStaticMarkup, i18nStub, iconStub } from './load-tsx.mjs'

const TESTS_WRITTEN = 19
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

const { orgAllowsAcademyPasswords } = load('services/auth/kuploy.ts')

// ── the resolver: off whenever we cannot see a yes ───────────────────────────

/** An org whose config carries the switch, in the shape of that version. */
const orgWith = (version, value, section = null) => {
  const key = section ?? (version.startsWith('2') ? 'admin_toggles' : 'features')
  return {
    config: {
      config: {
        config_version: version,
        [key]: { members: { allow_academy_passwords: value } },
      },
    },
  }
}

t('with no instance sign-in wired up a password is all there is, so it is allowed', () => {
  // Mirrors the API: `instance_is_the_sign_in()` false short-circuits to true
  // BEFORE the org is consulted, so even a config that says `false` allows it.
  assert.equal(orgAllowsAcademyPasswords(orgWith('1.0', false), false), true)
  assert.equal(orgAllowsAcademyPasswords(null, false), true)
})

t('a v1 org that turned the switch on allows the password', () => {
  assert.equal(orgAllowsAcademyPasswords(orgWith('1.0', true), true), true)
})

t('a v1 org that left the switch off refuses it', () => {
  assert.equal(orgAllowsAcademyPasswords(orgWith('1.0', false), true), false)
})

t('a v2 org that turned the switch on allows the password', () => {
  assert.equal(orgAllowsAcademyPasswords(orgWith('2.0', true), true), true)
})

t('a v2 org that left the switch off refuses it', () => {
  assert.equal(orgAllowsAcademyPasswords(orgWith('2.0', false), true), false)
})

t('the config version picks the section, so the key in the other one is not read', () => {
  // A v2 config carrying the key under `features` is a v1 shape that was
  // never migrated. Reading it anyway would let a stale row speak for a
  // config this build reads somewhere else.
  assert.equal(orgAllowsAcademyPasswords(orgWith('2.0', true, 'features'), true), false)
  assert.equal(orgAllowsAcademyPasswords(orgWith('1.0', true, 'admin_toggles'), true), false)
})

t('no org, no config and no members section each refuse', () => {
  assert.equal(orgAllowsAcademyPasswords(null, true), false)
  assert.equal(orgAllowsAcademyPasswords(undefined, true), false)
  assert.equal(orgAllowsAcademyPasswords({}, true), false)
  assert.equal(orgAllowsAcademyPasswords({ config: {} }, true), false)
  assert.equal(orgAllowsAcademyPasswords({ config: { config: {} } }, true), false)
  assert.equal(
    orgAllowsAcademyPasswords({ config: { config: { config_version: '2.0', admin_toggles: {} } } }, true),
    false
  )
})

t('a missing config_version is read as v1, not as "no answer"', () => {
  // The API defaults to "1.0" the same way. A row whose version was never
  // written still has a `features` section, and it still decides.
  const v1ish = { config: { config: { features: { members: { allow_academy_passwords: true } } } } }
  assert.equal(orgAllowsAcademyPasswords(v1ish, true), true)
})

t('a truthy value that is not true refuses, because the switch is a boolean', () => {
  for (const junk of ['yes', 'true', 1, {}]) {
    assert.equal(
      orgAllowsAcademyPasswords(orgWith('2.0', junk), true),
      false,
      `${JSON.stringify(junk)} was read as a yes`
    )
  }
})

// ── the form: which fields a learner is actually handed ──────────────────────

const ORG = { id: 7, slug: 'academy', name: 'Kagny Academy' }

const orgForJoin = (joinMethod) => ({
  ...ORG,
  config: { config: { config_version: '2.0', admin_toggles: { members: { signup_mode: joinMethod } } } },
})

/** Render the real client page as a signed-out visitor sees it. */
function signUpMarkup({ joinMethod = 'open', inviteCode = '', ...props }) {
  const SignUpClient = load('app/auth/signup/signup.tsx', {
    'react-i18next': i18nStub,
    'lucide-react': iconStub,
    'next/navigation': {
      useRouter: () => ({ replace: () => {}, push: () => {} }),
      usePathname: () => '/signup',
      useSearchParams: () => new URLSearchParams(inviteCode ? { inviteCode } : {}),
    },
    'next/link': ({ children, ...rest }) => React.createElement('a', rest, children),
    '@components/Contexts/LHSessionContext': {
      useLHSession: () => ({ status: 'unauthenticated', data: null }),
    },
    '@components/Contexts/OrgContext': { useOrg: () => orgForJoin(joinMethod) },
    '@components/Contexts/AuthContext': { useAuth: () => ({ signIn: () => {} }), signIn: () => {} },
    '@components/Auth/AuthLayout': ({ children }) => React.createElement('div', null, children),
    '@services/analytics': {
      useLHAnalytics: () => ({ track: () => {} }),
      AnalyticsEvent: new Proxy({}, { get: (_t, k) => k }),
    },
    '@services/auth/auth': { signup: () => {}, signUpWithInviteCode: () => {} },
    '@services/organizations/invites': { validateInviteCode: () => {} },
    '@services/organizations/orgs': { joinOrg: () => {} },
  }).default

  return renderToStaticMarkup(
    React.createElement(SignUpClient, { org: orgForJoin(joinMethod), ...props })
  )
}

/** How many password boxes the page drew. The field, not a flag about it. */
const passwordBoxes = (html) => html.split('type="password"').length - 1

t('an open org with the switch off is handed no password box at all', () => {
  const html = signUpMarkup({ passwordsAllowed: false, kuployName: 'gokagny.com' })
  assert.equal(passwordBoxes(html), 0, 'a password field is still on the sign-up form')
})

t('an open org with the switch off is offered the instance button instead', () => {
  const html = signUpMarkup({ passwordsAllowed: false, kuployName: 'gokagny.com' })
  assert.ok(
    html.includes('auth.kuploy_continue_with(name=gokagny.com)'),
    `no instance button: a learner with no password field and no door reads nothing. ${html}`
  )
  assert.ok(html.includes('data-icon="Lock"'), html)
})

t('an open org with the switch on still gets the password box', () => {
  // The switch is read on every render, so turning it back on restores the
  // password path with no second change. Before this, the environment flag
  // decided and an org that said yes never saw a form.
  const html = signUpMarkup({ passwordsAllowed: true, kuployName: 'gokagny.com' })
  assert.equal(passwordBoxes(html), 1, 'the password field did not come back')
})

t('an invited learner with the switch off is handed no password box', () => {
  // This is the path #84 was filed about that nothing guarded: the old
  // redirect only ever covered the open form.
  const html = signUpMarkup({
    joinMethod: 'inviteOnly',
    inviteCode: 'ABC123',
    passwordsAllowed: false,
    kuployName: 'gokagny.com',
  })
  assert.equal(passwordBoxes(html), 0, 'the invite-only form still asks for a password')
  assert.ok(html.includes('auth.kuploy_continue_with(name=gokagny.com)'), html)
})

t('an invited learner with the switch on still gets the password box', () => {
  const html = signUpMarkup({
    joinMethod: 'inviteOnly',
    inviteCode: 'ABC123',
    passwordsAllowed: true,
    kuployName: 'gokagny.com',
  })
  assert.equal(passwordBoxes(html), 1, 'the invite-only password field did not come back')
})

t('the password path is never the default: an absent answer shows no field', () => {
  // A form that renders before the answer is known must not guess yes. This
  // is the bug the issue is about, in its smallest form.
  for (const absent of [undefined, null, '']) {
    const html = signUpMarkup({ passwordsAllowed: absent, kuployName: 'gokagny.com' })
    assert.equal(passwordBoxes(html), 0, `passwordsAllowed=${String(absent)} drew a password field`)
  }
})

t('the card wears the org branding and says which site signs people in', () => {
  const html = signUpMarkup({ passwordsAllowed: false, kuployName: 'gokagny.com' })
  assert.ok(html.includes('auth.kuploy_sign_in_desc(name=gokagny.com)'), html)
  // The operator's site name is interpolated into a translated sentence; the
  // words around it are never hard-coded English.
  assert.ok(!html.includes('Sign in with your'), html)
})

// ── the invite code has to survive the round trip ────────────────────────────

const { instanceCallbackUrl } = load('app/auth/signup/signup.tsx', {
  'react-i18next': i18nStub,
  'lucide-react': iconStub,
  'next/navigation': { useRouter: () => ({}), usePathname: () => '/signup', useSearchParams: () => new URLSearchParams() },
  'next/link': ({ children }) => children,
  '@components/Contexts/LHSessionContext': { useLHSession: () => ({ status: 'unauthenticated' }) },
  '@components/Contexts/OrgContext': { useOrg: () => null },
  '@components/Contexts/AuthContext': { useAuth: () => ({ signIn: () => {} }), signIn: () => {} },
  '@components/Auth/AuthLayout': ({ children }) => children,
  '@services/analytics': { useLHAnalytics: () => ({ track: () => {} }), AnalyticsEvent: new Proxy({}, { get: (_t, k) => k }) },
  '@services/auth/auth': { signup: () => {}, signUpWithInviteCode: () => {} },
  '@services/organizations/invites': { validateInviteCode: () => {} },
  '@services/organizations/orgs': { joinOrg: () => {} },
})

t('the instance button comes back to this page, carrying the invite code', () => {
  assert.equal(
    instanceCallbackUrl('/signup', 'inviteCode=ABC123'),
    '/signup?inviteCode=ABC123',
    'the invite code is dropped, so an invited learner signs in and joins nothing'
  )
})

t('with no query there is no stray question mark', () => {
  assert.equal(instanceCallbackUrl('/signup', ''), '/signup')
})

t('every query parameter survives, not just the invite code', () => {
  assert.equal(
    instanceCallbackUrl('/signup', 'inviteCode=ABC123&lang=fr'),
    '/signup?inviteCode=ABC123&lang=fr'
  )
})
