import React, { useEffect, useState } from 'react';
import { apiFetch, isTauriDesktop, pickLocalRepoFolder } from '../lib/api';

interface DependencyCheckItem {
  id: string;
  name: string;
  ok: boolean;
  required: boolean;
  version: string;
  detail: string;
  fix_hint: string;
}

interface CloudBridgeStatus {
  paired?: boolean;
  connected?: boolean;
  cloud_url?: string;
  device_id?: string;
  last_error?: string;
}

interface DependenciesReport {
  setup_completed: boolean;
  provider_preset: string;
  model: string;
  base_url: string;
  allowed_repos: string[];
  secret_store_backend: string;
  configured_secrets: string[];
  dependencies: DependencyCheckItem[];
  cloud_bridge: CloudBridgeStatus;
}

interface PairingStartResult {
  pairing_id: string;
  pairing_code: string;
  device_name: string;
  platform: string;
  expires_at: string;
  qr_payload: Record<string, unknown>;
}

const PRESETS = [
  { id: 'gemini', label: 'Gemini (gemini-3.5-flash-lite)' },
  { id: 'openrouter', label: 'OpenRouter (nemotron free)' },
  { id: 'groq', label: 'Groq (llama-3.3-70b)' },
  { id: 'openai', label: 'OpenAI (gpt-4o-mini)' },
  { id: 'ollama', label: 'Ollama (local)' },
];

