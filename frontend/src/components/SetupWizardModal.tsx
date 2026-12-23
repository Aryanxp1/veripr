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
  { id: 'gemini', title: 'Gemini', desc: 'gemini-3.5-flash-lite (recommended)' },
  { id: 'openrouter', title: 'OpenRouter', desc: 'Free & multi-model routing' },
  { id: 'groq', title: 'Groq', desc: 'llama-3.3-70b fast inference' },
  { id: 'openai', title: 'OpenAI', desc: 'gpt-4o-mini' },
  { id: 'ollama', title: 'Ollama', desc: 'Local offline model' },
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
  const [tab, setTab] = useState<'keys' | 'env' | 'devices'>('keys');
  const [report, setReport] = useState<DependenciesReport | null>(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState('');
  const [notice, setNotice] = useState('');

  const [preset, setPreset] = useState('gemini');
  const [model, setModel] = useState('');
  const [baseUrl, setBaseUrl] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [fiKey, setFiKey] = useState('');
  const [fiSecret, setFiSecret] = useState('');
  const [ghToken, setGhToken] = useState('');
  const [repoDraft, setRepoDraft] = useState('');
  const [allowedRepos, setAllowedRepos] = useState<string[]>([]);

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
      setErr(e instanceof Error ? e.message : 'Failed to inspect local environment');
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

  async function copyText(text: string, label: string) {
    try {
      await navigator.clipboard.writeText(text);
      setNotice(`${label} copied to clipboard.`);
    } catch {
      setErr(`Could not copy ${label}. Select and copy manually.`);
    }
  }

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
      setErr(e instanceof Error ? e.message : 'Failed to save configuration');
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

  async function handleSaveReposOnly() {
    setSaving(true);
    setErr('');
    setNotice('');
    try {
      const res = await apiFetch('/api/desktop/allowed-repos', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ allowed_repos: allowedRepos }),
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data?.detail || `HTTP ${res.status}`);
      setAllowedRepos(data.allowed_repos || []);
      setNotice('Allowed repositories saved.');
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed to update allowed repositories');
    } finally {
      setSaving(false);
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
      setNotice('Desktop paired. Outbound WebSocket bridge is starting.');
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
      setNotice('Single-use pairing code ready (expires in 10 min).');
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Failed to generate pairing code');
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="vp-modal-backdrop" onClick={onClose}>
      <div className="vp-modal" onClick={(e) => e.stopPropagation()} role="dialog" aria-label="Settings and Device Pairing">
        <div className="vp-modal-head">
          <div>
            <h2>Settings &amp; Device Pairing</h2>
            <p>
              {isTauriDesktop()
                ? 'Windows Desktop · Sidecar locked to 127.0.0.1 with ephemeral token'
                : `Local Studio · Secrets encrypted with ${report?.secret_store_backend || 'DPAPI / Fernet'}`}
            </p>
          </div>
          <button type="button" className="ocr-btn" onClick={onClose}>Close</button>
        </div>

        <div className="vp-composer-top" style={{ marginBottom: 16 }}>
          <div className="vp-seg-tabs">
            <button type="button" className={`vp-seg-tab ${tab === 'keys' ? 'is-active' : ''}`} onClick={() => setTab('keys')}>
              AI &amp; Keys
            </button>
            <button type="button" className={`vp-seg-tab ${tab === 'env' ? 'is-active' : ''}`} onClick={() => setTab('env')}>
              Environment
            </button>
            <button type="button" className={`vp-seg-tab ${tab === 'devices' ? 'is-active' : ''}`} onClick={() => setTab('devices')}>
              Devices &amp; Mobile
            </button>
          </div>
          <button type="button" className="ocr-btn" onClick={loadDeps} disabled={loading}>
            {loading ? 'Checking…' : 'Refresh status'}
          </button>
        </div>

        {err && <div className="vp-alert err">{err}</div>}
        {notice && <div className="vp-alert ok">{notice}</div>}

        {tab === 'keys' && (
          <form onSubmit={handleSaveSetup} style={{ display: 'flex', flexDirection: 'column', gap: 14 }}>
            <div>
              <span className="vp-field-label">Choose your AI provider</span>
              <div className="vp-scope-grid" style={{ marginTop: 0 }}>
                {PRESETS.map((p) => (
                  <button
                    key={p.id}
                    type="button"
                    className={`vp-scope-card ${preset === p.id ? 'is-active' : ''}`}
                    onClick={() => setPreset(p.id)}
                  >
                    <span className="vp-scope-title">{p.title}</span>
                    <span className="vp-scope-desc">{p.desc}</span>
                  </button>
                ))}
              </div>
            </div>

            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 12 }}>
              <div>
                <label className="vp-field-label">
                  LLM API Key {report?.configured_secrets?.includes('VERIPR_API_KEY') ? <span className="ocr-badge verified">Saved</span> : null}
                </label>
                <input className="vp-input" type="password" value={apiKey} onChange={(e) => setApiKey(e.target.value)} placeholder="Leave blank to keep saved key" />
              </div>
              <div>
                <label className="vp-field-label">Model override (optional)</label>
                <input className="vp-input" value={model} onChange={(e) => setModel(e.target.value)} placeholder="gemini-3.5-flash-lite" />
              </div>
            </div>

            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: 12 }}>
              <div>
                <label className="vp-field-label">
                  Future AGI Key (optional) {report?.configured_secrets?.includes('FI_API_KEY') ? <span className="ocr-badge verified">Saved</span> : null}
                </label>
                <input className="vp-input" type="password" value={fiKey} onChange={(e) => setFiKey(e.target.value)} placeholder="Enables live Turing evals" />
              </div>
              <div>
                <label className="vp-field-label">
                  Future AGI Secret (optional) {report?.configured_secrets?.includes('FI_SECRET_KEY') ? <span className="ocr-badge verified">Saved</span> : null}
                </label>
                <input className="vp-input" type="password" value={fiSecret} onChange={(e) => setFiSecret(e.target.value)} placeholder="Paired with FI_API_KEY" />
              </div>
            </div>

            <div>
              <label className="vp-field-label">
                GitHub Token (optional) {report?.configured_secrets?.includes('GITHUB_TOKEN') ? <span className="ocr-badge verified">Saved</span> : null}
              </label>
              <input className="vp-input" type="password" value={ghToken} onChange={(e) => setGhToken(e.target.value)} placeholder="Needed only for private PRs or posting review comments" />
            </div>

            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10, paddingTop: 8, borderTop: '1px solid #21262d' }}>
              <span className="vp-field-hint" style={{ margin: 0 }}>
                Keys are never returned to the UI and are encrypted via <code>{report?.secret_store_backend || 'windows_dpapi'}</code>.
              </span>
              <button type="submit" className="vp-btn-emerald" disabled={saving}>
                {saving ? 'Saving…' : 'Save Configuration'}
              </button>
            </div>
          </form>
        )}

        {tab === 'env' && (
          <div className="vp-dep-list">
            {(report?.dependencies || []).map((dep) => (
              <div key={dep.id} className="vp-dep-row">
                <div style={{ minWidth: 0 }}>
                  <div style={{ fontSize: 13.5, fontWeight: 600, color: '#f0f6fc' }}>
                    {dep.name}{' '}
                    {dep.version ? <span className="ocr-mono" style={{ marginLeft: 6 }}>{dep.version}</span> : null}
                  </div>
                  <div style={{ fontSize: 12.5, color: '#9da7b3', marginTop: 3 }}>{dep.detail}</div>
                  {!dep.ok && dep.fix_hint ? (
                    <div style={{ fontSize: 12, color: '#fcd34d', marginTop: 4 }}>{dep.fix_hint}</div>
                  ) : null}
                </div>
                <span className={`ocr-badge ${dep.ok ? 'verified' : dep.required ? 'quarantined' : 'warn'}`}>
                  {dep.ok ? 'Ready' : dep.required ? 'Missing' : 'Optional'}
                </span>
              </div>
            ))}
          </div>
        )}

        {tab === 'devices' && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
            <div className="vp-card" style={{ marginBottom: 0 }}>
              <div className="vp-field-label">1. Allowed local repositories</div>
              <p className="vp-field-hint" style={{ marginTop: 0, marginBottom: 10 }}>
                Your mobile app can only request local reviews inside folders you explicitly allow here.
              </p>
              <div className="vp-input-row" style={{ marginBottom: 10 }}>
                <input
                  className="vp-input"
                  style={{ flex: 1, minWidth: 200 }}
                  value={repoDraft}
                  onChange={(e) => setRepoDraft(e.target.value)}
                  placeholder="C:\Users\you\Development\my-repo"
                />
                <button
                  type="button"
                  className="ocr-btn"
                  style={{ height: 38 }}
                  onClick={() => {
                    const v = repoDraft.trim();
                    if (v && !allowedRepos.includes(v)) setAllowedRepos((prev) => [...prev, v]);
                    setRepoDraft('');
                  }}
                >
                  Add
                </button>
                {isTauriDesktop() && (
                  <button type="button" className="ocr-btn" style={{ height: 38 }} onClick={handleAddFolder}>
                    Browse…
                  </button>
                )}
                <button type="button" className="vp-btn-emerald" style={{ height: 38 }} onClick={handleSaveReposOnly} disabled={saving}>
                  Save list
                </button>
              </div>
              {allowedRepos.length === 0 ? (
                <div className="vp-field-hint">No folders allowlisted yet. Remote requests for local repos are blocked by default.</div>
              ) : (
                allowedRepos.map((rp) => (
                  <div key={rp} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, padding: '6px 0', borderTop: '1px solid #21262d' }}>
                    <code style={{ fontSize: 12, color: '#c9d1d9', wordBreak: 'break-all' }}>{rp}</code>
                    <button type="button" className="ocr-btn" onClick={() => setAllowedRepos((prev) => prev.filter((x) => x !== rp))}>
                      Remove
                    </button>
                  </div>
                ))
              )}
            </div>

            <div className="vp-card" style={{ marginBottom: 0 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                <span className="vp-field-label" style={{ margin: 0 }}>2. Connect this desktop to Cloud Control Plane</span>
                <span className={`ocr-badge ${report?.cloud_bridge?.connected ? 'verified' : report?.cloud_bridge?.paired ? 'warn' : ''}`}>
                  {report?.cloud_bridge?.connected ? 'Connected (WSS)' : report?.cloud_bridge?.paired ? 'Paired (Offline)' : 'Not paired'}
                </span>
              </div>
              <form onSubmit={handlePairDesktop} style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                <input
                  className="vp-input"
                  value={cloudUrl}
                  onChange={(e) => setCloudUrl(e.target.value)}
                  placeholder="https://your-veripr-cloud.onrender.com"
                />
                <div className="vp-input-row">
                  <input
                    className="vp-input"
                    style={{ flex: 1, minWidth: 160 }}
                    value={pairCode}
                    onChange={(e) => setPairCode(e.target.value.toUpperCase())}
                    placeholder="Enter 6-character pairing code"
                  />
                  <button type="submit" className="vp-btn-emerald" style={{ height: 38 }} disabled={saving || !cloudUrl || !pairCode}>
                    Pair Desktop
                  </button>
                  {report?.cloud_bridge?.paired && (
                    <button type="button" className="ocr-btn" style={{ height: 38 }} onClick={handleDisconnectCloud} disabled={saving}>
                      Disconnect
                    </button>
                  )}
                </div>
              </form>
            </div>

            <div className="vp-card" style={{ marginBottom: 0 }}>
              <div className="vp-field-label">3. Generate pairing code for Mobile (Android / iOS)</div>
              <p className="vp-field-hint" style={{ marginTop: 0, marginBottom: 10 }}>
                Creates a single-use code (valid 10 min). Tokens are stored strictly as SHA-256 hashes.
              </p>
              <div className="vp-input-row">
                <input
                  className="vp-input"
                  style={{ flex: 1, minWidth: 160 }}
                  value={mobilePairName}
                  onChange={(e) => setMobilePairName(e.target.value)}
                  placeholder="Device name"
                />
                <select
                  className="vp-filter-select"
                  style={{ height: 38 }}
                  value={mobilePairPlatform}
                  onChange={(e) => setMobilePairPlatform(e.target.value as 'android' | 'ios' | 'windows')}
                >
                  <option value="android">Android</option>
                  <option value="ios">iOS</option>
                  <option value="windows">Windows Desktop</option>
                </select>
                <button type="button" className="vp-btn-emerald" style={{ height: 38 }} onClick={handleGenerateMobilePairing} disabled={saving}>
                  Generate Code
                </button>
              </div>
              {mobilePairResult && (
                <div className="vp-pair-code-box">
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 10 }}>
                    <div>
                      <div style={{ fontSize: 11.5, color: '#86efac', textTransform: 'uppercase', letterSpacing: '0.06em' }}>Single-use code</div>
                      <div className="vp-pair-code">{mobilePairResult.pairing_code}</div>
                    </div>
                    <div style={{ display: 'flex', gap: 8 }}>
                      <button type="button" className="ocr-btn" onClick={() => copyText(mobilePairResult.pairing_code, 'Pairing code')}>
                        Copy code
                      </button>
                      <button type="button" className="ocr-btn" onClick={() => copyText(JSON.stringify(mobilePairResult.qr_payload), 'QR JSON')}>
                        Copy QR JSON
                      </button>
                    </div>
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
