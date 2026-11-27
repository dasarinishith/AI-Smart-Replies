import React from 'react';
import { Database, AlertTriangle, ShieldCheck, Layers } from 'lucide-react';

export default function Navbar({ health, stats, datasetsInfo, onSwitchDataset }) {
  const activeDs = datasetsInfo?.datasets?.find(d => d.is_active) || datasetsInfo?.datasets?.[0];
  const datasets = datasetsInfo?.datasets || [];

  return (
    <header className="top-navbar">
      <div style={{ display: 'flex', alignItems: 'center', gap: '12px', flexWrap: 'wrap' }}>
        {datasets.length > 1 ? (
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Database size={15} color="var(--primary)" />
            <select
              className="form-select"
              value={activeDs?.id || ''}
              onChange={(e) => onSwitchDataset(Number(e.target.value))}
              style={{ padding: '5px 10px', fontSize: '12px', fontWeight: 600, maxWidth: '340px' }}
            >
              {datasets.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.filename} — [{d.sheet_name}] ({d.total_conversations} rows)
                </option>
              ))}
            </select>
          </div>
        ) : (
          <span className="badge badge-purple" style={{ fontSize: '12px', padding: '6px 12px' }}>
            <Database size={14} /> {activeDs ? activeDs.filename : 'Learning_to_Swim10.xlsx'}
          </span>
        )}

        <span style={{ fontSize: '13px', color: 'var(--text-muted)', display: 'flex', alignItems: 'center', gap: '6px' }}>
          <Layers size={14} />
          Active Sheet: <strong style={{ color: '#1e1b4b' }}>{activeDs ? activeDs.sheet_name : 'Smart Replies'}</strong>
          {activeDs?.sheet_name?.trim().toLowerCase() === 'smart replies' && (
            <span style={{ opacity: 0.65 }}>(Sheet1 Ignored)</span>
          )}
        </span>
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: '14px' }}>
        {health?.gemini_api_configured ? (
          <span className="badge badge-success">
            <ShieldCheck size={14} /> Gemini Connected
          </span>
        ) : (
          <span className="badge badge-warning">
            <AlertTriangle size={14} /> API Key Notice
          </span>
        )}

        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', fontSize: '13px' }}>
          <span style={{ color: 'var(--text-muted)' }}>Valid/Approved:</span>
          <strong style={{ color: 'var(--success-text)' }}>
            {stats ? (stats.total_conversations - stats.pending_reviews - Math.ceil(stats.invalid_replies / 3)) : 0}
          </strong>
          <span style={{ color: 'var(--text-muted)' }}>/ {stats?.total_conversations || 0}</span>
        </div>
      </div>
    </header>
  );
}
