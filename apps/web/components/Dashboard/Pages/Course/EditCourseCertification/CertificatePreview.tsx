import React, { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useOrg } from '@components/Contexts/OrgContext';
import { getOrgLogoMediaDirectory } from '@services/media/media';

// FORK (kuploy): one certificate design, wearing the organization's logo, name,
// colour and font. The screen and the PDF are the same DOM node, so they cannot
// drift apart. Inline hex styles only: html2canvas cannot read oklch colours.
const WIDTH = 1123; // A4 landscape at 96dpi
const HEIGHT = 794;
const INK = '#14202e';
const MUTED = '#516073';

// Used only when the organization has no colour of its own.
const PATTERN_COLORS: Record<string, string> = {
  royal: '#b45309', tech: '#0e7490', nature: '#15803d', geometric: '#7c3aed',
  vintage: '#c2410c', waves: '#1d4ed8', minimal: '#374151', professional: '#334155',
  academic: '#3730a3', modern: '#1d4ed8',
};

// A username that looks like an email address is never printed.
export const learnerName = (user: any): string =>
  [user?.first_name, user?.last_name].filter(Boolean).join(' ') ||
  (user?.username?.includes('@') ? '' : user?.username) ||
  '';

export async function downloadCertificatePdf(container: HTMLElement | null, name: string) {
  const node = container?.querySelector<HTMLElement>('[data-certificate]');
  if (!node) throw new Error('No certificate on the page');
  const [{ default: html2canvas }, { default: jsPDF }] = await Promise.all([
    import('html2canvas'),
    import('jspdf'),
  ]);
  // Copy it out of the scaled-down frame so it is captured at full size.
  const holder = document.createElement('div');
  holder.style.cssText = `position:absolute;left:-9999px;top:0;width:${WIDTH}px;height:${HEIGHT}px`;
  const copy = node.cloneNode(true) as HTMLElement;
  copy.style.transform = 'none';
  holder.appendChild(copy);
  document.body.appendChild(holder);
  // html2canvas draws text too low when images are display:block (Tailwind's reset).
  const fix = document.createElement('style');
  fix.textContent = 'body > div:last-child img { display: inline-block; }';
  document.head.appendChild(fix);
  try {
    await document.fonts.ready;
    const canvas = await html2canvas(copy, {
      width: WIDTH,
      height: HEIGHT,
      scale: 2,
      useCORS: true,
      backgroundColor: '#ffffff',
    });
    const pdf = new jsPDF('landscape', 'mm', 'a4');
    pdf.addImage(canvas.toDataURL('image/png'), 'PNG', 0, 0, 297, 210);
    pdf.save(`${name.replace(/[^\p{L}\p{N}]+/gu, '_')}_Certificate.pdf`);
  } finally {
    holder.remove();
    fix.remove();
  }
}

interface CertificatePreviewProps {
  certificationName: string;
  certificatePattern: string;
  certificateInstructor?: string;
  certificateId?: string;
  awardedAt?: string;
  qrCodeLink?: string;
  learner?: string;
}

