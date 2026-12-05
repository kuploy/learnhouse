import { Metadata } from 'next'
import { getOrganizationContextInfo } from '@services/organizations/orgs'
import { getOrgSlug } from '@services/org/orgResolution'
import SignUpClient from './signup'
import {
  orgAllowsAcademyPasswords,
  resolveKuploySignIn,
} from '@services/auth/kuploy'
import { Suspense } from 'react'
import PageLoading from '@components/Objects/Loaders/PageLoading'
import OrgNotFound from '@components/Objects/StyledElements/Error/OrgNotFound'

export async function generateMetadata(): Promise<Metadata> {
  const orgslug = await getOrgSlug()

  if (!orgslug) {
    return { title: 'Sign up — LearnHouse' }
  }

  let org: any = null
  try {
    org = await getOrganizationContextInfo(orgslug, null)
  } catch {
    // Stale cookie or unknown org — fall back to generic title
  }

  return {
    title: 'Sign up' + ` — ${org?.name || 'LearnHouse'}`,
    robots: { index: false, follow: false },
  }
}

const SignUp = async () => {
  const orgslug = await getOrgSlug()

  if (!orgslug) {
    return <OrgNotFound />
  }

  let org: any = null
  try {
    org = await getOrganizationContextInfo(orgslug, null)
  } catch {
    return <OrgNotFound />
  }

  if (!org) {
    return <OrgNotFound />
  }

  // FORK (kuploy-learnhouse#84): resolved here, in the server component that
  // already has the org in hand, and handed down as props. Two reasons it is
  // not fetched from the client, both of them this issue's Pain: a fetch
  // starts with no answer, and a form that renders the password fields while
  // it waits is exactly the field a learner should never have been offered.
  // `services/auth/kuploy.ts` says why the login card does the same.
  const { configured, siteName } = resolveKuploySignIn()

  return (
    <>
      <Suspense fallback={<PageLoading />}>
        <SignUpClient
          org={org}
          passwordsAllowed={orgAllowsAcademyPasswords(org, configured)}
          kuployName={siteName}
        />
      </Suspense>
    </>
  )
}

export default SignUp
