import React, { Suspense, useEffect, useState } from 'react';
import { BrowserRouter, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import ErrorBoundary from './components/ErrorBoundary';
import LandingPage from './components/LandingPage';
import FeaturesPage from './pages/FeaturesPage';
import NotFoundPage from './pages/NotFoundPage';
import { initApiConnection, isTauriDesktop } from './lib/api';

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

  useEffect(() => {
    if (!apiReady) {
      initApiConnection().finally(() => setApiReady(true));
    }
  }, [apiReady]);

  if (!apiReady) {
    return (
      <div style={{ minHeight: '100vh', background: '#000', color: '#86efac', display: 'flex', alignItems: 'center', justifyContent: 'center', fontFamily: 'sans-serif' }}>
        Starting local VeriPR sidecar…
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
            <button type="button" onClick={reset} style={{ padding: '8px 16px', background: '#2BDE5E', color: '#052e16', border: 'none', borderRadius: 6, fontWeight: 600 }}>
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
