import React from 'react';

interface BrandLogoProps {
  variant?: 'emerald' | 'magenta';
  size?: number;
  showText?: boolean;
  badge?: string;
}

export const BrandMarkSvg: React.FC<{ variant?: 'emerald' | 'magenta'; size?: number }> = ({
  variant = 'emerald',
  size = 26,
}) => {
  const isMagenta = variant === 'magenta';
  const gradId = isMagenta ? 'veripr-mark-m' : 'veripr-mark-e';
  const c1 = isMagenta ? '#F472B6' : '#34D399';
  const c2 = isMagenta ? '#EC4899' : '#2BDE5E';
  const strokeSoft = isMagenta ? 'rgba(236, 72, 153, 0.45)' : 'rgba(43, 222, 94, 0.45)';
  const bgFill = isMagenta ? 'rgba(236, 72, 153, 0.12)' : 'rgba(43, 222, 94, 0.12)';

  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 32 32"
      fill="none"
      xmlns="http://www.w3.org/2000/svg"
      aria-hidden="true"
      style={{ flexShrink: 0, display: 'block' }}
    >
      <defs>
        <linearGradient id={gradId} x1="4" y1="4" x2="28" y2="28" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stopColor={c1} />
          <stop offset="100%" stopColor={c2} />
        </linearGradient>
      </defs>
      <rect x="1" y="1" width="30" height="30" rx="8" fill={bgFill} stroke={strokeSoft} strokeWidth="1.25" />
      <path
        d="M8.5 9.5L15.1 22.8C15.5 23.6 16.6 23.6 17.0 22.8L23.5 9.5"
        stroke="#FFFFFF"
        strokeWidth="2.6"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path
        d="M15.4 17.6L18.4 20.5L25.2 12.2"
        stroke={`url(#${gradId})`}
        strokeWidth="2.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
};

const BrandLogo: React.FC<BrandLogoProps> = ({
  variant = 'emerald',
  size = 26,
  showText = true,
  badge,
}) => {
  const isMagenta = variant === 'magenta';
  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 9, lineHeight: 1 }}>
      <BrandMarkSvg variant={variant} size={size} />
      {showText && (
        <span
          style={{
            color: '#FFFFFF',
            fontSize: Math.round(size * 0.65),
            fontWeight: 700,
            letterSpacing: '-0.03em',
            fontFamily: '-apple-system, BlinkMacSystemFont, "Segoe UI", Inter, Helvetica, Arial, sans-serif',
          }}
        >
          Veri<span style={{ color: isMagenta ? '#F472B6' : '#2BDE5E' }}>PR</span>
        </span>
      )}
      {badge && (
        <span
          style={{
            fontSize: 10,
            fontWeight: 700,
            letterSpacing: '0.07em',
            textTransform: 'uppercase',
            padding: '2px 7px',
            borderRadius: 999,
            background: isMagenta ? 'rgba(236, 72, 153, 0.15)' : 'rgba(43, 222, 94, 0.14)',
            border: isMagenta ? '1px solid rgba(236, 72, 153, 0.45)' : '1px solid rgba(43, 222, 94, 0.42)',
            color: isMagenta ? '#F472B6' : '#3FB950',
          }}
        >
          {badge}
        </span>
      )}
    </span>
  );
};

export default BrandLogo;
