import React, { useState } from 'react';
import { UploadCloud, FileSpreadsheet, CheckCircle, AlertCircle, FileCheck, RefreshCw, Layers, ArrowRight, Database } from 'lucide-react';
import { parseJsonSafe } from '../utils/api';

export default function UploadDataset({ onRefreshStats, setCurrentPage, datasetsInfo, onSwitchDataset }) {
  const [file, setFile] = useState(null);
  const [inspecting, setInspecting] = useState(false);
  const [ingesting, setIngesting] = useState(false);
  const [inspectedData, setInspectedData] = useState(null);
  const [selectedSheet, setSelectedSheet] = useState('');
  const [statusMessage, setStatusMessage] = useState(null);
  const [isError, setIsError] = useState(false);

  const handleFileChange = async (e) => {
    if (e.target.files && e.target.files[0]) {
      const chosen = e.target.files[0];
      setFile(chosen);
      setStatusMessage(null);
      setIsError(false);
      setInspecting(true);

      const formData = new FormData();
      formData.append('file', chosen);

      try {
        const res = await fetch('/api/inspect-excel', {
          method: 'POST',
          body: formData,
        });
        const data = await parseJsonSafe(res);
        if (!res.ok) throw new Error(data.detail || 'Could not inspect workbook');
        setInspectedData(data);
        setSelectedSheet(data.recommended_sheet || data.sheets?.[0]?.sheet_name || '');
      } catch (err) {
        setIsError(true);
        setStatusMessage(err.message);
        setInspectedData(null);
      } finally {
        setInspecting(false);
        e.target.value = '';
      }
    }
  };

  const handleIngestSelectedSheet = async () => {
    if (!inspectedData || !selectedSheet) return;
    setIngesting(true);
    setStatusMessage(null);
    setIsError(false);

    try {
      const res = await fetch('/api/ingest-sheet', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          saved_token: inspectedData.saved_token,
          sheet_name: selectedSheet,
          original_filename: inspectedData.filename
        })
      });
      const data = await parseJsonSafe(res);
      if (!res.ok) throw new Error(data.detail || 'Ingestion failed');

      setStatusMessage(data.message);
      await onRefreshStats();
    } catch (err) {
      setIsError(true);
      setStatusMessage(err.message);
    } finally {
      setIngesting(false);
    }
  };

  const handleLoadSample = async () => {
    setIngesting(true);
    setStatusMessage(null);
    setIsError(false);

    try {
      const res = await fetch('/api/load-sample', { method: 'POST' });
      const data = await parseJsonSafe(res);
      if (!res.ok) throw new Error(data.detail || 'Failed to load sample');
      setStatusMessage(data.message);
      await onRefreshStats();
    } catch (err) {
      setIsError(true);
      setStatusMessage(err.message);
    } finally {
      setIngesting(false);
    }
  };

  const datasets = datasetsInfo?.datasets || [];

  return (
    <div className="page-container" style={{ maxWidth: '960px' }}>
      <div className="page-header">
        <div>
          <h1 className="page-title">Upload Any Excel Workbook</h1>
          <p className="page-description">
            Universal sheet processor: works on any <code>.xlsx</code> workbook, single or multi-sheet, headered or headerless.
          </p>
        </div>
      </div>

      {statusMessage && (
        <div 
          className="card" 
          style={{ 
            marginBottom: '24px', 
            background: isError ? 'var(--error-bg)' : 'var(--success-bg)',
            borderColor: isError ? 'var(--error-border)' : 'var(--success-border)',
            color: isError ? 'var(--error-text)' : 'var(--success-text)',
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: '12px'
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: '12px' }}>
            {isError ? <AlertCircle size={20} /> : <CheckCircle size={20} />}
            <div>
              <strong style={{ display: 'block' }}>{isError ? 'Error' : 'Sheet Loaded & Scanned'}</strong>
              <span style={{ fontSize: '14px' }}>{statusMessage}</span>
            </div>
          </div>
          {!isError && (
            <button className="btn btn-primary btn-sm" onClick={() => setCurrentPage('excel-view')}>
              Open Excel Sheet View <ArrowRight size={14} />
            </button>
          )}
        </div>
      )}

      {/* Strict Processing Guarantees */}
      <div className="card" style={{ marginBottom: '24px', background: '#faf5ff', borderColor: '#e9d5ff' }}>
        <div style={{ display: 'flex', gap: '14px' }}>
          <FileCheck size={24} color="var(--primary)" style={{ flexShrink: 0, marginTop: '2px' }} />
          <div>
            <h3 style={{ fontSize: '15px', fontWeight: 700, color: '#3b0764' }}>Universal & Brutally Strict Processing:</h3>
            <ul style={{ fontSize: '13px', color: '#6b21a8', marginTop: '6px', lineHeight: 1.6, paddingLeft: '18px' }}>
              <li><strong>Works on ANY Sheet:</strong> Handles <code>Smart Replies</code>, <code>Sheet1</code>, custom sheet names with spaces, plural headers (<code>Intents</code>), and headerless sheets.</li>
              <li><strong>Learning_to_Swim Protection:</strong> When both <code>Smart Replies</code> and <code>Sheet1</code> are present, <code>Smart Replies</code> is auto-selected and <code>Sheet1</code> is ignored.</li>
              <li><strong>Immutable Conversations:</strong> Original conversations are strictly preserved character-for-character and exported back into your exact workbook structure.</li>
              <li><strong>Instant Scan:</strong> Structural, punctuation, spelling, duplicate-intent, and word-count violations are flagged immediately upon load.</li>
            </ul>
          </div>
        </div>
      </div>

      {/* Upload Dropzone */}
      <div className="card" style={{ textAlign: 'center', padding: '36px 24px', borderStyle: 'dashed', borderWidth: '2px', marginBottom: '24px' }}>
        <UploadCloud size={48} color="var(--primary)" style={{ margin: '0 auto 14px' }} />
        <h3 style={{ fontSize: '18px', fontWeight: 700 }}>Select any Excel (.xlsx) file</h3>
        <p style={{ color: 'var(--text-muted)', fontSize: '14px', margin: '8px 0 20px' }}>
          All sheets inside the workbook will be inspected automatically so you can choose which sheet to validate.
        </p>

        <input 
          type="file" 
          accept=".xlsx" 
          id="file-upload" 
          style={{ display: 'none' }} 
          onChange={handleFileChange}
        />

        <label htmlFor="file-upload" className="btn btn-primary" style={{ cursor: 'pointer' }}>
          <FileSpreadsheet size={16} /> {inspecting ? 'Inspecting Workbook...' : (file ? `Selected: ${file.name}` : 'Choose Excel File (.xlsx)')}
        </label>

        {/* Sheet Selector Panel after Inspect */}
        {inspectedData && (
          <div style={{ marginTop: '28px', textAlign: 'left', borderTop: '1px solid var(--border)', paddingTop: '20px' }}>
            <h4 style={{ fontSize: '15px', fontWeight: 700, marginBottom: '12px', display: 'flex', alignItems: 'center', gap: '8px' }}>
              <Layers size={18} color="var(--primary)" /> Detected Sheets in <code>{inspectedData.filename}</code>:
            </h4>

            <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(220px, 1fr))', gap: '12px', marginBottom: '18px' }}>
              {inspectedData.sheets.map((s) => {
                const isSelected = selectedSheet === s.sheet_name;
                return (
                  <div
                    key={s.sheet_name}
                    onClick={() => setSelectedSheet(s.sheet_name)}
                    style={{
                      padding: '14px',
                      borderRadius: '10px',
                      border: `2px solid ${isSelected ? 'var(--primary)' : 'var(--border)'}`,
                      background: isSelected ? '#faf5ff' : 'white',
                      cursor: 'pointer',
                      transition: 'all 0.15s ease'
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '6px' }}>
                      <strong style={{ fontSize: '14px', color: '#1e1b4b' }}>{s.sheet_name}</strong>
                      {s.sheet_name === inspectedData.recommended_sheet && (
                        <span className="badge badge-purple" style={{ fontSize: '10px' }}>Recommended</span>
                      )}
                    </div>
                    <div style={{ fontSize: '12px', color: 'var(--text-muted)' }}>
                      Rows: <strong>{s.row_count}</strong> &bull; {s.has_header ? 'Header Row' : 'Headerless'}
                    </div>
                  </div>
                );
              })}
            </div>

            <div style={{ display: 'flex', justifyContent: 'flex-end', gap: '12px' }}>
              <button 
                className="btn btn-primary" 
                onClick={handleIngestSelectedSheet}
                disabled={ingesting || !selectedSheet}
              >
                {ingesting ? 'Ingesting & Scanning...' : `Load & Scan Sheet "${selectedSheet}"`}
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Previously Loaded Datasets / Quick Switch */}
      {datasets.length > 0 && (
        <div className="card" style={{ marginBottom: '20px' }}>
          <div className="card-header">
            <div className="card-title">
              <Database size={18} color="var(--primary)" /> Loaded Workbooks & Sheets
            </div>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
            {datasets.map((ds) => (
              <div 
                key={ds.id} 
                style={{ 
                  display: 'flex', 
                  alignItems: 'center', 
                  justifyContent: 'space-between', 
                  padding: '10px 14px', 
                  borderRadius: '8px',
                  background: ds.is_active ? '#f5f3ff' : '#f8fafc',
                  border: `1px solid ${ds.is_active ? '#ddd6fe' : '#e2e8f0'}`
                }}
              >
                <div>
                  <strong style={{ fontSize: '14px' }}>{ds.filename}</strong>
                  <span style={{ fontSize: '12px', color: 'var(--text-muted)', marginLeft: '10px' }}>
                    Sheet: <code>{ds.sheet_name}</code> &bull; {ds.total_conversations} conversations
                  </span>
                </div>
                {ds.is_active ? (
                  <span className="badge badge-success">Active Sheet</span>
                ) : (
                  <button className="btn btn-secondary btn-sm" onClick={() => onSwitchDataset(ds.id)}>
                    Switch to Sheet
                  </button>
                )}
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Quick Load Default Sample */}
      <div style={{ textAlign: 'center', marginTop: '12px' }}>
        <button className="btn btn-secondary btn-sm" onClick={handleLoadSample} disabled={ingesting}>
          <RefreshCw size={14} /> Reload Bundled Sample: Learning_to_Swim10.xlsx
        </button>
      </div>
    </div>
  );
}
