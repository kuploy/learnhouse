'use client'
import { useLHSession } from '@components/Contexts/LHSessionContext'
import React, { useEffect, useState } from 'react'
import { AlertTriangle, CheckCircle, Loader2, Lock, Mail, Ticket, UserPlus, X } from 'lucide-react'
import { useOrg } from '@components/Contexts/OrgContext'
import UserAvatar from '@components/Objects/UserAvatar'
import OpenSignUpComponent from './OpenSignup'
import InviteOnlySignUpComponent from './InviteOnlySignUp'
import { usePathname, useRouter, useSearchParams } from 'next/navigation'
import { validateInviteCode } from '@services/organizations/invites'
import { joinOrg } from '@services/organizations/orgs'
import { getLEARNHOUSE_TOP_DOMAIN_VAL, getUriWithOrg } from '@services/config/config'
import { useAuth } from '@components/Contexts/AuthContext'
import { useTranslation } from 'react-i18next'
import AuthLayout from '@components/Auth/AuthLayout'
import FormLayout, {
  FormField,
  FormLabelAndMessage,
  Input,
} from '@components/Objects/StyledElements/Form/Form'
import * as Form from '@radix-ui/react-form'
import { isInstanceTheSignIn } from '@services/auth/kuploy'

interface SignUpClientProps {
  org: any
  // FORK (kuploy-learnhouse#84): whether this org accepts an Academy password
  // at all. Resolved in the server component from the org's own
  // `allow_academy_passwords` switch -- see `services/auth/kuploy.ts`. False
  // means there is no password to make here, so no password field is drawn.
  passwordsAllowed: boolean
  // The name of the Kuploy instance that signs people in, or null when the
  // operator configured none.
  //
  // FORK (kuploy-learnhouse#92): read on BOTH paths now, not only when
  // `passwordsAllowed` is false. Whether it is null is also the answer to
  // "is the instance the sign-in", which decides the Google button on the
  // password forms -- an org can allow Academy passwords and still have the
  // instance as its sign-in, and that is the case #92 is about.
  kuployName?: string | null
}

function SignUpClient(props: SignUpClientProps) {
  const { t } = useTranslation()
  const session = useLHSession() as any
  const inviteCode = useSearchParams().get('inviteCode') || ''
  // FORK (kuploy-learnhouse#29): read during render, not in an effect, so an
  // invite-only org is never 'open' for the one render that would redirect it.
  // FORK (kuploy-learnhouse#96): asked of `services/auth/kuploy.ts`, the same
  // call `/login` makes, so the two pages cannot answer it differently. #92
  // derived it here instead, in its own spelling, and nothing failed when the
  // two spellings drifted.
  const instanceIsTheSignIn = isInstanceTheSignIn(props.kuployName)
  const config = props.org?.config?.config
  const joinMethod =
    (config?.config_version?.startsWith('2')
      ? config?.admin_toggles?.members?.signup_mode
      : config?.features?.members?.signup_mode) || 'open'

  return (
    <AuthLayout org={props.org} welcomeText={t('auth.invited_to_join')}>
      {joinMethod == 'open' &&
        (session.status == 'authenticated' ? (
          <LoggedInJoinScreen inviteCode={inviteCode} org={props.org} />
        ) : !props.passwordsAllowed ? (
          <InstanceSignUp org={props.org} kuployName={props.kuployName ?? null} />
        ) : (
          <div className="flex-1 flex flex-row">
            <OpenSignUpComponent instanceIsTheSignIn={instanceIsTheSignIn} />
          </div>
        ))}
      {joinMethod == 'inviteOnly' &&
        (inviteCode ? (
          session.status == 'authenticated' ? (
            <LoggedInJoinScreen inviteCode={inviteCode} org={props.org} />
          ) : !props.passwordsAllowed ? (
            // FORK (kuploy-learnhouse#84): the invite-only form asked for a
            // password too, and nothing here used to look at the switch --
            // `instanceIsTheSignIn` only ever guarded the open path above. An
            // invited learner on an org whose switch is off picked a
            // password, confirmed their address, and found out at the sign-in
            // form. The invite code survives the round trip, so they come
            // back to the join screen two lines up.
            <InstanceSignUp org={props.org} kuployName={props.kuployName ?? null} />
          ) : (
            <div className="flex-1 flex flex-row">
              <InviteOnlySignUpComponent
                inviteCode={inviteCode}
                instanceIsTheSignIn={instanceIsTheSignIn}
              />
            </div>
          )
        ) : (
          <NoTokenScreen org={props.org} />
        ))}
    </AuthLayout>
  )
}

