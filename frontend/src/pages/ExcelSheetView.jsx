import React, { useState, useEffect, useRef } from 'react';
import { 
  FileSpreadsheet, 
  Sparkles, 
  Download, 
  Search, 
  CheckCircle2, 
  AlertCircle, 
  RefreshCw,
  Edit2,
  Check,
  XCircle,
  ShieldAlert,
  Wand2,
  Scale
} from 'lucide-react';
import { parseJsonSafe } from '../utils/api';

export default function ExcelSheetView({ onSelectConversation, setCurrentPage, onRefreshStats, activeDatasetId }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [jobState, setJobState] = useState(null);
  const [search, setSearch] = useState('');
  const [filterMode, setFilterMode] = useState('all'); // all, invalid, valid, pending
  const [notification, setNotification] = useState(null);
  const [showSuggestions, setShowSuggestions] = useState(true);
  const pollRef = useRef(null);

  const fetchExcelData = async () => {
    setLoading(true);
    try {
      const res = await fetch('/api/excel-view');
      const json = await parseJsonSafe(res);
      if (!res.ok) throw new Error(json.detail || 'Could not load Excel data');
      setData(json);
    } catch (err) {
      console.error('Error fetching Excel view:', err);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (pollRef.current) {
      clearInterval(pollRef.current);
      pollRef.current = null;
    }
    setJobState(null);
    setNotification(null);
    fetchExcelData();
    return () => {
      if (pollRef.current) clearInterval(pollRef.current);
    };
  }, [activeDatasetId]);

  const pollJob = (job, onDoneText) => {
    setJobState(job);
    if (pollRef.current) clearInterval(pollRef.current);
    pollRef.current = setInterval(async () => {
      try {
        const jRes = await fetch(`/api/jobs/${job.job_id}`);
        if (!jRes.ok) {
          clearInterval(pollRef.current);
          pollRef.current = null;
          setJobState(null);
          await fetchExcelData();
          return;
        }
        const jData = await parseJsonSafe(jRes);
        setJobState(jData);

        if (jData.status === 'completed') {
          clearInterval(pollRef.current);
          pollRef.current = null;
          await fetchExcelData();
          if (onRefreshStats) onRefreshStats();
          setNotification({ type: 'success', text: onDoneText(jData) });
        } else if (jData.status === 'failed') {
          clearInterval(pollRef.current);
          pollRef.current = null;
          setNotification({ type: 'error', text: `Job error: ${jData.error}` });
        }
      } catch (err) {
        console.error('Polling error:', err);
      }
    }, 750);
  };

  const startAuditJob = async (autoApply) => {
    if (autoApply && !window.confirm('Run Brutal AI + Python Audit & Auto-Apply verified fixes for every failing reply? (Original conversations will remain 100% untouched.)')) {
      return;
    }
    setNotification(null);
    try {
      const res = await fetch(`/api/audit-all?auto_apply=${autoApply}`, { method: 'POST' });
      const job = await parseJsonSafe(res);
      if (!res.ok) throw new Error(job.detail || 'Could not start audit job');
      pollJob(job, (jData) =>
        autoApply
          ? `Completed across ${jData.total} rows: detected ${jData.issues_detected} issues and applied ${jData.fixes_applied} verified fixes!`
          : `Brutal Deep Audit finished across ${jData.total} rows: ${jData.issues_detected} reply issues detected with verified fixes ready!`
      );
    } catch (err) {
      setNotification({ type: 'error', text: err.message });
    }
  };

  const startBalanceJob = async () => {
    if (!window.confirm('Balance all 9 intents evenly across all conversations? This keeps 3 unique intents per row and generates context-specific 3-4 word replies for reassigned slots.')) {
      return;
    }
    setNotification(null);
    try {
      const res = await fetch('/api/balance-intents', { method: 'POST' });
      const job = await parseJsonSafe(res);
      if (!res.ok) throw new Error(job.detail || 'Could not start balance job');
      pollJob(job, (jData) =>
        `All 9 intents balanced evenly across ${jData.total} conversations (${jData.fixes_applied} replies updated cleanly)!`
      );
    } catch (err) {
      setNotification({ type: 'error', text: err.message });
    }
  };

  const handleApplyRowSuggestion = async (convId) => {
    try {
      const res = await fetch(`/api/conversations/${convId}/apply-suggestions`, { method: 'POST' });
      if (!res.ok) throw new Error('Failed to apply row suggestion');
      await fetchExcelData();
      if (onRefreshStats) onRefreshStats();
    } catch (err) {
      setNotification({ type: 'error', text: err.message });
    }
  };

  const handleExport = async () => {
    try {
      const response = await fetch('/api/export');
      if (!response.ok) throw new Error('Download failed');
      const disp = response.headers.get('content-disposition');
      let filename = `${data?.filename?.replace(/\.xlsx?$/i, '') || 'Smart_Replies'}_Validated_Export.xlsx`;
      if (disp && disp.includes('filename=')) {
        filename = disp.split('filename=')[1].replace(/["']/g, '');
      }
      const blob = await response.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    } catch (err) {
      setNotification({ type: 'error', text: err.message });
    }
  };

  const records = data?.records || [];
  const filteredRecords = records.filter(r => {
    if (filterMode === 'invalid' && r.status !== 'invalid') return false;
    if (filterMode === 'valid' && !['valid', 'approved'].includes(r.status)) return false;
    if (filterMode === 'pending' && r.status !== 'pending') return false;
    if (!search) return true;
    const q = search.toLowerCase();
    return (
      r.original_chat.toLowerCase().includes(q) ||
      r.response_formatted.toLowerCase().includes(q) ||
      r.intent_formatted.toLowerCase().includes(q) ||
      String(r.row_index).includes(q)
    );
  });

  const isRunning = jobState && (jobState.status === 'starting' || jobState.status === 'running');
  const progressPct = jobState && jobState.total > 0 ? Math.round((jobState.processed / jobState.total) * 100) : 0;

  // Compute live 9-intent distribution across active sheet
  const intentCounts = {};
  records.forEach(r => {
    (r.replies || []).forEach(rep => {
      if (rep.intent) intentCounts[rep.intent] = (intentCounts[rep.intent] || 0) + 1;
    });
  });

  return (
    <div className="page-container" style={{ maxWidth: '100%', padding: '24px 32px' }}>
      {/* Top Banner Toolbar */}
      <div className="page-header" style={{ flexWrap: 'wrap', gap: '16px' }}>
        <div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
            <FileSpreadsheet size={26} color="var(--primary)" />
            <h1 className="page-title">
              Excel Sheet View: {data?.filename || 'Loading...'}
            </h1>
            {data?.sheet_name && (
              <span className="badge badge-purple" style={{ fontSize: '12px' }}>
                Sheet: {data.sheet_name}
              </span>
            )}
          </div>
          <p className="page-description">
            Viewing all {data?.total_records || 0} records at once in the original Excel structure. Original conversations are strictly read-only.
          </p>
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
          <button 
            className="btn btn-secondary"
            onClick={() => startAuditJob(false)}
            disabled={isRunning || records.length === 0}
            style={{ borderColor: '#f59e0b', color: '#92400e', background: '#fffbeb' }}
          >
            <ShieldAlert size={16} /> {isRunning && !jobState?.auto_apply ? 'Auditing...' : 'Brutal Deep Audit (15 Rules)'}
          </button>

          <button 
            className="btn btn-secondary"
            onClick={startBalanceJob}
            disabled={isRunning || records.length === 0}
            style={{ borderColor: '#7c3aed', color: '#5b21b6', background: '#f5f3ff' }}
          >
            <Scale size={16} /> {isRunning && jobState?.job_type === 'balance' ? 'Balancing...' : '⚖️ Balance All 9 Intents'}
          </button>

          <button 
            className="btn btn-primary"
            onClick={() => startAuditJob(true)}
            disabled={isRunning || records.length === 0}
            style={{ 
              background: 'linear-gradient(135deg, #7c3aed 0%, #4f46e5 100%)',
              boxShadow: '0 4px 14px rgba(124, 58, 237, 0.35)'
            }}
          >
            <Sparkles size={16} /> {isRunning && jobState?.auto_apply && jobState?.job_type !== 'balance' ? 'Solving All...' : '⚡ Brutal Audit & Auto-Fix All'}
          </button>

          <button 
            className="btn btn-success"
            onClick={handleExport}
            disabled={records.length === 0}
          >
            <Download size={16} /> Export Excel (.xlsx)
          </button>
        </div>
      </div>

      {/* Real-time Progress Bar while Deep Audit runs */}
      {isRunning && (
        <div className="card" style={{ marginBottom: '16px', background: '#faf5ff', borderColor: '#ddd6fe' }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px', fontSize: '13px', fontWeight: 700, color: '#4c1d95' }}>
            <span style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
              <RefreshCw size={15} className="animate-spin" />
              {jobState.job_type === 'balance'
                ? 'Balancing All 9 Intents Contextually Across Conversations...'
                : jobState.auto_apply
                  ? 'Running Brutal 15-Rule Audit & Applying Verified Fixes...'
                  : 'Running Brutal 15-Rule AI + Python Audit...'}
            </span>
            <span>{jobState.processed} / {jobState.total} rows ({progressPct}%)</span>
          </div>
          <div className="progress-bar-bg">
            <div className="progress-bar-fill" style={{ width: `${Math.max(progressPct, 4)}%` }} />
          </div>
        </div>
      )}

      {notification && (
        <div 
          className="card" 
          style={{ 
            marginBottom: '16px', 
            padding: '12px 18px',
            background: notification.type === 'error' ? 'var(--error-bg)' : 'var(--success-bg)',
            borderColor: notification.type === 'error' ? 'var(--error-border)' : 'var(--success-border)',
            color: notification.type === 'error' ? 'var(--error-text)' : 'var(--success-text)',
            display: 'flex',
            alignItems: 'center',
            gap: '10px'
          }}
        >
          {notification.type === 'error' ? <AlertCircle size={18} /> : <CheckCircle2 size={18} />}
          <span style={{ fontSize: '14px', fontWeight: 600 }}>{notification.text}</span>
        </div>
      )}

      {/* 9-Intent Live Distribution Strip */}
      {Object.keys(intentCounts).length > 0 && (
        <div className="card" style={{ marginBottom: '14px', padding: '10px 16px', background: '#faf5ff', borderColor: '#e9d5ff' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap', fontSize: '12px' }}>
            <strong style={{ color: '#4c1d95', marginRight: '4px' }}>9-Intent Distribution:</strong>
            {Object.entries(intentCounts).sort((a, b) => b[1] - a[1]).map(([intentName, cnt]) => (
              <span key={intentName} className="badge badge-purple" style={{ fontSize: '11px', padding: '3px 9px' }}>
                {intentName}: <strong>{cnt}</strong>
              </span>
            ))}
          </div>
        </div>
      )}

      {/* Filter & Search Bar */}
      <div className="card" style={{ marginBottom: '16px', padding: '14px 20px' }}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: '14px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flex: 1, minWidth: '280px' }}>
            <Search size={16} color="var(--text-muted)" />
            <input
              type="text"
              className="form-input"
              placeholder="Filter sheet by text, speaker, intent, or row #..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              style={{ width: '100%', maxWidth: '380px', padding: '8px 14px' }}
            />
            {search && (
              <button className="btn btn-secondary btn-sm" onClick={() => setSearch('')}>Clear</button>
            )}
          </div>

          {/* Filter Pills */}
          <div style={{ display: 'flex', alignItems: 'center', gap: '8px', flexWrap: 'wrap' }}>
            <button
              className={`btn btn-sm ${filterMode === 'all' ? 'btn-primary' : 'btn-secondary'}`}
              onClick={() => setFilterMode('all')}
            >
              All ({data?.total_records || 0})
            </button>
            <button
              className={`btn btn-sm ${filterMode === 'invalid' ? 'btn-primary' : 'btn-secondary'}`}
              onClick={() => setFilterMode('invalid')}
              style={filterMode !== 'invalid' ? { color: 'var(--error-text)', borderColor: 'var(--error-border)' } : {}}
            >
              ❌ Invalid ({data?.invalid_count || 0})
            </button>
            <button
              className={`btn btn-sm ${filterMode === 'valid' ? 'btn-primary' : 'btn-secondary'}`}
              onClick={() => setFilterMode('valid')}
              style={filterMode !== 'valid' ? { color: 'var(--success-text)', borderColor: 'var(--success-border)' } : {}}
            >
              ✅ Valid ({data?.all_valid_count || 0})
            </button>
            <button
              className={`btn btn-sm ${filterMode === 'pending' ? 'btn-primary' : 'btn-secondary'}`}
              onClick={() => setFilterMode('pending')}
            >
              ⏳ Pending AI ({data?.pending_count || 0})
            </button>

            <div style={{ display: 'flex', alignItems: 'center', gap: '6px', marginLeft: '8px' }}>
              <input 
                type="checkbox" 
                id="toggle-sugg" 
                checked={showSuggestions} 
                onChange={(e) => setShowSuggestions(e.target.checked)}
                style={{ width: '15px', height: '15px', accentColor: 'var(--primary)' }}
              />
              <label htmlFor="toggle-sugg" style={{ fontSize: '12px', fontWeight: 600, cursor: 'pointer' }}>
                Suggestions
              </label>
            </div>
          </div>
        </div>
      </div>

      {/* Full Spreadsheet Grid (All Rows at Once) */}
      <div className="card" style={{ padding: 0, overflow: 'hidden', border: '1px solid #cbd5e1', boxShadow: '0 4px 16px rgba(0,0,0,0.06)' }}>
        <div style={{ maxHeight: '72vh', overflowY: 'auto', overflowX: 'auto' }}>
          <table className="custom-table" style={{ fontSize: '13px', width: '100%' }}>
            <thead style={{ position: 'sticky', top: 0, zIndex: 10, background: '#f1f5f9', boxShadow: '0 2px 4px rgba(0,0,0,0.04)' }}>
              <tr>
                <th style={{ width: '55px', textAlign: 'center', background: '#f8fafc', borderRight: '1px solid #e2e8f0' }}>Row</th>
                <th style={{ width: '100px', background: '#f8fafc', borderRight: '1px solid #e2e8f0' }}>ID</th>
                <th style={{ minWidth: '320px', width: '28%', background: '#f8fafc', borderRight: '1px solid #e2e8f0' }}>
                  Chat (Read-Only Original)
                </th>
                <th style={{ minWidth: '280px', width: '26%', background: '#f8fafc', borderRight: '1px solid #e2e8f0' }}>
                  Response (Smart Replies)
                </th>
                <th style={{ minWidth: '150px', width: '13%', background: '#f8fafc', borderRight: '1px solid #e2e8f0' }}>
                  Intent
                </th>
                <th style={{ width: '120px', textAlign: 'center', background: '#f8fafc', borderRight: '1px solid #e2e8f0' }}>
                  Status
                </th>
                {showSuggestions && (
                  <th style={{ minWidth: '260px', background: '#faf5ff', borderRight: '1px solid #e2e8f0' }}>
                    <div style={{ display: 'flex', alignItems: 'center', gap: '6px', color: '#6d28d9' }}>
                      <Sparkles size={14} /> Verified Suggestions & Fixes
                    </div>
                  </th>
                )}
                <th style={{ width: '90px', textAlign: 'center', background: '#f8fafc' }}>Action</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr>
                  <td colSpan={showSuggestions ? 8 : 7} style={{ textAlign: 'center', padding: '60px', color: 'var(--text-muted)' }}>
                    <RefreshCw size={28} className="animate-spin" color="var(--primary)" style={{ margin: '0 auto 12px' }} />
                    Loading complete Excel workbook grid...
                  </td>
                </tr>
              ) : filteredRecords.length === 0 ? (
                <tr>
                  <td colSpan={showSuggestions ? 8 : 7} style={{ textAlign: 'center', padding: '60px', color: 'var(--text-muted)' }}>
                    No rows match the current filter.
                  </td>
                </tr>
              ) : (
                filteredRecords.map((r, i) => {
                  const isRowInvalid = r.status === 'invalid';
                  const hasCachedSuggestions = r.replies.some(rep => rep.suggested_reply_text);
                  return (
                    <tr 
                      key={r.id} 
                      style={{ 
                        background: isRowInvalid ? '#fff5f5' : (i % 2 === 0 ? '#ffffff' : '#fcfcfd'),
                      }}
                    >
                      <td style={{ textAlign: 'center', fontWeight: 700, color: 'var(--primary)', borderRight: '1px solid #f1f5f9', background: '#f8fafc' }}>
                        {r.row_index}
                      </td>

                      <td style={{ color: 'var(--text-muted)', fontSize: '11px', fontFamily: 'JetBrains Mono, monospace', borderRight: '1px solid #f1f5f9' }}>
                        {r.original_id || '-'}
                      </td>

                      <td style={{ whiteSpace: 'pre-line', lineHeight: 1.45, color: '#1e293b', borderRight: '1px solid #f1f5f9', padding: '10px 14px' }}>
                        {r.original_chat}
                      </td>

                      <td style={{ borderRight: '1px solid #f1f5f9', padding: '10px 14px' }}>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                          {r.replies.map((rep) => (
                            <div key={rep.id}>
                              <div style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                                <span style={{ fontWeight: 700, color: rep.is_valid ? 'var(--primary)' : 'var(--error)', width: '16px' }}>
                                  {rep.reply_index}.
                                </span>
                                <span style={{ fontWeight: 600, color: rep.is_valid ? '#0f172a' : 'var(--error-text)' }}>
                                  {rep.reply_text || <em style={{ opacity: 0.6 }}>(empty)</em>}
                                </span>
                                <span style={{ fontSize: '10px', color: (rep.word_count === 3 || rep.word_count === 4) ? 'var(--text-muted)' : 'var(--error)', fontFamily: 'JetBrains Mono, monospace' }}>
                                  ({rep.word_count}w)
                                </span>
                              </div>
                              {!rep.is_valid && rep.failed_rules?.length > 0 && (
                                <div style={{ fontSize: '11px', color: 'var(--error-text)', marginLeft: '22px', marginTop: '2px' }}>
                                  &bull; {rep.failed_rules[0].details}
                                </div>
                              )}
                            </div>
                          ))}
                          {r.conv_failed_rules?.map(cf => (
                            <div key={cf.id} style={{ fontSize: '11px', color: 'var(--error-text)', fontWeight: 600 }}>
                              ⚠ {cf.details}
                            </div>
                          ))}
                        </div>
                      </td>

                      <td style={{ borderRight: '1px solid #f1f5f9', padding: '10px 14px' }}>
                        <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
                          {r.replies.map((rep) => (
                            <div key={rep.id} style={{ display: 'flex', alignItems: 'center', gap: '6px' }}>
                              <span style={{ fontWeight: 700, color: 'var(--primary)', width: '16px' }}>{rep.reply_index}.</span>
                              <span className={`badge ${rep.is_valid ? 'badge-purple' : 'badge-error'}`} style={{ fontSize: '11px', padding: '2px 8px' }}>
                                {rep.intent || 'Missing'}
                              </span>
                            </div>
                          ))}
                        </div>
                      </td>

                      <td style={{ textAlign: 'center', borderRight: '1px solid #f1f5f9', verticalAlign: 'middle' }}>
                        {r.status === 'approved' && <span className="badge badge-success"><Check size={12} /> Approved</span>}
                        {r.status === 'valid' && <span className="badge badge-success"><Check size={12} /> Valid</span>}
                        {r.status === 'invalid' && <span className="badge badge-error"><XCircle size={12} /> Invalid</span>}
                        {r.status === 'pending' && <span className="badge badge-warning">Pending AI</span>}
                      </td>

                      {showSuggestions && (
                        <td style={{ borderRight: '1px solid #f1f5f9', padding: '10px 14px', background: '#faf5ff' }}>
                          {hasCachedSuggestions ? (
                            <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
                              {r.replies.map((rep) => (
                                <div key={rep.id} style={{ fontSize: '12px' }}>
                                  <span style={{ fontWeight: 700, color: '#7c3aed' }}>{rep.reply_index}.</span>{' '}
                                  <span style={{ color: '#4c1d95', fontWeight: 600 }}>
                                    "{rep.suggested_reply_text || rep.reply_text}"
                                  </span>{' '}
                                  {rep.suggested_intent && rep.suggested_intent !== rep.intent && (
                                    <span className="badge badge-purple" style={{ fontSize: '10px', padding: '1px 5px' }}>
                                      ➔ {rep.suggested_intent}
                                    </span>
                                  )}
                                </div>
                              ))}
                              {isRowInvalid && (
                                <button
                                  className="btn btn-primary btn-sm"
                                  style={{ marginTop: '4px', padding: '4px 10px', fontSize: '11px' }}
                                  onClick={() => handleApplyRowSuggestion(r.id)}
                                >
                                  <Wand2 size={11} /> 1-Click Apply Fix
                                </button>
                              )}
                            </div>
                          ) : (
                            <span style={{ fontSize: '11px', color: 'var(--text-muted)' }}>
                              Run Brutal Deep Audit to generate suggestions
                            </span>
                          )}
                        </td>
                      )}

                      <td style={{ textAlign: 'center', verticalAlign: 'middle' }}>
                        <button 
                          className="btn btn-secondary btn-sm"
                          onClick={() => {
                            onSelectConversation(r.id);
                            setCurrentPage('review');
                          }}
                        >
                          <Edit2 size={12} /> Review
                        </button>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
