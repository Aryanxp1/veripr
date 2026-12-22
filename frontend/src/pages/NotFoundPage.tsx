import React from 'react';
import { Link } from 'react-router-dom';
import Navbar from '../components/Navbar';
import Footer from '../components/Footer';

export default function NotFoundPage() {
  return (
    <div style={{ minHeight: '100vh', background: '#000', display: 'flex', flexDirection: 'column', paddingTop: 72 }}>
      <Navbar />
      <main style={{ flex: 1, display: 'flex', flexDirection: 'column', alignItems: 'center', justifyContent: 'center', textAlign: 'center', padding: '48px 20px' }}>
        <span style={{ fontSize: 48, fontWeight: 700, color: '#2BDE5E', marginBottom: 12 }}>404</span>
        <h1 style={{ fontSize: 28, fontWeight: 600, color: '#fff', marginBottom: 10 }}>Page not found</h1>
        <p style={{ color: 'rgba(255,255,255,0.55)', maxWidth: 420, marginBottom: 24 }}>
          The page you are looking for does not exist or has moved.
        </p>
        <Link
          to="/"
          style={{ padding: '10px 18px', borderRadius: 8, background: '#fff', color: '#000', fontWeight: 600, fontSize: 14 }}
        >
          Back to Home
        </Link>
      </main>
      <Footer />
    </div>
  );
}
