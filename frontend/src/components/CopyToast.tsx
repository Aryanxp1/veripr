import React from 'react';
import { createPortal } from 'react-dom';
import type { CopyNotice } from '../hooks/useCopyToast';

export default function CopyToast({ toast }: { toast: CopyNotice | null }) {
  return createPortal(
    <div role="status" aria-atomic="true" className="pointer-events-none fixed left-1/2 top-[88px] z-[9999] -translate-x-1/2">
      {toast && (
        <div key={toast.id} className="rounded-md border border-white/20 bg-white/10 px-3.5 py-[5px] text-xs text-white/85 backdrop-blur-sm">
          {toast.copied ? 'Copied!' : 'Copy failed'}
        </div>
      )}
    </div>,
    document.body,
  );
}
