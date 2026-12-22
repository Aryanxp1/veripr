import React, { useEffect, useRef } from 'react';

interface MatrixCell {
  bit: '0' | '1';
  phase: number;
  speed: number;
  tint: number;
}

interface SynapseCurve {
  hubIndex: number;
  x0: number;
  y0: number;
  cx1: number;
  cy1: number;
  cx2: number;
  cy2: number;
  x1: number;
  y1: number;
  particleOffset: number;
  particleSpeed: number;
  secondaryOffset: number;
  alpha: number;
}

function cubicPoint(p0: number, p1: number, p2: number, p3: number, t: number): number {
  const mt = 1 - t;
  return mt * mt * mt * p0 + 3 * mt * mt * t * p1 + 3 * mt * t * t * p2 + t * t * t * p3;
}

interface NeuralMatrixCanvasProps {
  style?: React.CSSProperties;
  variant?: 'emerald' | 'magenta';
}

const THEME_PALETTES = {
  emerald: {
    grid: 'rgba(43, 222, 94, 0.045)',
    glowInner: 'rgba(16, 185, 129, 0.20)',
    glowOuter: 'rgba(6, 78, 59, 0.14)',
    bitBright: 'rgba(134, 239, 172,',
    bitDim: 'rgba(43, 222, 94,',
    port: 'rgba(134, 239, 172, 0.35)',
    photonPrimary: 'rgba(220, 252, 231,',
    photonSecondary: 'rgba(74, 222, 128,',
    bloomOuter: 'rgba(16, 185, 129, 0.28)',
    label: 'rgba(134, 239, 172, 0.72)',
    hubs: [
      { yRatio: 0.23, prefix: '010010', core: '#d1fae5', glow: '#10b981', line: 'rgba(16, 185, 129,' },
      { yRatio: 0.50, prefix: '1010010', core: '#ecfdf5', glow: '#2BDE5E', line: 'rgba(43, 222, 94,' },
      { yRatio: 0.77, prefix: '0101001', core: '#dcfce7', glow: '#34d399', line: 'rgba(52, 211, 153,' },
    ],
  },
  magenta: {
    grid: 'rgba(236, 72, 153, 0.045)',
    glowInner: 'rgba(217, 70, 239, 0.22)',
    glowOuter: 'rgba(112, 26, 117, 0.15)',
    bitBright: 'rgba(249, 168, 212,',
    bitDim: 'rgba(236, 72, 153,',
    port: 'rgba(244, 114, 182, 0.38)',
    photonPrimary: 'rgba(253, 242, 248,',
    photonSecondary: 'rgba(217, 70, 239,',
    bloomOuter: 'rgba(217, 70, 239, 0.30)',
    label: 'rgba(249, 168, 212, 0.78)',
    hubs: [
      { yRatio: 0.23, prefix: '010010', core: '#fae8ff', glow: '#a855f7', line: 'rgba(168, 85, 247,' },
      { yRatio: 0.50, prefix: '1010010', core: '#fdf2f8', glow: '#ec4899', line: 'rgba(236, 72, 153,' },
      { yRatio: 0.77, prefix: '0101001', core: '#ffe4e6', glow: '#f43f5e', line: 'rgba(244, 63, 94,' },
    ],
  },
} as const;

