import { getOrganizationContextInfo } from '@services/organizations/orgs'
import { getOrgSlug } from '@services/org/orgResolution'
import ForgotPasswordClient from './forgot'
import { isInstanceTheSignIn, resolveKuploySignIn } from '@services/auth/kuploy'
import { Metadata } from 'next'
import OrgNotFound from '@components/Objects/StyledElements/Error/OrgNotFound'

export async function generateMetadata(): Promise<Metadata> {
  const orgslug = await getOrgSlug()

  if (!orgslug) {
    return { title: 'Forgot Password — LearnHouse' }
  }

  let org: any = null
  try {
    org = await getOrganizationContextInfo(orgslug, {
      revalidate: 60,
      tags: ['organizations'],
    })
  } catch {
    // Stale cookie or unknown org — fall back to generic title
  }

  return {
    title: 'Forgot Password' + ` — ${org?.name || 'LearnHouse'}`,
    robots: { index: false, follow: false },
  }
}

const ForgotPasswordPage = async () => {
  const orgslug = await getOrgSlug()

  if (!orgslug) {
    return <OrgNotFound />
  }

  let org: any = null
  try {
    org = await getOrganizationContextInfo(orgslug, {
      revalidate: 60,
      tags: ['organizations'],
    })
  } catch {
    return <OrgNotFound />
  }

  if (!org) {
    return <OrgNotFound />
  }

  return (
    // FORK (kuploy-learnhouse#96): the same call `/login` and `/auth/signup`
    // make, on the same `siteName` they read. This page used to take
    // `configured` instead. Both fields come from `resolveKuploySignIn`, so
    // they agreed -- but the sentence a learner reads here was then picked by
    // a different test than the one choosing her doors on the other two
    // pages, and nothing held the two fields together.
    <ForgotPasswordClient
      org={org}
      instanceIsTheSignIn={isInstanceTheSignIn(resolveKuploySignIn().siteName)}
    />
  )
}

export default ForgotPasswordPage
