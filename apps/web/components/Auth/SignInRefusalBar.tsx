'use client'
import React from 'react'
import { AlertTriangle, Clock, Lock, Mail, Shield, X } from 'lucide-react'
import { useTranslation } from 'react-i18next'
import type { AuthError } from '@services/auth/authErrors'

/**
 * The bar across the top of the sign-in page when the door says no.
 *
 * It lives in its own file so each refusal can be rendered and read in a test
 * (`tests/sign-in-refusal.test.mjs`). The fault behind learnhouse#83 and #87
 * was which branch here runs, and a test that greps the source for a string
 * cannot see that.
 *
 * Wording: a refusal we recognise gets the learner's own language, because
 * most of them read French and the API writes English. Anything we do not
 * recognise shows `message` — the sentence the API wrote — and never a
 * generic one, which is the whole of #87.
 */

export interface SignInRefusalBarProps {
  /**
   * The refusal, exactly as `parseSignInError` read it — one object, not a
   * code here and a sentence there. Three separate props were three chances
   * to hand the bar the wrong one. `null` while the only thing to show is
   * the resent-verification notice.
   */
  refusal: AuthError | null
  verificationResent: boolean
  isResendingVerification: boolean
  onResend: () => void
  onDismiss: () => void
}

/** Codes this bar words itself. Everything else renders `message`. */
const WORDED = [
  'EMAIL_NOT_VERIFIED',
  'ACCOUNT_LOCKED',
  'RATE_LIMITED',
  'SERVICE_UNAVAILABLE',
  // The refusal this whole page is about. It used to fall through with the
  // API's English sentence, so a francophone learner read the verify-email
  // page in French and then this one in English (PR 90 review).
  'PASSWORD_SIGN_IN_DISABLED',
]

export default function SignInRefusalBar({
  refusal,
  verificationResent,
  isResendingVerification,
  onResend,
  onDismiss,
}: SignInRefusalBarProps) {
  const { t } = useTranslation()
  const errorType = refusal?.code ?? null
  const message = refusal?.message ?? ''
  const retryAfter = refusal?.retry_after ?? null

  const unverified = errorType === 'EMAIL_NOT_VERIFIED' && !verificationResent
  const locked = errorType === 'ACCOUNT_LOCKED'
  const limited = errorType === 'RATE_LIMITED'
  const unavailable = errorType === 'SERVICE_UNAVAILABLE'
  const passwordsOff = errorType === 'PASSWORD_SIGN_IN_DISABLED'
  // Anything with no wording of its own. A code we have never seen lands here
  // WITH its sentence, which is the point.
  const asSent = !verificationResent && !(errorType && WORDED.includes(errorType))

  const hint = retryAfter
    ? ` · ${t('auth.try_again_in', { minutes: Math.max(1, Math.ceil(retryAfter / 60)) })}`
    : ''

  const tone = verificationResent
    ? 'bg-green-500 text-white'
    : unverified
      ? 'bg-amber-500 text-white'
      : locked
        ? 'bg-red-500 text-white'
        : passwordsOff
          ? 'bg-sky-600 text-white'
          : limited || unavailable
            ? 'bg-orange-500 text-white'
          : 'bg-red-500 text-white'

  return (
    <div
      className={`w-full px-4 py-3 flex items-center justify-between gap-3 animate-in slide-in-from-top duration-200 ${tone}`}
    >
      <div className="flex items-center gap-3 flex-1 min-w-0">
        {(unverified || verificationResent) && <Mail size={18} className="shrink-0" />}
        {locked && <Lock size={18} className="shrink-0" />}
        {(limited || unavailable) && <Clock size={18} className="shrink-0" />}
        {passwordsOff && <Shield size={18} className="shrink-0" />}
        {asSent && <AlertTriangle size={18} className="shrink-0" />}

        <div className="flex-1 min-w-0">
          {unverified && (
            <div className="flex items-center gap-2 flex-wrap">
              <span className="text-sm font-medium">{t('auth.email_not_verified_message')}</span>
              <button
                type="button"
                onClick={onResend}
                disabled={isResendingVerification}
                className="text-sm underline hover:no-underline disabled:opacity-50"
              >
                {isResendingVerification ? t('common.loading') : t('auth.resend_verification_email')}
              </button>
            </div>
          )}
          {verificationResent && (
            <span className="text-sm font-medium">
              {t('auth.verification_email_resent')} - {t('auth.check_inbox_message')}
            </span>
          )}
          {locked && (
            <span className="text-sm font-medium">
              {t('auth.account_locked')}
              {hint}
            </span>
          )}
          {limited && (
            <span className="text-sm font-medium">
              {t('auth.rate_limited')}
              {hint}
            </span>
          )}
          {unavailable && (
            <span className="text-sm font-medium">
              {t('auth.service_unavailable')}
              {hint}
            </span>
          )}
          {passwordsOff && (
            <span className="text-sm font-medium">{t('auth.password_sign_in_disabled')}</span>
          )}
          {asSent && (
            <span className="text-sm font-medium">
              {message || t('auth.wrong_email_password')}
              {hint}
            </span>
          )}
        </div>
      </div>

      <button
        onClick={onDismiss}
        className="p-1 hover:bg-white/20 rounded transition-colors shrink-0"
      >
        <X size={18} />
      </button>
    </div>
  )
}