export default function SetupWizardModal({
  open,
  onClose,
  onSaved,
}: {
  open: boolean;
  onClose: () => void;
  onSaved?: () => void;
}) {
  const [tab, setTab] = useState<'local' | 'cloud'>('local');
  const [report, setReport] = useState<DependenciesReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState('');
  const [notice, setNotice] = useState('');

  // Setup fields
  const [preset, setPreset] = useState('gemini');
  const [model, setModel] = useState('');
  const [baseUrl, setBaseUrl] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [fiKey, setFiKey] = useState('');
  const [fiSecret, setFiSecret] = useState('');
  const [ghToken, setGhToken] = useState('');
  const [repoDraft, setRepoDraft] = useState('');
  const [allowedRepos, setAllowedRepos] = useState<string[]>([]);

  // Cloud pairing fields
  const [cloudUrl, setCloudUrl] = useState('');
  const [pairCode, setPairCode] = useState('');
  const [mobilePairName, setMobilePairName] = useState('My Android Phone');
  const [mobilePairPlatform, setMobilePairPlatform] = useState<'android' | 'ios' | 'windows'>('android');
  const [mobilePairResult, setMobilePairResult] = useState<PairingStartResult | null>(null);

  async function loadDeps() {
    setLoading(true);
    setErr('');
    try {
      const res = await apiFetch('/api/desktop/dependencies');
      const data = await res.json();
      if (!res.ok) throw new Error(data?.detail || `HTTP ${res.status}`);
      const rep = data as DependenciesReport;
      setReport(rep);
      setPreset(rep.provider_preset || 'gemini');
      setModel(rep.model || '');
      setBaseUrl(rep.base_url || '');
      setAllowedRepos(rep.allowed_repos || []);
      if (rep.cloud_bridge?.cloud_url) setCloudUrl(rep.cloud_bridge.cloud_url);
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed to detect dependencies');
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (open) {
      setErr('');
      setNotice('');
      loadDeps();
    }
  }, [open]);

  if (!open) return null;

  async function handleSaveSetup(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setErr('');
    setNotice('');
    try {
      const res = await apiFetch('/api/desktop/setup', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          provider_preset: preset,
          model,
          base_url: baseUrl,
          api_key: apiKey || null,
          fi_api_key: fiKey || null,
          fi_secret_key: fiSecret || null,
          github_token: ghToken || null,
          allowed_repos: allowedRepos,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data?.detail || `HTTP ${res.status}`);
      setReport(data as DependenciesReport);
      setApiKey('');
      setFiKey('');
      setFiSecret('');
      setGhToken('');
      setNotice(`Saved securely into ${data.secret_store_backend}.`);
      onSaved?.();
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed to save setup');
    } finally {
      setSaving(false);
    }
  }

  async function handleAddFolder() {
    const picked = await pickLocalRepoFolder();
    if (picked && !allowedRepos.includes(picked)) {
      setAllowedRepos((prev) => [...prev, picked]);
    }
  }

  async function handlePairDesktop(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    setErr('');
    setNotice('');
    try {
      const res = await apiFetch('/api/desktop/cloud/pair', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ cloud_url: cloudUrl.trim(), pairing_code: pairCode.trim().toUpperCase() }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data?.detail || `HTTP ${res.status}`);
      setPairCode('');
      setNotice('Desktop paired! Outbound WebSocket bridge started.');
      await loadDeps();
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Cloud pairing failed');
    } finally {
      setSaving(false);
    }
  }

  async function handleDisconnectCloud() {
    setSaving(true);
    setErr('');
    try {
      const res = await apiFetch('/api/desktop/cloud/disconnect', { method: 'POST' });
      const data = await res.json();
      if (!res.ok) throw new Error(data?.detail || `HTTP ${res.status}`);
      setNotice('Disconnected from cloud control plane.');
      await loadDeps();
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Disconnect failed');
    } finally {
      setSaving(false);
    }
  }

  async function handleGenerateMobilePairing() {
    setSaving(true);
    setErr('');
    setNotice('');
    try {
      const scopes =
        mobilePairPlatform === 'windows'
          ? ['devices:read', 'jobs:read', 'runs:read', 'worker:execute']
          : ['devices:read', 'jobs:read', 'jobs:create', 'runs:read', 'runs:decide', 'notifications:read'];
      const res = await apiFetch('/api/cloud/pairing/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          device_name: mobilePairName.trim() || 'Companion Device',
          platform: mobilePairPlatform,
          requested_scopes: scopes,
        }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data?.detail || `HTTP ${res.status}`);
      setMobilePairResult(data as PairingStartResult);
      setNotice('Single-use pairing code generated (expires in 10 min).');
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed to generate pairing code');
    } finally {
      setSaving(false);
    }
  }

  return (
    <div
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 300,
        background: 'rgba(0,0,0,0.78)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: 16,
      }}
      onClick={onClose}
    >
      <div
        style={{
          width: '100%',
          maxWidth: 760,
          maxHeight: '90vh',
          overflowY: 'auto',
          background: '#0b0f0d',
          border: '1px solid rgba(43,222,94,0.35)',
          borderRadius: 10,
          padding: 20,
          color: '#e5e7eb',
        }}
        onClick={(e) => e.stopPropagation()}
      >
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
          <div>
            <h2 style={{ margin: 0, fontSize: 18, color: '#fff' }}>Setup &amp; Device Pairing</h2>
            <p style={{ margin: '4px 0 0', fontSize: 12.5, color: '#9ca3af' }}>
              {isTauriDesktop()
                ? 'Windows Desktop Mode · Sidecar bound strictly to 127.0.0.1'
                : 'Local Studio · Secrets encrypted with DPAPI / Fernet'}
            </p>
          </div>
          <button type="button" className="ocr-btn" onClick={onClose}>
            Close
          </button>
        </div>

        <div style={{ display: 'flex', gap: 8, marginBottom: 14 }}>
          <button
            type="button"
            className={`ocr-btn ${tab === 'local' ? 'ocr-btn-primary' : ''}`}
            onClick={() => setTab('local')}
          >
            Dependencies &amp; Secrets
          </button>
          <button
            type="button"
            className={`ocr-btn ${tab === 'cloud' ? 'ocr-btn-primary' : ''}`}
            onClick={() => setTab('cloud')}
          >
            Cloud &amp; Mobile Pairing
          </button>
          <button type="button" className="ocr-btn" onClick={loadDeps} disabled={loading} style={{ marginLeft: 'auto' }}>
            {loading ? 'Checking…' : 'Re-check'}
          </button>
        </div>

        {err && (
          <div style={{ padding: '8px 12px', marginBottom: 12, borderRadius: 6, background: 'rgba(239,68,68,0.14)', border: '1px solid rgba(239,68,68,0.4)', color: '#fca5a5', fontSize: 12.5 }}>
            {err}
          </div>
        )}
        {notice && (
          <div style={{ padding: '8px 12px', marginBottom: 12, borderRadius: 6, background: 'rgba(43,222,94,0.12)', border: '1px solid rgba(43,222,94,0.4)', color: '#86efac', fontSize: 12.5 }}>
            {notice}
          </div>
        )}

        {tab === 'local' && (
          <>
            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 8, marginBottom: 16 }}>
              {(report?.dependencies || []).map((dep) => (
                <div
                  key={dep.id}
                  style={{
                    padding: 10,
                    borderRadius: 6,
                    border: `1px solid ${dep.ok ? 'rgba(43,222,94,0.3)' : dep.required ? 'rgba(239,68,68,0.4)' : 'rgba(245,158,11,0.35)'}`,
                    background: 'rgba(255,255,255,0.03)',
                  }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12.5, fontWeight: 600 }}>
                    <span>{dep.name}</span>
                    <span style={{ color: dep.ok ? '#4ade80' : dep.required ? '#f87171' : '#fbbf24' }}>
                      {dep.ok ? 'OK' : dep.required ? 'MISSING' : 'OPTIONAL'}
                    </span>
                  </div>
                  <div style={{ fontSize: 11.5, color: '#9ca3af', marginTop: 4 }}>{dep.detail}</div>
                  {dep.fix_hint && <div style={{ fontSize: 11, color: '#fbbf24', marginTop: 4 }}>{dep.fix_hint}</div>}
                </div>
              ))}
            </div>

            <form onSubmit={handleSaveSetup} style={{ display: 'grid', gap: 10 }}>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
                <label style={{ fontSize: 12 }}>
                  Provider Preset
                  <select className="ocr-input" value={preset} onChange={(e) => setPreset(e.target.value)} style={{ width: '100%', marginTop: 4 }}>
                    {PRESETS.map((p) => (
                      <option key={p.id} value={p.id}>{p.label}</option>
                    ))}
                  </select>
                </label>
                <label style={{ fontSize: 12 }}>
                  Model Override (optional)
                  <input className="ocr-input" value={model} onChange={(e) => setModel(e.target.value)} placeholder="gemini-3.5-flash-lite" style={{ width: '100%', marginTop: 4 }} />
                </label>
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
                <label style={{ fontSize: 12 }}>
                  LLM API Key {report?.configured_secrets?.includes('VERIPR_API_KEY') ? '(stored encrypted)' : ''}
                  <input className="ocr-input" type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} placeholder="Leave blank to keep existing" style={{ width: '100%', marginTop: 4 }} />
                </label>
                <label style={{ fontSize: 12 }}>
                  GitHub Token (optional)
                  <input className="ocr-input" type="password" value={ghToken} onChange={(e) => setGhToken(e.target.value)} placeholder="ghp_..." style={{ width: '100%', marginTop: 4 }} />
                </label>
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 10 }}>
                <label style={{ fontSize: 12 }}>
                  Future AGI FI_API_KEY (optional)
                  <input className="ocr-input" type="password" value={fiKey} onChange={(e) => setFiKey(e.target.value)} placeholder="Leave blank to keep existing" style={{ width: '100%', marginTop: 4 }} />
                </label>
                <label style={{ fontSize: 12 }}>
                  Future AGI FI_SECRET_KEY (optional)
                  <input className="ocr-input" type="password" value={fiSecret} onChange={(e) => setFiSecret(e.target.value)} placeholder="Leave blank to keep existing" style={{ width: '100%', marginTop: 4 }} />
                </label>
              </div>

              <div style={{ border: '1px solid rgba(255,255,255,0.12)', borderRadius: 6, padding: 10 }}>
                <div style={{ fontSize: 12, fontWeight: 600, marginBottom: 6 }}>
                  Allowed Local Repositories (required for remote mobile/cloud jobs)
                </div>
                <div style={{ display: 'flex', gap: 8, marginBottom: 8 }}>
                  <input
                    className="ocr-input"
                    value={repoDraft}
                    onChange={(e) => setRepoDraft(e.target.value)}
                    placeholder="C:\Users\you\Development\my-repo"
                    style={{ flex: 1 }}
                  />
                  <button
                    type="button"
                    className="ocr-btn"
                    onClick={() => {
                      const v = repoDraft.trim();
                      if (v && !allowedRepos.includes(v)) setAllowedRepos((prev) => [...prev, v]);
                      setRepoDraft('');
                    }}
                  >
                    Add
                  </button>
                  {isTauriDesktop() && (
                    <button type="button" className="ocr-btn" onClick={handleAddFolder}>
                      Browse…
                    </button>
                  )}
                </div>
                {allowedRepos.length === 0 ? (
                  <div style={{ fontSize: 11.5, color: '#9ca3af' }}>No repositories allowlisted — remote local-repo reviews will be refused.</div>
                ) : (
                  allowedRepos.map((rp) => (
                    <div key={rp} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 12, padding: '3px 0' }}>
                      <code>{rp}</code>
                      <button type="button" className="ocr-btn" onClick={() => setAllowedRepos((prev) => prev.filter((x) => x !== rp))}>
                        Remove
                      </button>
                    </div>
                  ))
                )}
              </div>

              <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8 }}>
                <button type="submit" className="ocr-btn ocr-btn-primary" disabled={saving}>
                  {saving ? 'Saving…' : 'Save Encrypted Configuration'}
                </button>
              </div>
            </form>
          </>
        )}

        {tab === 'cloud' && (
          <div style={{ display: 'grid', gap: 16 }}>
            <div style={{ border: '1px solid rgba(255,255,255,0.12)', borderRadius: 6, padding: 12 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                <strong style={{ fontSize: 13 }}>Desktop → Cloud Outbound WebSocket Bridge</strong>
                <span style={{ fontSize: 12, color: report?.cloud_bridge?.connected ? '#4ade80' : '#9ca3af' }}>
                  {report?.cloud_bridge?.connected ? 'Connected (WSS)' : report?.cloud_bridge?.paired ? 'Paired (Offline)' : 'Not Paired'}
                </span>
              </div>
              <form onSubmit={handlePairDesktop} style={{ display: 'grid', gap: 8 }}>
                <input
                  className="ocr-input"
                  value={cloudUrl}
                  onChange={(e) => setCloudUrl(e.target.value)}
                  placeholder="https://your-veripr-cloud.onrender.com"
                />
                <div style={{ display: 'flex', gap: 8 }}>
                  <input
                    className="ocr-input"
                    value={pairCode}
                    onChange={(e) => setPairCode(e.target.value.toUpperCase())}
                    placeholder="6-char pairing code"
                    style={{ flex: 1 }}
                  />
                  <button type="submit" className="ocr-btn ocr-btn-primary" disabled={saving || !cloudUrl || !pairCode}>
                    Pair Desktop
                  </button>
                  {report?.cloud_bridge?.paired && (
                    <button type="button" className="ocr-btn" onClick={handleDisconnectCloud} disabled={saving}>
                      Disconnect
                    </button>
                  )}
                </div>
              </form>
            </div>

            <div style={{ border: '1px solid rgba(255,255,255,0.12)', borderRadius: 6, padding: 12 }}>
              <strong style={{ fontSize: 13 }}>Pair Android / iOS Companion (or Secondary Desktop)</strong>
              <p style={{ margin: '4px 0 8px', fontSize: 12, color: '#9ca3af' }}>
                Generates a single-use pairing code and QR payload backed by SHA-256 hashed device tokens.
              </p>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                <input
                  className="ocr-input"
                  value={mobilePairName}
                  onChange={(e) => setMobilePairName(e.target.value)}
                  placeholder="Device name"
                  style={{ flex: 1, minWidth: 160 }}
                />
                <select
                  className="ocr-input"
                  value={mobilePairPlatform}
                  onChange={(e) => setMobilePairPlatform(e.target.value as 'android' | 'ios' | 'windows')}
                >
                  <option value="android">Android</option>
                  <option value="ios">iOS</option>
                  <option value="windows">Windows Desktop</option>
                </select>
                <button type="button" className="ocr-btn ocr-btn-primary" onClick={handleGenerateMobilePairing} disabled={saving}>
                  Generate Code
                </button>
              </div>
              {mobilePairResult && (
                <div style={{ marginTop: 10, padding: 10, borderRadius: 6, background: 'rgba(43,222,94,0.08)', border: '1px solid rgba(43,222,94,0.3)' }}>
                  <div style={{ fontSize: 12, color: '#86efac' }}>
                    Pairing Code: <strong style={{ fontSize: 18, letterSpacing: 3 }}>{mobilePairResult.pairing_code}</strong>
                  </div>
                  <pre style={{ marginTop: 8, fontSize: 11, whiteSpace: 'pre-wrap', wordBreak: 'break-all', color: '#d1d5db' }}>
                    {JSON.stringify(mobilePairResult.qr_payload, null, 2)}
                  </pre>
                </div>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
