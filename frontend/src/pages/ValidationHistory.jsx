import React, { useState, useEffect } from 'react';
import { History, ShieldCheck, Edit, Sparkles, Upload, RefreshCw } from 'lucide-react';

export default function ValidationHistory() {
  const [logs, setLogs] = useState([]);
  const [loading, setLoading] = useState(false);

  const fetchLogs = async () => {
    setLoading(true);
    try {
      const res = await fetch('/api/audit-logs');
      const data = await res.json();
      setLogs(data || []);
    } catch (err) {
      console.error('Error fetching audit logs:', err);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchLogs();
  }, []);

  const getActionBadge = (action) => {
    switch (action) {
      case 'approved':
        return <span className="badge badge-success"><ShieldCheck size={12} /> Approved</span>;
      case 'ai_correction':
        return <span className="badge badge-purple"><Sparkles size={12} /> AI Correction</span>;
      case 'manual_edit':
        return <span className="badge badge-warning"><Edit size={12} /> Manual Edit</span>;
      case 'dataset_upload':
        return <span className="badge badge-neutral"><Upload size={12} /> Ingestion</span>;
      default:
        return <span className="badge badge-neutral">{action}</span>;
    }
  };

  return (
    <div className="page-container">
      <div className="page-header">
        <div>
          <h1 className="page-title">Validation Audit History</h1>
          <p className="page-description">
            Complete audit trail of automated validations, AI-generated corrections, and manual approvals.
          </p>
        </div>
        <button className="btn btn-secondary btn-sm" onClick={fetchLogs}>
          <RefreshCw size={14} /> Refresh Logs
        </button>
      </div>

      <div className="card">
        <div className="table-container">
          <table className="custom-table">
            <thead>
              <tr>
                <th style={{ width: '80px' }}>ID</th>
                <th style={{ width: '160px' }}>Timestamp</th>
                <th style={{ width: '140px' }}>Action</th>
                <th style={{ width: '120px' }}>Conversation</th>
                <th>Details</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr>
                  <td colSpan={5} style={{ textAlign: 'center', padding: '40px', color: 'var(--text-muted)' }}>
                    Loading audit trail...
                  </td>
                </tr>
              ) : logs.length === 0 ? (
                <tr>
                  <td colSpan={5} style={{ textAlign: 'center', padding: '40px', color: 'var(--text-muted)' }}>
                    No audit logs recorded yet.
                  </td>
                </tr>
              ) : (
                logs.map((log) => (
                  <tr key={log.id}>
                    <td style={{ fontWeight: 600, color: 'var(--text-muted)' }}>#{log.id}</td>
                    <td style={{ fontSize: '13px', color: 'var(--text-muted)' }}>
                      {new Date(log.created_at).toLocaleString()}
                    </td>
                    <td>{getActionBadge(log.action)}</td>
                    <td style={{ fontWeight: 600, color: 'var(--primary)' }}>
                      {log.conversation_id ? `Conv #${log.conversation_id}` : 'System'}
                    </td>
                    <td style={{ fontSize: '13px' }}>{log.details}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
