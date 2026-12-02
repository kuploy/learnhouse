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

const TESTS_WRITTEN = 33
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
function signUpMarkup({ joinMethod = 'open', inviteCode = '', session = { status: 'unauthenticated', data: null }, ...props }) {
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
    '@components/Contexts/LHSessionContext': { useLHSession: () => session },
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

t('the password path is never the default on the INVITE path either', () => {
  // The open path had this row already. The invite path is the one the body
  // says nothing used to guard, so it is the one that needs it most: a
  // `!allowed` relaxed to `allowed === false` here hands an invited learner
  // the password field again, and the open path's row stays green.
  for (const absent of [undefined, null, '']) {
    const html = signUpMarkup({
      joinMethod: 'inviteOnly',
      inviteCode: 'ABC123',
      passwordsAllowed: absent,
      kuployName: 'gokagny.com',
    })
    assert.equal(
      passwordBoxes(html),
      0,
      `an invited learner with passwordsAllowed=${String(absent)} was drawn a password field`
    )
  }
})

t('a signed-in member following an invite still gets the join screen, not the card', () => {
  // Putting the instance card first would meet this issue's letter -- no
  // password field -- and strand a member who is already signed in on a
  // sign-in button instead of the one screen that joins them.
  const html = signUpMarkup({
    joinMethod: 'inviteOnly',
    inviteCode: 'ABC123',
    session: { status: 'authenticated', data: { user: { username: 'ama', email: 'ama@example.test' } } },
    passwordsAllowed: false,
    kuployName: 'gokagny.com',
  })
  assert.equal(passwordBoxes(html), 0, html)
  assert.ok(
    !html.includes('auth.kuploy_continue_with(name=gokagny.com)'),
    'a signed-in member was shown the sign-in button instead of the join screen'
  )
})

// ── where the button actually goes ───────────────────────────────────────────

/** Load the card the same way twice: one row drives it, one row counts its doors. */
// ── the other doors: sign-up must offer what sign-in offers (#92) ────────────

/**
 * How many Google buttons the page drew. Counts the rendered string, not a
 * flag about it: `instanceIsTheSignIn` is a prop on two different components
 * and a source-text row could not say which one ran.
 */
const googleButtons = (html) => html.split('auth.sign_in_with_google').length - 1

/** Whether the "or" divider is drawn. It is gated with the button, so a row
 *  that only counted buttons would let the divider announce an empty space. */
const hasDivider = (html) => html.includes('common.or')

for (const joinMethod of ['open', 'inviteOnly']) {
  const extra = joinMethod === 'inviteOnly' ? { inviteCode: 'ABC123' } : {}

  t(`a ${joinMethod} org whose sign-in is the instance is offered no Google button`, () => {
    // The switch is ON here, so the password form renders -- this is NOT the
    // #84 card. An org can accept Academy passwords and still have the
    // instance as its sign-in, and that is the case the button was wrong in.
    const html = signUpMarkup({ joinMethod, passwordsAllowed: true, kuployName: 'gokagny.com', ...extra })
    assert.equal(
      passwordBoxes(html) > 0,
      true,
      `this row means to test the PASSWORD form; it rendered something else:\n${html}`
    )
    assert.equal(
      googleButtons(html),
      0,
      `Google is offered on sign-up where /login hides it, so the way back in is not the way she came:\n${html}`
    )
    assert.equal(hasDivider(html), false, `the "or" divider is left announcing an empty space:\n${html}`)
  })

  t(`a ${joinMethod} org with no instance sign-in keeps its Google button`, () => {
    // The control for the row above. Without it, deleting the button
    // outright would pass -- and that is a different product, not this fix.
    const html = signUpMarkup({ joinMethod, passwordsAllowed: true, kuployName: null, ...extra })
    assert.equal(
      googleButtons(html),
      1,
      `the Google button is gone where nothing asked it to be:\n${html}`
    )
    assert.equal(hasDivider(html), true, `the divider went with it:\n${html}`)
  })
}

t('the flag is read from kuployName, so an undefined prop is not a yes', () => {
  // `kuployName` is optional. A page that forgot to pass it must not be read
  // as "the instance is the sign-in" -- that would hide Google on an Academy
  // that has no instance at all.
  const html = signUpMarkup({ joinMethod: 'open', passwordsAllowed: true })
  assert.equal(googleButtons(html), 1, `an absent kuployName hid the button:\n${html}`)
})

const cardStubs = (calls = []) => ({
    'react-i18next': i18nStub,
    'lucide-react': iconStub,
    'next/navigation': {
      useRouter: () => ({}),
      usePathname: () => '/signup',
      useSearchParams: () => new URLSearchParams({ inviteCode: 'ABC123' }),
    },
    // A real <a>, not a passthrough. The one-door row renders this card and
    // counts doors in the HTML, so a passthrough would leave a `<Link>` door
    // with no `<a>` in the output and the census would miss it. Pinned by
    // 'the Link stub is what puts a door in the HTML' below -- simplifying
    // this back to `({ children }) => children` is what that row catches.
    'next/link': ({ children, ...rest }) => React.createElement('a', rest, children),
    '@components/Contexts/LHSessionContext': { useLHSession: () => ({ status: 'unauthenticated' }) },
    '@components/Contexts/OrgContext': { useOrg: () => null },
    '@components/Contexts/AuthContext': {
      useAuth: () => ({ signIn: (...args) => calls.push(args) }),
      signIn: () => {},
    },
    '@services/config/config': {
      getLEARNHOUSE_TOP_DOMAIN_VAL: () => 'kagny.test',
      getUriWithOrg: (_slug, p) => p,
    },
    '@components/Auth/AuthLayout': ({ children }) => children,
    '@services/analytics': { useLHAnalytics: () => ({ track: () => {} }), AnalyticsEvent: new Proxy({}, { get: (_t, k) => k }) },
    '@services/auth/auth': { signup: () => {}, signUpWithInviteCode: () => {} },
    '@services/organizations/invites': { validateInviteCode: () => {} },
    '@services/organizations/orgs': { joinOrg: () => {} },
})

// Hands `cardStubs` over untouched, and takes no overrides. A per-call
// override would slip past 'the Link stub is what puts a door in the HTML',
// which reads the map rather than this call -- see that row's comment.
const loadCard = (calls = []) => load('app/auth/signup/signup.tsx', cardStubs(calls))

t('the button signs in at the instance and says which org is being joined', () => {
  // The markup carries the card\'s words, not its destination. Without this
  // row, `signIn("google", ...)` and dropping the org cookies both render
  // identically -- and the cookies are what tell the callback which org to
  // join, so an invited learner would come back signed in and joined to
  // nothing.
  const calls = []
  const cookies = []
  const { InstanceSignUp } = loadCard(calls)

  const savedDoc = globalThis.document
  const savedWin = globalThis.window
  globalThis.window = { location: { protocol: 'https:' } }
  globalThis.document = { set cookie(v) { cookies.push(v) }, get cookie() { return cookies.join('; ') } }
  try {
    const el = InstanceSignUp({ org: ORG, kuployName: 'gokagny.com' })
    const button = findButton(el)
    assert.ok(button, 'the card drew no button')
    button.props.onClick()
  } finally {
    globalThis.document = savedDoc
    globalThis.window = savedWin
  }

  assert.deepEqual(calls, [['kuploy', { callbackUrl: '/signup?inviteCode=ABC123' }]])
  assert.ok(
    cookies.some((c) => c.startsWith(`LH_oauth_orgslug=${ORG.slug};`)),
    `the org slug cookie was not written: ${JSON.stringify(cookies)}`
  )
  assert.ok(
    cookies.some((c) => c.startsWith(`LH_oauth_org_id=${ORG.id};`)),
    `the org id cookie was not written: ${JSON.stringify(cookies)}`
  )
  assert.ok(
    cookies.every((c) => c.includes('; domain=.kagny.test')),
    `the cookies are not readable on the instance subdomain: ${JSON.stringify(cookies)}`
  )
})

/** How many ways into the card the rendered HTML offers. */
const countDoors = (html) => (html.match(/<(?:a|button)[\s>]/g) ?? []).length

t('the card offers exactly one door, and it is the instance one', () => {
  // The point of this issue is that a learner is offered only what the org
  // will accept. A second door here is the same bug wearing a different coat.
  //
  // Counted in the RENDERED HTML, not by walking the element tree. Walking the
  // tree cannot see a door written as `<Link>`: a stubbed `Link` is an element
  // whose type is the stub function, so a census matching `button` and `a`
  // skips it, and `<Link href="/login">use a password instead</Link>` sits in
  // the card unnoticed. That one is the harmful door -- it lands a learner on
  // `/login`'s password form, which this org's switch refuses
  // (`apps/api/src/services/auth/kuploy.py:135`) -- and it is the one thing the
  // comment at signup.tsx:143-146 says the card deliberately does not have.
  // Rendering collapses every spelling to the same `<a>` or `<button>`, which
  // is also what makes loadCard's `next/link` stub load-bearing.
  const { InstanceSignUp } = loadCard()
  const html = renderToStaticMarkup(
    InstanceSignUp({ org: { slug: 'academy', id: 1 }, kuployName: 'gokagny.com' })
  )

  const doors = countDoors(html)
  assert.equal(
    doors,
    1,
    `the card offers ${doors} ways in, not 1:\n${html}`
  )

  // And the one door is the instance's. `kuploy_continue_with` is the only key
  // that names the operator; the stub renders a key as its own name.
  assert.ok(
    html.includes('auth.kuploy_continue_with'),
    `the one door is not the instance button: ${html}`
  )
  assert.ok(
    !/google|facebook|github|apple/i.test(html),
    `the card mentions a social provider: ${html}`
  )
})

t('the door census counts both spellings, and only doors', () => {
  // `countDoors` is fed strings here rather than the card, because the card has
  // exactly one door and one example cannot show which halves of a regex are
  // doing work. Narrowing it to `/<(?:button)[\s>]/` left every card row green.
  assert.equal(countDoors('<button>x</button>'), 1, 'a button is a door')
  assert.equal(countDoors('<a href="/login">x</a>'), 1, 'an anchor is a door')
  assert.equal(countDoors('<a>x</a>'), 1, 'an anchor with no attributes is a door')
  assert.equal(countDoors('<button>a</button><a>b</a>'), 2, 'two doors are two')

  // And the `[\s>]` is why this is not `/<a/`: without it every tag starting
  // with "a" or "button" counts, and the card's own markup would inflate.
  assert.equal(countDoors('<article>x</article>'), 0, '<article> is not a door')
  assert.equal(countDoors('<aside><abbr>x</abbr></aside>'), 0, 'nor <aside> or <abbr>')
})

t('the Link stub is what puts a door in the HTML', () => {
  // The census can only count what rendering emits, so `loadCard`'s
  // `next/link` stub is load-bearing: as `({ children }) => children` a
  // `<Link>` door leaves no `<a>` behind and the census is blind to it again.
  // That blindness is the hole this PR closes, and until this row nothing
  // stopped someone simplifying the stub and re-opening it on a green suite.
  // WHAT THIS PINS, exactly: the `next/link` entry in `cardStubs`. Not "the
  // stub the card was loaded with" -- those are the same thing only because
  // `loadCard` hands the map over untouched, and this row cannot see past
  // that. Give `loadCard` an override (`{ ...cardStubs(calls), 'next/link':
  // ({ children }) => children }`) and the suite stays green with the census
  // blind again. So `loadCard` takes no overrides on purpose; adding one is
  // the gap a reader has to hold, because no row here catches it.
  const linkStub = cardStubs()['next/link']
  const html = renderToStaticMarkup(linkStub({ href: '/login', children: 'use a password instead' }))
  assert.match(html, /<a[\s>]/, `the Link stub emits no anchor: ${html}`)
  assert.equal(countDoors(html), 1, `the Link stub emits no door: ${html}`)
})

// ── the one line that turns the whole fix on ─────────────────────────────────

/** Stands in for the client form, so a row can read the props it was handed. */
const SignUpMarker = () => null

const findIn = (node, hit) => {
  if (!node || typeof node !== 'object') return null
  if (Array.isArray(node)) {
    for (const child of node) {
      const found = findIn(child, hit)
      if (found) return found
    }
    return null
  }
  if (hit(node)) return node
  return findIn(node.props?.children, hit)
}
const findButton = (el) => findIn(el, (n) => n.type === 'button')

const INSTANCE_ENV = {
  LEARNHOUSE_KUPLOY_CLIENT_ID: 'academy',
  LEARNHOUSE_KUPLOY_CLIENT_SECRET: 'shh',
  LEARNHOUSE_KUPLOY_ISSUER: 'https://gokagny.com',
  LEARNHOUSE_KUPLOY_SITE_NAME: 'gokagny.com',
}

/** Run the real server component and report what it handed the form. */
async function signUpPageHandsDown(org) {
  const saved = {}
  for (const [k, v] of Object.entries(INSTANCE_ENV)) {
    saved[k] = process.env[k]
    process.env[k] = v
  }
  let fetchOptions = 'getOrganizationContextInfo was never called'
  try {
    const SignUp = load('app/auth/signup/page.tsx', {
      './signup': SignUpMarker,
      next: {},
      '@services/org/orgResolution': { getOrgSlug: async () => 'academy' },
      '@services/organizations/orgs': {
        getOrganizationContextInfo: async (_slug, options) => {
          fetchOptions = options
          return org
        },
      },
      '@components/Objects/Loaders/PageLoading': () => null,
      '@components/Objects/StyledElements/Error/OrgNotFound': () => null,
    }).default

    const el = await SignUp()
    const form = findIn(el, (n) => n.type === SignUpMarker)
    return { props: form?.props ?? null, fetchOptions }
  } finally {
    for (const [k, v] of Object.entries(saved)) {
      if (v === undefined) delete process.env[k]
      else process.env[k] = v
    }
  }
}

/** An org that is joinable, and whose switch says what the argument says. */
const orgJoinable = (allowed) => ({
  ...ORG,
  config: {
    config: {
      config_version: '2.0',
      admin_toggles: { members: { signup_mode: 'open', allow_academy_passwords: allowed } },
    },
  },
})

t('the page asks the org and hands the answer down: a no stays a no', async () => {
  // The resolver is pinned on its own and the form is pinned on its own. This
  // is the expression that joins them, and it is the literal subject of #84:
  // replace it with `true` and an org that refuses passwords is handed one.
  const { props } = await signUpPageHandsDown(orgJoinable(false))
  assert.ok(props, 'the page never rendered the sign-up form')
  assert.equal(props.passwordsAllowed, false, 'an org whose switch is off was handed a password path')
  assert.equal(props.kuployName, 'gokagny.com', 'the card has no site name to put on its button')
})

t('the page asks the org and hands the answer down: a yes stays a yes', async () => {
  // The other direction, so that passing the wrong thing to the resolver --
  // the org config instead of the org, or a flipped instance flag -- cannot
  // pass by answering "no" to everything.
  const { props } = await signUpPageHandsDown(orgJoinable(true))
  assert.equal(props.passwordsAllowed, true, 'an org whose switch is on lost its password path')
})

t('the page asks for no Next cache of its own on the org read', async () => {
  // Narrower than it looks, and deliberately so. `RequestBodyWithAuthHeader`
  // hardcodes `cache: 'no-store'` and never reads this argument
  // (`services/utils/ts/requests.ts:63`), so this row cannot prove the read is
  // fresh — only that the page is not the one asking for a cache. If someone
  // passes `{ revalidate: 60 }` here, that is a stale switch waiting for the
  // day `no-store` is lifted, and this row is what catches it.
  const { fetchOptions } = await signUpPageHandsDown(orgJoinable(false))
  assert.equal(fetchOptions, null, `the page asked for a cache: ${JSON.stringify(fetchOptions)}`)
})
