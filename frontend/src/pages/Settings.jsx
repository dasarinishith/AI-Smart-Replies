import React, { useState, useEffect } from 'react';
import { Settings as SettingsIcon, Key, CheckCircle, AlertCircle, Save, Sparkles } from 'lucide-react';
import { parseJsonSafe } from '../utils/api';

export default function Settings({ onSettingsSaved }) {
  const [model, setModel] = useState('gemini-3.5-flash-lite');
  const [autoCorrect, setAutoCorrect] = useState(true);
  const [apiKeyInput, setApiKeyInput] = useState('');
  const [maskedKey, setMaskedKey] = useState('');
  const [statusMessage, setStatusMessage] = useState(null);
  const [statusError, setStatusError] = useState(false);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    fetchSettings();
  }, []);

  const fetchSettings = async () => {
    try {
      const res = await fetch('/api/settings');
      const data = await parseJsonSafe(res);
      setModel(data.gemini_model || 'gemini-3.5-flash-lite');
      setAutoCorrect(data.auto_correction_enabled);
      setMaskedKey(data.masked_api_key || '');
    } catch (err) {
      console.error('Error loading settings:', err);
    }
  };

  const handleSave = async (e) => {
    e.preventDefault();
    setLoading(true);
    setStatusMessage(null);
    setStatusError(false);
    try {
      const payload = {
        model_name: model,
        auto_correction_enabled: autoCorrect,
        gemini_api_key: apiKeyInput ? apiKeyInput.trim() : undefined
      };

      const res = await fetch('/api/settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const data = await parseJsonSafe(res);
      if (!res.ok) throw new Error(data.detail || 'Failed to update settings');

      setStatusError(false);
      setStatusMessage('Settings updated successfully.');
      setApiKeyInput('');
      fetchSettings();
      if (onSettingsSaved) onSettingsSaved();
    } catch (err) {
      setStatusError(true);
      setStatusMessage(`Error: ${err.message}`);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="page-container" style={{ maxWidth: '800px' }}>
      <div className="page-header">
        <div>
          <h1 className="page-title">Platform Settings</h1>
          <p className="page-description">Configure Gemini AI integration, model parameters, and platform preferences.</p>
        </div>
      </div>

      {statusMessage && (
        <div
          className="card"
          style={{
            marginBottom: '20px',
            padding: '12px 16px',
            background: statusError ? 'var(--error-bg)' : 'var(--success-bg)',
            borderColor: statusError ? 'var(--error-border)' : 'var(--success-border)',
            color: statusError ? 'var(--error-text)' : 'var(--success-text)'
          }}
        >
          {statusMessage}
        </div>
      )}

      <form onSubmit={handleSave} className="card" style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
        <div className="card-header">
          <div className="card-title">
            <Sparkles size={18} color="var(--primary)" /> Gemini AI Configuration
          </div>
        </div>

        <div className="form-group">
          <label className="form-label">Active Gemini Model:</label>
          <select 
            className="form-select" 
            value={model} 
            onChange={(e) => setModel(e.target.value)}
          >
            <option value="gemini-3.5-flash-lite">gemini-3.5-flash-lite (Recommended Fast & High Quota)</option>
            <option value="gemini-3.5-flash">gemini-3.5-flash (High Accuracy)</option>
            <option value="gemini-3.1-flash-lite">gemini-3.1-flash-lite (Ultra-Fast Batch Mode)</option>
            <option value="gemini-3.8-flash">gemini-3.8-flash</option>
          </select>
          <span style={{ fontSize: '12px', color: 'var(--text-muted)' }}>
            Selected model executes contextual evaluation and generates alternatives adhering to the 3-4 word rule.
          </span>
        </div>

        <div className="form-group">
          <label className="form-label">Gemini API Key (Masked in Backend):</label>
          <input 
            type="password"
            className="form-input"
            placeholder={`Current: ${maskedKey}`}
            value={apiKeyInput}
            onChange={(e) => setApiKeyInput(e.target.value)}
          />
          <span style={{ fontSize: '12px', color: 'var(--text-muted)' }}>
            Leave blank to keep existing key. Securely loaded via <code>backend/.env</code> and never exposed in logs or frontend.
          </span>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
          <input 
            type="checkbox" 
            id="auto_corr" 
            checked={autoCorrect} 
            onChange={(e) => setAutoCorrect(e.target.checked)}
            style={{ width: '16px', height: '16px', accentColor: 'var(--primary)' }}
          />
          <label htmlFor="auto_corr" style={{ fontSize: '14px', fontWeight: 500, cursor: 'pointer' }}>
            Enable AI automated suggestions for invalid smart replies
          </label>
        </div>

        <div>
          <button type="submit" className="btn btn-primary" disabled={loading}>
            <Save size={16} /> {loading ? 'Saving...' : 'Save Settings'}
          </button>
        </div>
      </form>
    </div>
  );
}
