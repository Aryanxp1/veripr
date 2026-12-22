import { useState, useEffect } from 'react';

export interface Breakpoints {
  isMobile: boolean;
  isTablet: boolean;
  isDesktop: boolean;
}

function getBreakpoints(): Breakpoints {
  const w = window.innerWidth;
  return {
    isMobile: w < 768,
    isTablet: w >= 768 && w <= 1024,
    isDesktop: w > 1024,
  };
}

export function useResponsive(): Breakpoints {
  const [bp, setBp] = useState<Breakpoints>(() => getBreakpoints());
  useEffect(() => {
    const handleResize = () => setBp(getBreakpoints());
    window.addEventListener('resize', handleResize);
    return () => window.removeEventListener('resize', handleResize);
  }, []);
  return bp;
}

export function useSectionTitleStyle() {
  const { isMobile, isTablet } = useResponsive();
  if (isMobile) return { fontSize: 28, lineHeight: '34px' };
  if (isTablet) return { fontSize: 36, lineHeight: '42px' };
  return { fontSize: 48, lineHeight: '52px' };
}