// FORK (kuploy-learnhouse#84): what a learner gets instead of the password
// fields on an org whose `allow_academy_passwords` is off: the one door that
// works, and nothing to fill in.
//
// IT REPLACED A REDIRECT TO `/login` (kuploy-learnhouse#29), for two reasons.
// A redirect could not serve the invite-only path at all -- `/login` has no
// invite code and no way to carry one -- and #29's redirect fired on the
// environment flag, so an org that turned the switch back ON still never saw
// a sign-up form. The switch now decides, and it decides on every render.
//
// `callbackUrl` is this page's own path and query, so an invited learner
// returns to `/signup?inviteCode=...` and the join screen above takes over.
// A bare `/redirect_from_auth`, which is what `/login` sends, would drop the
// invite on the floor.
export const instanceCallbackUrl = (pathname: string, search: string) =>
  search ? `${pathname}?${search}` : pathname

// Exported only so a test can call the button's handler. The markup says
// which words the card shows; it cannot say where the button goes, and
// `signIn('google', ...)` or a dropped org cookie looks identical in it.
export const InstanceSignUp = ({ org, kuployName }: { org: any; kuployName: string | null }) => {
  const { t } = useTranslation()
  const { signIn } = useAuth()
  const pathname = usePathname()
  const search = useSearchParams().toString()

  const goToInstance = () => {
    if (org?.slug) {
      const topDomain = getLEARNHOUSE_TOP_DOMAIN_VAL()
      const isSecure = window.location.protocol === 'https:'
      const secureAttr = isSecure ? '; secure' : ''
      const baseAttributes = `; path=/; SameSite=Lax${secureAttr}`
      const domainAttr = topDomain === 'localhost' ? '' : `; domain=.${topDomain}`
      document.cookie = `LH_oauth_orgslug=${org.slug}${baseAttributes}${domainAttr}`
      document.cookie = `LH_oauth_org_id=${org.id}${baseAttributes}${domainAttr}`
    }
    signIn('kuploy', { callbackUrl: instanceCallbackUrl(pathname, search) })
  }

  return (
    <div className="flex-1 flex flex-row">
      <div className="m-auto w-full max-w-sm px-6 py-8 sm:py-0">
        <div className="mb-8">
          <h1 className="text-2xl font-bold text-gray-900">{t('auth.join_organization')}</h1>
          {/* The same sentence the login card uses, so the two doors read
              alike and no new string needs translating into 22 locales. The
              operator's site name is interpolated; the words around it are
              translated.

              `kuployName` is never null here: this card only renders when the
              switch said no, and the switch is only asked when the instance
              IS configured, which is the one case `resolveKuploySignIn`
              returns a name for (`services/auth/kuploy.ts`). */}
          <p className="text-gray-500 mt-1">
            {t('auth.kuploy_sign_in_desc', { name: kuployName })}
          </p>
        </div>

        <div className="bg-white rounded-xl p-6 nice-shadow">
          {/* Alone in the card. There is no "use a password instead" escape
              hatch as there is on `/login`: that hatch exists because the
              org's switch may be on, and this branch only runs when it is
              off. */}
          <button
            onClick={goToInstance}
            className="flex items-center justify-center gap-2 w-full py-2.5 bg-gray-900 text-white font-medium rounded-lg hover:bg-gray-800 transition-colors"
          >
            <Lock size={16} />
            <span>{t('auth.kuploy_continue_with', { name: kuployName })}</span>
          </button>
        </div>
      </div>
    </div>
  )
}

// FORK (kuploy-learnhouse#45): a member has nothing to join. An invite link is
// left alone. The link is read from the URL, so the redirect cannot run before
// the page has noticed it.
const useRedirectMember = (activeOrg: any, hold = false) => {
  const session = useLHSession() as any
  const router = useRouter()
  const hasInvite = !!useSearchParams().get('inviteCode')
  const isMember =
    session?.data?.user?.is_superadmin ||
    !!session?.data?.roles?.some((r: any) => r.org?.id === activeOrg?.id)
  const redirect = isMember && !hasInvite && !hold

  useEffect(() => {
    if (redirect) router.replace(getUriWithOrg(activeOrg.slug, '/'))
  }, [redirect, activeOrg?.slug, router])
}

