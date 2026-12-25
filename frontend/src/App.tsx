import React, { Suspense, useEffect, useState } from 'react';
import { BrowserRouter, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import ErrorBoundary from './components/ErrorBoundary';
import LandingPage from './components/LandingPage';
import FeaturesPage from './pages/FeaturesPage';
import NotFoundPage from './pages/NotFoundPage';
import { apiConnectionError, initApiConnection, isTauriDesktop } from './lib/api';

const BenchmarkPage = React.lazy(() => import('./pages/BenchmarkPage'));
const DocsPage = React.lazy(() => import('./pages/DocsPage'));
const BlogPage = React.lazy(() => import('./pages/BlogPage'));
const StudioPage = React.lazy(() => import('./pages/StudioPage'));
const ObservatoryPage = React.lazy(() => import('./pages/ObservatoryPage'));

function ScrollToTop() {
  const { pathname } = useLocation();
  useEffect(() => {
    window.scrollTo(0, 0);
  }, [pathname]);
  return null;
}

export default function App() {
  const isStandaloneObservatory = typeof window !== 'undefined' && window.location.port === '4318';
  const [apiReady, setApiReady] = useState(() => !isTauriDesktop());
  const [apiError, setApiError] = useState('');
  const [apiAttempt, setApiAttempt] = useState(0);

  useEffect(() => {
    if (apiReady) return;
    let cancelled = false;
    setApiError('');
    initApiConnection()
      .then(() => {
        if (!cancelled) setApiReady(true);
      })
      .catch(() => {
        if (!cancelled) setApiError(apiConnectionError() || 'Local VeriPR sidecar failed to start.');
      });
    return () => {
      cancelled = true;
    };
  }, [apiReady, apiAttempt]);

  if (!apiReady) {
    return (
      <div style={{ minHeight: '100vh', background: '#000', color: '#86efac', display: 'flex', alignItems: 'center', justifyContent: 'center', flexDirection: 'column', gap: 12, fontFamily: 'sans-serif', padding: 24, textAlign: 'center' }}>
        {apiError ? (
          <>
            <p style={{ color: '#fca5a5', margin: 0 }}>{apiError}</p>
            <button type="button" onClick={() => setApiAttempt((n) => n + 1)} style={{ padding: '8px 16px', background: '#2BDE5E', color: '#052e16', border: 'none', borderRadius: 6, fontWeight: 600 }}>
              Retry
            </button>
          </>
        ) : (
          <span>Starting local VeriPR sidecar…</span>
        )}
      </div>
    );
  }

  return (
    <BrowserRouter>
      <ScrollToTop />
      <ErrorBoundary
        fallback={(_err, reset) => (
          <div style={{ minHeight: '100vh', background: '#000', color: '#fff', display: 'flex', alignItems: 'center', justifyContent: 'center', flexDirection: 'column', gap: 12 }}>
            <p>Something went wrong rendering this view.</p>
            <button type="button" onClick={() => window.location.reload()} style={{ padding: '8px 16px', background: '#2BDE5E', color: '#052e16', border: 'none', borderRadius: 6, fontWeight: 600 }}>
              Reload
            </button>
          </div>
        )}
      >
        <Suspense fallback={<div style={{ minHeight: '100vh', background: '#000000' }} />}>
          <Routes>
            <Route path="/" element={isStandaloneObservatory ? <ObservatoryPage standalonePort4318 /> : <LandingPage><FeaturesPage /></LandingPage>} />
            <Route path="/ui" element={<ObservatoryPage standalonePort4318={isStandaloneObservatory} />} />
            <Route path="/observatory" element={<ObservatoryPage standalonePort4318={isStandaloneObservatory} />} />
            <Route path="/features" element={<LandingPage><FeaturesPage /></LandingPage>} />
            <Route path="/benchmark/:editionId?" element={<LandingPage><BenchmarkPage /></LandingPage>} />
            <Route path="/quickstart" element={<Navigate to="/docs/quickstart" replace />} />
            <Route path="/docs" element={<DocsPage />} />
            <Route path="/docs/:slug" element={<DocsPage />} />
            <Route path="/blog" element={<BlogPage />} />
            <Route path="/blog/:slug" element={<BlogPage />} />
            <Route path="/studio" element={<StudioPage />} />
            <Route path="/studio/r/:repoId" element={<StudioPage />} />
            <Route path="/studio/r/:repoId/compare" element={<StudioPage />} />
            <Route path="/studio/r/:repoId/:runId" element={<StudioPage />} />
            <Route path="*" element={isStandaloneObservatory ? <ObservatoryPage standalonePort4318 /> : <LandingPage><NotFoundPage /></LandingPage>} />
          </Routes>
        </Suspense>
      </ErrorBoundary>
    </BrowserRouter>
  );
}
