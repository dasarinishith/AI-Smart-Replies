import React, { useState } from 'react';
import { Play, CheckCircle2, AlertTriangle, Shield, Check, ListChecks } from 'lucide-react';

export default function ReplyValidation({ onRefreshStats, setCurrentPage }) {
  const [running, setRunning] = useState(false);
  const [log, setLog] = useState([]);
  const [batchCount, setBatchCount] = useState(10);

  const runValidation = async (count) => {
    setRunning(true);
    setLog((prev) => [`[${new Date().toLocaleTimeString()}] Initiating batch validation for ${count} conversations...`, ...prev]);

    try {
      const res = await fetch(`/api/conversations/batch-validate?limit=${count}`, {
        method: 'POST',
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'Validation failed');

      setLog((prev) => [
        `[${new Date().toLocaleTimeString()}] ✅ Successfully validated ${data.validated_count} conversations against all 15 rules (Deterministic Python + Gemini AI).`,
        ...prev
      ]);
      onRefreshStats();
    } catch (err) {
      setLog((prev) => [`[${new Date().toLocaleTimeString()}] ❌ Error: ${err.message}`, ...prev]);
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="page-container">
      <div className="page-header">
        <div>
          <h1 className="page-title">Reply Validation Engine</h1>
          <p className="page-description">
            Run automated validation across the 15 strict criteria combining Python deterministic logic and Gemini AI conversational intelligence.
          </p>
        </div>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '24px', marginBottom: '24px' }}>
        {/* Validation Control Card */}
        <div className="card">
          <div className="card-header">
            <div className="card-title">
              <Play size={18} color="var(--primary)" /> Run Validation
            </div>
          </div>
          <p style={{ fontSize: '13px', color: 'var(--text-muted)', marginBottom: '16px' }}>
            Python executes deterministic checks (3-4 words, terminal punctuation, unique intents, repetition). Gemini AI evaluates contextual relevance, speaker perspective, tone, naturalness, and assumptions.
          </p>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '14px' }}>
            <div style={{ display: 'flex', gap: '10px' }}>
              <button 
                className="btn btn-primary" 
                onClick={() => runValidation(10)} 
                disabled={running}
                style={{ flex: 1 }}
              >
                {running ? 'Validating...' : 'Validate Next 10 Samples'}
              </button>
              <button 
                className="btn btn-secondary" 
                onClick={() => runValidation(120)} 
                disabled={running}
                style={{ flex: 1 }}
              >
                {running ? 'Validating...' : 'Validate All 120 Samples'}
              </button>
            </div>

            <div style={{ marginTop: '12px', background: '#f8fafc', padding: '14px', borderRadius: '8px', fontSize: '13px' }}>
              <strong>Execution Pipeline:</strong>
              <ol style={{ paddingLeft: '18px', marginTop: '6px', lineHeight: 1.6, color: 'var(--text-muted)' }}>
                <li>Step 1: Check Rule 6 (3 unique intents) & Rule 7 (word count 3-4).</li>
                <li>Step 2: Check Rule 14 (punctuation: '?' for question, '.' for non-question).</li>
                <li>Step 3: Check Rule 15 (avoid repetition across consecutive samples).</li>
                <li>Step 4: Gemini AI contextual relevance, perspective & naturalness.</li>
                <li>Step 5: Identify invalid replies for alternative generation.</li>
              </ol>
            </div>
          </div>
        </div>

        {/* Live Execution Logs */}
        <div className="card">
          <div className="card-header">
            <div className="card-title">
              <ListChecks size={18} color="var(--primary)" /> Validation Activity Log
            </div>
            {running && <span className="badge badge-warning">Processing</span>}
          </div>

          <div style={{ 
            height: '240px', 
            background: '#0f172a', 
            color: '#38bdf8', 
            borderRadius: '8px', 
            padding: '14px', 
            fontFamily: 'JetBrains Mono, monospace', 
            fontSize: '12px',
            overflowY: 'auto'
          }}>
            {log.length === 0 ? (
              <span style={{ color: '#64748b' }}>Validation activity will appear here...</span>
            ) : (
              log.map((line, idx) => (
                <div key={idx} style={{ marginBottom: '6px', lineHeight: 1.4 }}>{line}</div>
              ))
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
