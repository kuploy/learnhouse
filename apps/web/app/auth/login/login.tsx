'use client'
import FormLayout, {
  FormField,
  FormLabelAndMessage,
  Input,
} from '@components/Objects/StyledElements/Form/Form'
import * as Form from '@radix-ui/react-form'
import { useFormik } from 'formik'
import React, { useState, useEffect } from 'react'
import { Lock, Shield } from 'lucide-react'
import { checkSSOEnabled, redirectToSSOLogin } from '@services/auth/sso'
import { useRouter } from 'next/navigation'
import Link from 'next/link'
import { useAuth } from '@components/Contexts/AuthContext'
import { getLEARNHOUSE_TOP_DOMAIN_VAL, getDeploymentMode } from '@services/config/config'
import { useLHSession } from '@components/Contexts/LHSessionContext'
import { useTranslation } from 'react-i18next'
import { resendVerificationEmail } from '@services/auth/auth'
import AuthLayout from '@components/Auth/AuthLayout'
import { useLHAnalytics, AnalyticsEvent } from '@services/analytics'
import SignInRefusalBar from '@components/Auth/SignInRefusalBar'
import { parseSignInError, type AuthError } from '@services/auth/authErrors'
import { isInstanceTheSignIn } from '@services/auth/kuploy'

interface LoginClientProps {
  org: any
  // FORK (kuploy-cloud#1443): the name of the Kuploy instance that signs
  // people in for this Academy, or null when the operator configured none.
  // Resolved in the server component so the card paints once — see
  // `services/auth/kuploy.ts`.
  kuployName?: string | null
}