export default function NeuralMatrixCanvas({ style, variant = 'emerald' }: NeuralMatrixCanvasProps) {
  const palette = THEME_PALETTES[variant];
  const HUB_CONFIGS = palette.hubs;
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    const prefersReducedMotion =
      typeof window !== 'undefined' &&
      window.matchMedia &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    let width = 1;
    let height = 1;
    let dpr = 1;
    let rafId = 0;
    let matrixStartX = 0;
    let hubX = 0;
    let cols = 0;
    let rows = 0;
    let cells: MatrixCell[] = [];
    let curves: SynapseCurve[] = [];

    const colStep = 18;
    const rowStep = 18;

    const rebuildScene = () => {
      const parent = canvas.parentElement;
      width = Math.max(1, parent?.clientWidth || window.innerWidth);
      height = Math.max(1, parent?.clientHeight || 680);
      dpr = Math.min(window.devicePixelRatio || 1, 2);

      canvas.width = Math.floor(width * dpr);
      canvas.height = Math.floor(height * dpr);
      canvas.style.width = `${width}px`;
      canvas.style.height = `${height}px`;

      // Right-biased binary matrix region; shared hubX connects orbs directly to curve roots without colliding with left copy.
      matrixStartX = width >= 900 ? width * 0.74 : width * 0.62;
      hubX = width >= 900 ? width * 0.50 : width * 0.24;
      const endYTop = height * 0.06;
      const endYBottom = height * 0.94;

      const branchesPerHub = 26;
      curves = [];
      HUB_CONFIGS.forEach((hub, hubIndex) => {
        const y0 = height * hub.yRatio;
        for (let i = 0; i < branchesPerHub; i++) {
          const frac = branchesPerHub > 1 ? i / (branchesPerHub - 1) : 0.5;
          // Fan across the full height so branches from the 3 hubs interlock smoothly.
          const spreadFrac = 0.04 + frac * 0.92 + Math.sin(i * 1.7 + hubIndex) * 0.018;
          const clampedFrac = Math.max(0.03, Math.min(0.97, spreadFrac));
          const y1 = endYTop + clampedFrac * (endYBottom - endYTop);
          const x1 = matrixStartX - 2 + Math.sin(i * 2.1 + hubIndex) * 6;
          const dx = x1 - hubX;

          const cx1 = hubX + dx * (0.44 + (i % 5) * 0.03);
          const cy1 = y0;
          const cx2 = x1 - dx * (0.38 + ((i + 2) % 4) * 0.03);
          const cy2 = y1;

          curves.push({
            hubIndex,
            x0: hubX,
            y0,
            cx1,
            cy1,
            cx2,
            cy2,
            x1,
            y1,
            particleOffset: ((i * 0.137 + hubIndex * 0.31) % 1),
            particleSpeed: 0.16 + ((i * 19 + hubIndex * 7) % 11) * 0.015,
            secondaryOffset: ((i * 0.137 + hubIndex * 0.31 + 0.5) % 1),
            alpha: 0.14 + (i % 4) * 0.04,
          });
        }
      });

      const matrixWidth = Math.max(0, width - matrixStartX);
      cols = Math.ceil(matrixWidth / colStep) + 1;
      rows = Math.ceil(height / rowStep) + 1;
      cells = [];
      for (let r = 0; r < rows; r++) {
        for (let c = 0; c < cols; c++) {
          const seed = Math.sin(r * 12.9898 + c * 78.233) * 43758.5453;
          const rnd = seed - Math.floor(seed);
          cells.push({
            bit: rnd > 0.48 ? '1' : '0',
            phase: rnd * Math.PI * 2,
            speed: 1.1 + (rnd * 1.9),
            tint: rnd,
          });
        }
      }
    };

    rebuildScene();

    let ro: ResizeObserver | null = null;
    if ('ResizeObserver' in window && canvas.parentElement) {
      ro = new ResizeObserver(rebuildScene);
      ro.observe(canvas.parentElement);
    }

    const startTime = performance.now();

    const drawFrame = (now: number) => {
      const t = prefersReducedMotion ? 2.4 : (now - startTime) * 0.001;

      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, width, height);

      // 1. Subtle architectural tinted grid across the hero backdrop
      ctx.strokeStyle = palette.grid;
      ctx.lineWidth = 1;
      const gridSize = 48;
      ctx.beginPath();
      for (let gx = 0; gx < width; gx += gridSize) {
        ctx.moveTo(gx + 0.5, 0);
        ctx.lineTo(gx + 0.5, height);
      }
      for (let gy = 0; gy < height; gy += gridSize) {
        ctx.moveTo(0, gy + 0.5);
        ctx.lineTo(width, gy + 0.5);
      }
      ctx.stroke();

      // 2. Ambient atmospheric glow matching dark matrix aesthetic
      const rightGlow = ctx.createRadialGradient(
        width * 0.82,
        height * 0.46,
        20,
        width * 0.82,
        height * 0.46,
        width * 0.55
      );
      rightGlow.addColorStop(0, palette.glowInner);
      rightGlow.addColorStop(0.55, palette.glowOuter);
      rightGlow.addColorStop(1, 'rgba(0, 0, 0, 0)');
      ctx.fillStyle = rightGlow;
      ctx.fillRect(0, 0, width, height);

      // 3. Binary Matrix Stream on the right section
      ctx.font = '600 11px "JetBrains Mono", "SF Mono", Menlo, monospace';
      ctx.textBaseline = 'middle';
      for (let r = 0; r < rows; r++) {
        const y = r * rowStep + 10;
        const vertFade = Math.min(1, y / 56) * Math.min(1, (height - y) / 90);
        for (let c = 0; c < cols; c++) {
          const idx = r * cols + c;
          const cell = cells[idx];
          if (!cell) continue;

          if (!prefersReducedMotion && Math.sin(t * 2.5 + cell.phase * 17) > 0.996) {
            cell.bit = cell.bit === '1' ? '0' : '1';
          }

          const x = matrixStartX + c * colStep + 8;
          const colFade = Math.min(1, (x - matrixStartX) / 48);
          const wave = 0.5 + 0.5 * Math.sin(t * cell.speed + cell.phase + c * 0.28 - r * 0.14);
          const alpha = (0.06 + Math.pow(wave, 2.2) * 0.44) * vertFade * (0.35 + 0.65 * colFade);

          if (cell.tint > 0.84 && wave > 0.78) {
            ctx.fillStyle = `${palette.bitBright} ${Math.min(0.85, alpha * 1.45).toFixed(3)})`;
          } else {
            ctx.fillStyle = `${palette.bitDim} ${alpha.toFixed(3)})`;
          }
          ctx.fillText(cell.bit, x, y);
        }
      }

      // Soft readability veil behind left hero text (drawn before hubs/curves so orbs stay luminous)
      const leftVeil = ctx.createLinearGradient(0, 0, width * 0.42, 0);
      leftVeil.addColorStop(0, 'rgba(0, 0, 0, 0.78)');
      leftVeil.addColorStop(0.75, 'rgba(0, 0, 0, 0.35)');
      leftVeil.addColorStop(1, 'rgba(0, 0, 0, 0)');
      ctx.fillStyle = leftVeil;
      ctx.fillRect(0, 0, width * 0.44, height);

      // 4. Branching Bezier neural pathways + terminal pins + travelling signal photons
      ctx.lineWidth = 1;
      for (let i = 0; i < curves.length; i++) {
        const cv = curves[i];
        const hub = HUB_CONFIGS[cv.hubIndex];

        ctx.beginPath();
        ctx.moveTo(cv.x0, cv.y0);
        ctx.bezierCurveTo(cv.cx1, cv.cy1, cv.cx2, cv.cy2, cv.x1, cv.y1);
        ctx.strokeStyle = `${hub.line} ${cv.alpha})`;
        ctx.stroke();

        // Crisp port node where the synapse meets the binary matrix
        ctx.fillStyle = palette.port;
        ctx.fillRect(cv.x1 - 1, cv.y1 - 1, 2.2, 2.2);

        // Travelling light particle #1
        const pt1 = (t * cv.particleSpeed + cv.particleOffset) % 1;
        const px1 = cubicPoint(cv.x0, cv.cx1, cv.cx2, cv.x1, pt1);
        const py1 = cubicPoint(cv.y0, cv.cy1, cv.cy2, cv.y1, pt1);
        const pAlpha1 = Math.sin(pt1 * Math.PI) * 0.92;

        if (pAlpha1 > 0.04) {
          ctx.save();
          ctx.shadowColor = hub.glow;
          ctx.shadowBlur = 8;
          ctx.fillStyle = `${palette.photonPrimary} ${pAlpha1.toFixed(3)})`;
          ctx.beginPath();
          ctx.arc(px1, py1, 1.55, 0, Math.PI * 2);
          ctx.fill();
          ctx.restore();
        }

        // Travelling light particle #2 on alternate curves for rich density
        if (i % 2 === 0) {
          const pt2 = (t * cv.particleSpeed + cv.secondaryOffset) % 1;
          const px2 = cubicPoint(cv.x0, cv.cx1, cv.cx2, cv.x1, pt2);
          const py2 = cubicPoint(cv.y0, cv.cy1, cv.cy2, cv.y1, pt2);
          const pAlpha2 = Math.sin(pt2 * Math.PI) * 0.65;
          if (pAlpha2 > 0.04) {
            ctx.fillStyle = `${palette.photonSecondary} ${pAlpha2.toFixed(3)})`;
            ctx.beginPath();
            ctx.arc(px2, py2, 1.2, 0, Math.PI * 2);
            ctx.fill();
          }
        }
      }

      // 5. Three glowing source orbs anchored at the exact shared hubX root of the Bezier curves
      HUB_CONFIGS.forEach((hub, idx) => {
        const y0 = height * hub.yRatio;
        const pulse = 1 + 0.12 * Math.sin(t * 2.2 + idx * 1.4);
        const radius = 36 * pulse;

        const bloom = ctx.createRadialGradient(hubX, y0, 1, hubX, y0, radius);
        bloom.addColorStop(0, hub.core);
        bloom.addColorStop(0.24, hub.glow);
        bloom.addColorStop(0.58, palette.bloomOuter);
        bloom.addColorStop(1, 'rgba(0, 0, 0, 0)');
        ctx.fillStyle = bloom;
        ctx.beginPath();
        ctx.arc(hubX, y0, radius, 0, Math.PI * 2);
        ctx.fill();

        // Bright core pinpoint
        ctx.fillStyle = '#ffffff';
        ctx.beginPath();
        ctx.arc(hubX, y0, 3.0, 0, Math.PI * 2);
        ctx.fill();

        // Streaming binary badge text beside hub (desktop width)
        if (width >= 900) {
          ctx.font = '600 11px "JetBrains Mono", Menlo, monospace';
          ctx.fillStyle = palette.label;
          ctx.fillText(hub.prefix, Math.max(8, hubX - 66), y0 + 1);
        }
      });

      if (!prefersReducedMotion) {
        rafId = requestAnimationFrame(drawFrame);
      }
    };

    rafId = requestAnimationFrame(drawFrame);

    return () => {
      if (rafId) cancelAnimationFrame(rafId);
      if (ro) ro.disconnect();
    };
  }, [variant]);

  return (
    <canvas
      ref={canvasRef}
      aria-hidden="true"
      style={{
        display: 'block',
        width: '100%',
        height: '100%',
        pointerEvents: 'none',
        ...style,
      }}
    />
  );
}