const CertificatePreview: React.FC<CertificatePreviewProps> = ({
  certificationName,
  certificatePattern,
  certificateInstructor,
  certificateId,
  awardedAt,
  qrCodeLink,
  learner
}) => {
  const [qrCodeUrl, setQrCodeUrl] = useState<string>('');
  const [scale, setScale] = useState(0);
  const frame = useRef<HTMLDivElement>(null);
  const org = useOrg() as any;
  const { t, i18n } = useTranslation();

  useEffect(() => {
    const element = frame.current;
    if (!element) return;
    const observer = new ResizeObserver(([entry]) => setScale(entry.contentRect.width / WIDTH));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  // Generate QR code
  useEffect(() => {
    const generateQRCode = async () => {
      try {
        const certificateData = qrCodeLink || `${certificateId}`;
        const QRCode = (await import('qrcode')).default;
        const qrUrl = await QRCode.toDataURL(certificateData, {
          width: 185,
          margin: 1,
          color: {
            dark: '#000000',
            light: '#FFFFFF'
          },
          errorCorrectionLevel: 'M',
          type: 'image/png'
        });
        setQrCodeUrl(qrUrl);
      } catch (error) {
        console.error('Error generating QR code:', error);
      }
    };

    generateQRCode();
  }, [certificateId, qrCodeLink]);
  const general = org?.config?.config?.customization?.general || org?.config?.config?.general;
  const color = org?.config?.config?.customization?.general?.color || org?.config?.config?.general?.color || '';
  const accent = /^#[0-9a-f]{3,8}$/i.test(color) ? color : PATTERN_COLORS[certificatePattern] || PATTERN_COLORS.professional;
  const font = general?.font ? `'${general.font}', ` : '';
  const date = (awardedAt ? new Date(awardedAt) : new Date()).toLocaleDateString(i18n.language, {
    year: 'numeric',
    month: 'long',
    day: 'numeric',
  });

  const field = (label: string, value: string) => (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
      <div style={{ fontSize: 14, color: MUTED }}>{label}</div>
      <div style={{ fontSize: 16, fontWeight: 500 }}>{value}</div>
    </div>
  );

  return (
    <div ref={frame} className="w-full overflow-hidden shadow-sm" style={{ aspectRatio: `${WIDTH} / ${HEIGHT}` }}>
      <div
        data-certificate
        lang={i18n.language}
        style={{
          width: WIDTH, height: HEIGHT, display: 'flex', background: '#ffffff', color: INK,
          fontFamily: `${font}system-ui, sans-serif`, textAlign: 'left',
          transform: `scale(${scale})`, transformOrigin: 'top left',
        }}
      >
        <div style={{ width: 20, background: accent }} />
        <div style={{ flex: 1, minWidth: 0, padding: '64px 80px 56px 72px', display: 'flex', flexDirection: 'column', justifyContent: 'space-between' }}>
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 24, minHeight: 64 }}>
            {org?.logo_image ? (
              <img
                src={getOrgLogoMediaDirectory(org.org_uuid, org.logo_image)}
                alt=""
                style={{ maxHeight: 64, maxWidth: 260, objectFit: 'contain' }}
              />
            ) : <span />}
            <div style={{ fontSize: 18, fontWeight: 500, color: MUTED }}>{org?.name}</div>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: 20 }}>
            <div style={{ fontSize: 22, fontWeight: 500, color: accent }}>{t('certificate.completion_title')}</div>
            <div style={{ fontSize: 56, fontWeight: 700, lineHeight: 1.15, overflowWrap: 'anywhere' }}>
              {learner ?? t('certificate.learner_name')}
            </div>
            <div style={{ width: 96, height: 4, background: accent }} />
            <div style={{ fontSize: 20, color: MUTED }}>{t('certificate.has_completed')}</div>
            <div style={{ fontSize: 34, fontWeight: 500, lineHeight: 1.25, maxWidth: 760 }}>
              {certificationName || t('certificate.course_name')}
            </div>
          </div>

          <div style={{ display: 'flex', alignItems: 'flex-end', justifyContent: 'space-between', gap: 24, borderTop: '1px solid #d5dce4', paddingTop: 28 }}>
            <div style={{ display: 'flex', gap: 40 }}>
              {field(t('certificate.date'), date)}
              {field(t('certificate.number'), certificateId || 'AB-20260101-0000-00000000')}
              {certificateInstructor ? field(t('roles.instructor'), certificateInstructor) : null}
            </div>
            <div style={{ display: 'flex', alignItems: 'flex-end', gap: 16 }}>
              <div style={{ fontSize: 14, color: MUTED, textAlign: 'right', maxWidth: 130 }}>{t('certificate.scan_to_check')}</div>
              {qrCodeUrl ? <img src={qrCodeUrl} alt={t('certificate.scan_to_check')} style={{ width: 96, height: 96 }} /> : null}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};

export default CertificatePreview;
