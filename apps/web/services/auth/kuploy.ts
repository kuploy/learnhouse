/**
 * FORK (kuploy-cloud#1443): the two facts the login page needs about the
 * Kuploy instance that runs this Academy — whether it can sign people in, and
 * what to call it on the button.
 *
 * WHY THIS IS NOT A FETCH FROM THE CLIENT. It was one, and it made the login
 * page render twice: `kuployName` started null, so the first paint was the
 * ordinary card — password field, Google, sign-up link — and the fetch then
 * collapsed it. For that round-trip the sign-up link was clickable, which is
 * the one thing the configured page exists to remove.
 *
 * Nothing here is async and no secret is returned: it reads environment
 * variables and parses a URL. So the login page's server component resolves it
 * and hands the answer down as a prop, and there is no second paint.
 *
 * The client ids and the secret stay server-side. `siteName` is the only
 * string that crosses, and it is the operator's own site name.
 */

export interface KuploySignIn {
  configured: boolean
  siteName: string | null
}

const NOT_CONFIGURED: KuploySignIn = { configured: false, siteName: null }

export function resolveKuploySignIn(): KuploySignIn {
  const clientId = process.env.LEARNHOUSE_KUPLOY_CLIENT_ID
  const issuer = process.env.LEARNHOUSE_KUPLOY_ISSUER

  if (!clientId || !issuer) return NOT_CONFIGURED

  // The token route needs the secret too, so no button without it. Say which
  // variable is missing, or the operator sees no button and no reason.
  if (!process.env.LEARNHOUSE_KUPLOY_CLIENT_SECRET) {
    console.warn(
      'Kuploy sign-in is off: LEARNHOUSE_KUPLOY_CLIENT_SECRET is not set.'
    )
    return NOT_CONFIGURED
  }

  let hostname: string
  try {
    hostname = new URL(issuer).hostname
  } catch {
    // A malformed issuer is a misconfiguration, not a sign-in option.
    return NOT_CONFIGURED
  }

  return {
    configured: true,
    siteName: process.env.LEARNHOUSE_KUPLOY_SITE_NAME || hostname,
  }
}

/**
 * FORK (kuploy-learnhouse#96): whether the Kuploy instance is this Academy's
 * sign-in, answered in ONE place because two pages act on the answer.
 *
 * `/login` and `/auth/signup` both decide which doors to show from it, and
 * before this they each worked it out themselves -- `kuployName !== null` on
 * one page and `(props.kuployName ?? null) !== null` on the other. The same
 * answer, in two spellings, with nothing to make them stay the same. Change
 * the rule on one page and the other keeps the old one, no test fails, and a
 * learner signs up by a door she cannot come back through.
 *
 * `siteName` is null on every path `resolveKuploySignIn` refuses and the
 * site's own name on the one it accepts, so a name is exactly the same fact
 * as `configured`. An absent prop is a no: a page that forgot to pass it must
 * not read as a yes.
 */
export function isInstanceTheSignIn(kuployName: string | null | undefined): boolean {
  return (kuployName ?? null) !== null
}

/**
 * FORK (kuploy-learnhouse#84): whether this org still accepts a password, so
 * the sign-up form can stop offering one it knows will be refused.
 *
 * It mirrors `org_allows_academy_passwords`
 * (`apps/api/src/services/auth/kuploy.py:135`) and must keep mirroring it:
 * true on an Academy with no instance sign-in wired up, where a password is
 * all there is, and otherwise the org's own switch decides. The key lives
 * under the section named for the config version, read exactly as
 * `signup.tsx` already reads `signup_mode`.
 *
 * OFF IS THE ANSWER WHENEVER WE CANNOT SEE A YES. No org, no config, a config
 * this build does not understand: every one of those hides the password
 * fields rather than showing them. The bug this exists for is a learner who
 * was handed a password field by default, so a default that shows the field
 * is the bug, not a fallback.
 *
 * ONE DELIBERATE DIFFERENCE FROM THE PYTHON, and the only one. It ends
 * `bool(...)`, so `"yes"` and `1` stored in that column are a yes there; this
 * reads `=== true`, so they are a no here. That is the strict direction and
 * it is the one this issue wants: a value nobody meant as a yes must not
 * hand a learner a password field. Do not "fix" this to match.
 *
 * Nothing is cached here, and nothing this function's caller passes makes
 * that true. The org read is fresh because `RequestBodyWithAuthHeader` sets
 * `cache: 'no-store'` on every API request (`services/utils/ts/requests.ts:63`);
 * its `next` argument is accepted and never read, so the `null`
 * `app/auth/signup/page.tsx` passes is the right shape but not the reason.
 * Freshness is what lets an operator turn the switch back on and get the
 * password path back with no second change — so if that `no-store` ever goes,
 * this page needs its own opt-out.
 */
export function orgAllowsAcademyPasswords(
  org: any,
  instanceIsTheSignIn: boolean
): boolean {
  if (!instanceIsTheSignIn) return true

  const config = org?.config?.config
  if (!config) return false

  // Only a version that starts with "2" is the v2 shape. Everything else is
  // v1, a missing or malformed version included — there is no third branch to
  // fall into, which is why no default is spelled out here.
  const section = String(config.config_version).startsWith('2')
    ? config.admin_toggles
    : config.features

  return section?.members?.allow_academy_passwords === true
}