interface JoinScreenProps {
  inviteCode: string
  org: any
}

const LoggedInJoinScreen = ({ inviteCode, org }: JoinScreenProps) => {
  const { t } = useTranslation()
  const session = useLHSession() as any
  const contextOrg = useOrg() as any
  const activeOrg = contextOrg || org
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [error, setError] = useState('')
  const [success, setSuccess] = useState('')
  const [showMessage, setShowMessage] = useState(false)
  const router = useRouter()

  useRedirectMember(activeOrg, isSubmitting || !!success)

  const join = async () => {
    setIsSubmitting(true)
    setError('')
    setSuccess('')
    setShowMessage(false)

    const res = await joinOrg(
      { org_id: activeOrg.id, user_id: session?.data?.user?.user_uuid, invite_code: inviteCode },
      null,
      session.data?.tokens?.access_token
    )

    if (res.success) {
      setSuccess(typeof res.data === 'string' ? res.data : t('auth.join_organization_success'))
      setShowMessage(true)
      // Refresh session so the new org membership appears in session.data.roles
      await session.update?.(true)
      setTimeout(() => {
        router.push(getUriWithOrg(activeOrg.slug, '/'))
      }, 2000)
    } else {
      const detail = res.data?.detail
      let errorMsg = t('common.something_went_wrong')
      if (typeof detail === 'string') {
        errorMsg = detail
      } else if (Array.isArray(detail) && detail.length > 0) {
        errorMsg = detail[0]?.msg || t('common.something_went_wrong')
      }
      setError(errorMsg)
      setShowMessage(true)
    }
    setIsSubmitting(false)
  }

  return (
    <>
      {/* Message Top Bar */}
      {showMessage && (error || success) && (
        <div className={`
          w-full px-4 py-3 flex items-center justify-between gap-3 animate-in slide-in-from-top duration-200
          ${error ? 'bg-red-500 text-white' : 'bg-green-500 text-white'}
        `}>
          <div className="flex items-center gap-3 flex-1 min-w-0">
            {error ? <AlertTriangle size={18} className="shrink-0" /> : <CheckCircle size={18} className="shrink-0" />}
            <span className="text-sm font-medium">{error || success}</span>
          </div>
          <button
            onClick={() => setShowMessage(false)}
            className="p-1 hover:bg-white/20 rounded transition-colors shrink-0"
          >
            <X size={18} />
          </button>
        </div>
      )}

      <div className="flex-1 flex flex-row">
        <div className="m-auto w-full max-w-sm px-6 py-8 sm:py-0">
          {/* Header */}
          <div className="mb-8 text-center">
            <h1 className="text-2xl font-bold text-gray-900">{t('auth.join_organization')}</h1>
            <p className="text-gray-500 mt-1">{t('auth.join_organization_desc')}</p>
          </div>

          {/* Join Card */}
          <div className="bg-white rounded-xl p-6 nice-shadow">
            <div className="flex flex-col items-center gap-6">
              {/* User Info */}
              <div className="flex items-center gap-3">
                <UserAvatar rounded="rounded-xl" border="border-2" width={48} />
                <div>
                  <p className="font-medium text-gray-900">{session.data?.user?.first_name} {session.data?.user?.last_name}</p>
                  <p className="text-sm text-gray-500">@{session.data?.user?.username}</p>
                </div>
              </div>

              {/* Organization Info */}
              <div className="w-full text-center py-4 bg-gray-50 rounded-lg">
                <p className="text-sm text-gray-500 mb-1">{t('auth.joining')}</p>
                <p className="font-semibold text-gray-900 text-lg">{activeOrg?.name}</p>
              </div>

              {/* Join Button or Verification Warning */}
              {session.data?.user?.email_verified === false ? (
                <div className="w-full bg-amber-50 border border-amber-200 rounded-lg p-4 text-center">
                  <Mail size={24} className="mx-auto mb-2 text-amber-600" />
                  <p className="font-semibold text-amber-800 mb-1">{t('auth.email_verification_required')}</p>
                  <p className="text-sm text-amber-700">{t('auth.email_verification_required_join')}</p>
                </div>
              ) : (
                <button
                  onClick={join}
                  disabled={isSubmitting}
                  className="w-full bg-black text-white font-semibold text-center py-2.5 rounded-lg hover:bg-gray-800 transition-colors disabled:opacity-50 flex items-center justify-center gap-2"
                >
                  {isSubmitting ? (
                    <Loader2 size={18} className="animate-spin" />
                  ) : (
                    <>
                      <UserPlus size={18} />
                      {t('auth.join_organization')}
                    </>
                  )}
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </>
  )
}

interface NoTokenScreenProps {
  org: any
}

const NoTokenScreen = ({ org }: NoTokenScreenProps) => {
  const { t } = useTranslation()
  const session = useLHSession() as any
  const contextOrg = useOrg() as any
  const activeOrg = contextOrg || org
  const router = useRouter()
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [inviteCode, setInviteCode] = useState('')
  const [error, setError] = useState('')
  const [success, setSuccess] = useState('')
  const [showMessage, setShowMessage] = useState(false)

  useRedirectMember(activeOrg)

  const validateCode = async (e: React.FormEvent) => {
    e.preventDefault()
    setIsSubmitting(true)
    setError('')
    setSuccess('')
    setShowMessage(false)

    const res = await validateInviteCode(activeOrg?.id, inviteCode, session?.data?.tokens?.access_token)

    if (res.success) {
      setSuccess(t('auth.invite_code_valid'))
      setShowMessage(true)
      setTimeout(() => {
        router.push(`/signup?inviteCode=${inviteCode}`)
      }, 1500)
    } else {
      setError(t('auth.invite_code_invalid'))
      setShowMessage(true)
    }
    setIsSubmitting(false)
  }

  return (
    <>
      {/* Message Top Bar */}
      {showMessage && (error || success) && (
        <div className={`
          w-full px-4 py-3 flex items-center justify-between gap-3 animate-in slide-in-from-top duration-200
          ${error ? 'bg-red-500 text-white' : 'bg-green-500 text-white'}
        `}>
          <div className="flex items-center gap-3 flex-1 min-w-0">
            {error ? <AlertTriangle size={18} className="shrink-0" /> : <CheckCircle size={18} className="shrink-0" />}
            <span className="text-sm font-medium">{error || success}</span>
          </div>
          <button
            onClick={() => setShowMessage(false)}
            className="p-1 hover:bg-white/20 rounded transition-colors shrink-0"
          >
            <X size={18} />
          </button>
        </div>
      )}

      <div className="flex-1 flex flex-row">
        <div className="m-auto w-full max-w-sm px-6 py-8 sm:py-0">
          {/* Header */}
          <div className="mb-8 text-center">
            <h1 className="text-2xl font-bold text-gray-900">{t('auth.invite_required')}</h1>
            <p className="text-gray-500 mt-1">{t('auth.invite_required_desc', { org: activeOrg?.name })}</p>
          </div>

          {/* Invite Code Card */}
          <div className="bg-white rounded-xl p-6 nice-shadow">
            <FormLayout onSubmit={validateCode}>
              <FormField name="invite_code">
                <FormLabelAndMessage
                  label={t('auth.invite_code')}
                  message={undefined}
                />
                <Form.Control asChild>
                  <Input
                    onChange={(e) => setInviteCode(e.target.value)}
                    value={inviteCode}
                    type="text"
                    placeholder={t('auth.enter_invite_code')}
                    required
                  />
                </Form.Control>
              </FormField>

              <div className="pt-2">
                <Form.Submit asChild>
                  <button
                    disabled={isSubmitting || !inviteCode}
                    className="w-full bg-black text-white font-semibold text-center py-2.5 rounded-lg hover:bg-gray-800 transition-colors disabled:opacity-50 flex items-center justify-center gap-2"
                  >
                    {isSubmitting ? (
                      <Loader2 size={18} className="animate-spin" />
                    ) : (
                      <>
                        <Ticket size={18} />
                        {t('auth.validate_invite')}
                      </>
                    )}
                  </button>
                </Form.Submit>
              </div>
            </FormLayout>
          </div>
        </div>
      </div>
    </>
  )
}

export default SignUpClient