const LoginClient = (props: LoginClientProps) => {
  const { t } = useTranslation()
  const { signIn } = useAuth()
  const { track } = useLHAnalytics('public')
  const [isSubmitting, setIsSubmitting] = useState(false)
  const [ssoEnabled, setSsoEnabled] = useState(false)
  const [ssoLoading, setSsoLoading] = useState(false)
  const _router = useRouter();
  const _session = useLHSession() as any;

  // Error state with type information
  // One refusal, not a code in one state and its sentence in another: the
  // page used to keep four, and `setError` without `setShowErrorModal(true)`
  // put a message nowhere (the SSO and resend failures below).
  const [refusal, setRefusal] = useState<AuthError | null>(null)
  const [unverifiedEmail, setUnverifiedEmail] = useState<string | null>(null)
  const [isResendingVerification, setIsResendingVerification] = useState(false)
  const [verificationResent, setVerificationResent] = useState(false)

  // FORK (kuploy-cloud#1443): the Kuploy instance that runs this Academy can
  // be its own sign-in. The button only appears when the operator configured
  // one, and the site's own name is interpolated into a translated sentence:
  // the name is the operator's, the words around it are not.
  const kuployName = props.kuployName ?? null

  // FORK (kuploy-cloud#1443): when the instance is this Academy's sign-in, the
  // form starts hidden. A trainee arriving from that site has one account —
  // theirs on the site — and a password field is an invitation to make a
  // second credential the operator cannot revoke: remove someone from the
  // instance and an Academy password they once set still opens the courses.
  // So the form is still reachable, one click away, for anyone who has one.
  const [showPasswordForm, setShowPasswordForm] = useState(false)
  // FORK (kuploy-learnhouse#96): asked of `services/auth/kuploy.ts`, not
  // worked out here, so `/signup` cannot answer it differently.
  const instanceIsTheSignIn = isInstanceTheSignIn(kuployName)
  const passwordFormShown = !instanceIsTheSignIn || showPasswordForm

  const handleKuploySignIn = () => {
    if (props.org?.slug) {
      const topDomain = getLEARNHOUSE_TOP_DOMAIN_VAL();
      const isSecure = window.location.protocol === 'https:';
      const secureAttr = isSecure ? '; secure' : '';
      const baseAttributes = `; path=/; SameSite=Lax${secureAttr}`;
      const domainAttr = topDomain === 'localhost' ? '' : `; domain=.${topDomain}`;
      document.cookie = `LH_oauth_orgslug=${props.org.slug}${baseAttributes}${domainAttr}`;
      document.cookie = `LH_oauth_org_id=${props.org.id}${baseAttributes}${domainAttr}`;
    }
    signIn('kuploy', { callbackUrl: `${window.location.origin}/redirect_from_auth` });
  };

  const handleGoogleSignIn = () => {
    track(AnalyticsEvent.LoginGoogleClicked)
    // Store org context in cookies before OAuth redirect
    if (props.org?.slug) {
      const topDomain = getLEARNHOUSE_TOP_DOMAIN_VAL();
      const isSecure = window.location.protocol === 'https:';
      const secureAttr = isSecure ? '; secure' : '';
      const baseAttributes = `; path=/; SameSite=Lax${secureAttr}`;
      const domainAttr = topDomain === 'localhost' ? '' : `; domain=.${topDomain}`;
      document.cookie = `LH_oauth_orgslug=${props.org.slug}${baseAttributes}${domainAttr}`;
      document.cookie = `LH_oauth_org_id=${props.org.id}${baseAttributes}${domainAttr}`;
    }
    // Use absolute URL with current origin for custom domain support
    signIn('google', { callbackUrl: `${window.location.origin}/redirect_from_auth` });
  };

  // Check if SSO is enabled for this organization (requires enterprise plan)
  useEffect(() => {
    const checkSSO = async () => {
      // SSO is only available for enterprise plan (requires EE or SaaS/enterprise)
      const orgConfig = props.org?.config?.config
      const plan = orgConfig?.plan ?? orgConfig?.cloud?.plan
      const mode = getDeploymentMode()
      if (mode === 'oss' || (mode === 'saas' && plan !== 'enterprise')) {
        setSsoEnabled(false)
        return
      }

      if (props.org?.slug) {
        try {
          const result = await checkSSOEnabled(props.org.slug)
          setSsoEnabled(result.sso_enabled)
        } catch (error) {
          // SSO not available, silently ignore
          console.debug('SSO check failed:', error)
        }
      }
    }
    checkSSO()
  }, [props.org?.slug, props.org?.config?.config?.plan, props.org?.config?.config?.cloud?.plan]) // eslint-disable-line

  const handleSSOLogin = async () => {
    track(AnalyticsEvent.LoginSsoClicked)
    setSsoLoading(true)
    try {
      await redirectToSSOLogin(props.org.slug)
    } catch (error: any) {
      setRefusal({ code: 'SSO_ERROR', message: error.message || t('auth.sso_error') })
      setSsoLoading(false)
    }
  }

  const validate = (values: any) => {
    const errors: any = {}

    if (!values.email) {
      errors.email = t('validation.required')
    } else if (!/^[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}$/i.test(values.email)) {
      errors.email = t('validation.invalid_email')
    }

    if (!values.password) {
      errors.password = t('validation.required')
    } else if (values.password.length < 8) {
      errors.password = t('validation.password_min_length')
    }

    return errors
  }

  const handleResendVerification = async () => {
    if (!unverifiedEmail || !props.org?.id) return

    setIsResendingVerification(true)
    try {
      const res = await resendVerificationEmail(unverifiedEmail, props.org.id)
      if (res.success) {
        setVerificationResent(true)
      } else {
        setRefusal({
          code: 'RESEND_FAILED',
          message: res.error || t('auth.resend_verification_failed'),
        })
      }
    } catch (_err) {
      setRefusal({ code: 'RESEND_FAILED', message: t('auth.resend_verification_failed') })
    } finally {
      setIsResendingVerification(false)
    }
  }

  const formik = useFormik({
    initialValues: {
      email: '',
      password: '',
    },
    validate,
    validateOnBlur: true,
    validateOnChange: true,
    onSubmit: async (values, {validateForm, setErrors, setSubmitting}) => {
      setIsSubmitting(true)
      setRefusal(null)
      setUnverifiedEmail(null)
      setVerificationResent(false)

      const errors = await validateForm(values);
      if (Object.keys(errors).length > 0) {
        setErrors(errors);
        setSubmitting(false);
        setIsSubmitting(false);
        return;
      }

      track(AnalyticsEvent.LoginSubmitted, { has_sso_enabled: ssoEnabled })

      // Use absolute URL with current origin for custom domain support
      const callbackUrl = `${window.location.origin}/redirect_from_auth`;

      const res = await signIn('credentials', {
        redirect: false,
        email: values.email,
        password: values.password,
        callbackUrl
      });

      if (res && res.error) {
        // One reader for every shape that lands in `error`, so a refusal the
        // API worded cannot fall through to "wrong email or password"
        // (learnhouse#83, #87) — see `services/auth/authErrors`.
        const parsed = parseSignInError(res.error)
        setRefusal(parsed)
        if (parsed.code === 'EMAIL_NOT_VERIFIED') {
          setUnverifiedEmail(parsed.email || values.email);
        }
        track(AnalyticsEvent.LoginFailed, { method: 'credentials', error_type: parsed.code })
        setIsSubmitting(false);
      } else {
        track(AnalyticsEvent.LoginSucceeded, { method: 'credentials' })
        // First signIn already authenticated and set cookies — just redirect
        window.location.href = callbackUrl;
      }
    },
  })

  return (
    <AuthLayout org={props.org} welcomeText={t('auth.login_to')}>
        {/* Error Top Bar — each refusal's rendered output is pinned in
            `tests/sign-in-refusal.test.mjs`. */}
        {(refusal || verificationResent) && (
          <SignInRefusalBar
            refusal={refusal}
            verificationResent={verificationResent}
            isResendingVerification={isResendingVerification}
            onResend={handleResendVerification}
            onDismiss={() => {
              setRefusal(null)
              if (verificationResent) setVerificationResent(false)
            }}
          />
        )}

        <div className="flex-1 flex flex-row">
        <div className="m-auto w-full max-w-sm px-6 py-8 sm:py-0">
          {/* Header */}
          <div className="mb-8">
            <h1 className="text-2xl font-bold text-gray-900">{t('auth.welcome_back')}</h1>
            {/* FORK (kuploy-cloud#1443): "enter your credentials" is wrong
                above a single button. The operator's site name is
                interpolated, the way `auth.invite_required_desc` already
                interpolates an org name, so the sentence translates. */}
            <p className="text-gray-500 mt-1">
              {instanceIsTheSignIn
                ? t('auth.kuploy_sign_in_desc', { name: kuployName })
                : t('auth.enter_credentials')}
            </p>
          </div>

          {/* Login Form Card */}
          <div className="bg-white rounded-xl p-6 nice-shadow">
            {/* FORK (kuploy-cloud#1443): first and alone, because for a
                trainee arriving from that site it is the only account they
                have. */}
            {instanceIsTheSignIn && (
              <button
                onClick={handleKuploySignIn}
                className="flex items-center justify-center gap-2 w-full py-2.5 bg-gray-900 text-white font-medium rounded-lg hover:bg-gray-800 transition-colors"
              >
                <Lock size={16} />
                <span>{t('auth.kuploy_continue_with', { name: kuployName })}</span>
              </button>
            )}

            {instanceIsTheSignIn && !showPasswordForm && (
              <button
                onClick={() => setShowPasswordForm(true)}
                className="block w-full text-center text-xs text-gray-500 hover:text-gray-700 transition-colors mt-4"
              >
                {t('auth.kuploy_use_password_instead')}
              </button>
            )}

            {passwordFormShown && (
            <FormLayout onSubmit={formik.handleSubmit}>
              <FormField name="email">
                <FormLabelAndMessage
                  label={t('auth.email')}
                  message={formik.touched.email ? formik.errors.email : undefined}
                />
                <Form.Control asChild>
                  <Input
                    onChange={formik.handleChange}
                    onBlur={formik.handleBlur}
                    value={formik.values.email}
                    type="email"
                  />
                </Form.Control>
              </FormField>

              <FormField name="password">
                <FormLabelAndMessage
                  label={t('auth.password')}
                  message={formik.touched.password ? formik.errors.password : undefined}
                />
                <Form.Control asChild>
                  <Input
                    onChange={formik.handleChange}
                    onBlur={formik.handleBlur}
                    value={formik.values.password}
                    type="password"
                    autoComplete="current-password"
                  />
                </Form.Control>
              </FormField>

              <div className="flex justify-end">
                <Link
                  href="/forgot"
                  className="text-xs text-gray-500 hover:text-gray-700 transition-colors"
                >
                  {t('auth.forgot_password')}
                </Link>
              </div>

              <div className="pt-2">
                <Form.Submit asChild>
                  <button className="w-full bg-black text-white font-semibold text-center py-2.5 rounded-lg hover:bg-gray-800 transition-colors">
                    {isSubmitting ? t('common.loading') : t('auth.login')}
                  </button>
                </Form.Submit>
              </div>
            </FormLayout>
            )}

            {/* FORK (kuploy-cloud#1443): the divider and the other ways in
                belong with the form, so the instance's button stands alone
                until someone asks for a password. The second half of the test
                is not decoration: with the instance signing in, Google is
                hidden, so on an org without enterprise SSO this block holds
                nothing and the divider would announce an empty space. */}
            {passwordFormShown && (!instanceIsTheSignIn || ssoEnabled) && (
            <>
            {/* Divider */}
            <div className="relative my-6">
              <div className="absolute inset-0 flex items-center">
                <div className="w-full border-t border-gray-200"></div>
              </div>
              <div className="relative flex justify-center text-sm">
                <span className="px-3 bg-white text-gray-400">{t('common.or')}</span>
              </div>
            </div>

            {/* Social & SSO Buttons */}
            <div className="space-y-2.5">
              {/* FORK (kuploy-cloud#1443): no Google here when the instance is
                  the sign-in. A Google account is a third credential for the
                  same person, outside the operator's reach, and it is not what
                  their trainees were given. */}
              {!instanceIsTheSignIn && (
              <button
                onClick={handleGoogleSignIn}
                className="flex items-center justify-center gap-2 w-full py-2.5 bg-white border border-gray-200 text-gray-700 font-medium rounded-lg hover:bg-gray-50 transition-colors"
              >
                <img src="https://fonts.gstatic.com/s/i/productlogos/googleg/v6/24px.svg" alt="" className="w-4 h-4" />
                <span>{t('auth.sign_in_with_google')}</span>
              </button>
              )}

              {ssoEnabled && (
                <button
                  onClick={handleSSOLogin}
                  disabled={ssoLoading}
                  className="flex items-center justify-center gap-2 w-full py-2.5 bg-indigo-600 text-white font-medium rounded-lg hover:bg-indigo-700 transition-colors disabled:opacity-50"
                >
                  <Shield size={16} />
                  <span>{ssoLoading ? t('common.loading') : t('auth.sign_in_with_sso')}</span>
                </button>
              )}
            </div>
            </>
            )}
          </div>

          {/* FORK (kuploy-cloud#1443): no sign-up link when the instance is the
              sign-in. Her account already lives on the operator's instance, so
              there is nothing here for her to sign up for.

              FORK (kuploy-learnhouse#97): that is the reason. This used to say
              `/signup` sends people back here, and it does not: #84 replaced
              that redirect with a form, and the only `router.replace` left in
              the sign-up folder sends a member who is already in to their org
              home. The hiding is right; the old reason would have let the next
              reader keep it for something that stopped being true. */}
          {!instanceIsTheSignIn && (
          <p className="text-center text-gray-600 mt-6">
            {t('auth.no_account')}{' '}
            <Link href="/signup" className="font-semibold text-gray-900 hover:underline">
              {t('auth.sign_up')}
            </Link>
          </p>
          )}
        </div>
        </div>
    </AuthLayout>
  )
}

export default LoginClient
