import React, { useState } from 'react';
import { Download, FileSpreadsheet, ShieldCheck, CheckCircle2 } from 'lucide-react';

export default function ExportDataset({ stats, datasetsInfo }) {
  const [downloading, setDownloading] = useState(false);
  const [exportError, setExportError] = useState(null);
  const activeDs = datasetsInfo?.datasets?.find(d => d.is_active) || datasetsInfo?.datasets?.[0];
  const baseName = activeDs?.filename?.replace(/\.xlsx?$/i, '') || 'Smart_Replies';

  const handleDownload = async () => {
    setDownloading(true);
    setExportError(null);
    try {
      const response = await fetch('/api/export');
      if (!response.ok) throw new Error('Export download failed');
      
      const blob = await response.blob();
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${baseName}_Validated_Export.xlsx`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    } catch (err) {
      setExportError(`Export error: ${err.message}`);
    } finally {
      setDownloading(false);
    }
  };

  return (
    <div className="page-container" style={{ maxWidth: '850px' }}>
      <div className="page-header">
        <div>
          <h1 className="page-title">Export Validated Dataset</h1>
          <p className="page-description">
            Download the corrected Excel workbook for <strong>{activeDs?.filename || 'active dataset'}</strong> (Sheet: <code>{activeDs?.sheet_name || 'Smart Replies'}</code>).
          </p>
        </div>
      </div>

      <div className="card" style={{ marginBottom: '24px' }}>
        <div className="card-header">
          <div className="card-title">
            <ShieldCheck size={20} color="var(--success)" /> Export Integrity Guarantees
          </div>
        </div>

        <div style={{ display: 'flex', flexDirection: 'column', gap: '14px', fontSize: '14px', color: '#334155' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
            <CheckCircle2 size={18} color="var(--success)" />
            <span><strong>Character-for-character conversation preservation:</strong> All {stats?.total_conversations || 0} original conversations remain 100% untouched.</span>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
            <CheckCircle2 size={18} color="var(--success)" />
            <span><strong>Exact record order & workbook structure:</strong> Preserved across the target sheet (<code>{activeDs?.sheet_name || 'Smart Replies'}</code>).</span>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
            <CheckCircle2 size={18} color="var(--success)" />
            <span><strong>Standard multiline format:</strong> <code>1. ... \n 2. ... \n 3. ...</code> for replies and intents.</span>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: '10px' }}>
            <CheckCircle2 size={18} color="var(--success)" />
            <span><strong>Source file safety:</strong> Original uploaded file is never modified or overwritten.</span>
          </div>
        </div>
      </div>

      <div className="card" style={{ textAlign: 'center', padding: '36px 24px' }}>
        <FileSpreadsheet size={48} color="var(--primary)" style={{ margin: '0 auto 16px' }} />
        <h3 style={{ fontSize: '18px', fontWeight: 700 }}>Ready to download the corrected workbook</h3>
        <p style={{ color: 'var(--text-muted)', fontSize: '14px', margin: '8px 0 24px' }}>
          File name: <code>{baseName}_Validated_Export.xlsx</code>
        </p>
        {exportError && (
          <div style={{ marginBottom: '16px', padding: '10px 14px', borderRadius: '8px', background: 'var(--error-bg)', color: 'var(--error-text)', fontSize: '13px' }}>
            {exportError}
          </div>
        )}

        <button 
          className="btn btn-primary" 
          onClick={handleDownload}
          disabled={downloading}
          style={{ padding: '12px 28px', fontSize: '15px' }}
        >
          <Download size={18} /> {downloading ? 'Preparing Excel File...' : 'Download Validated Excel (.xlsx)'}
        </button>
      </div>
    </div>
  );
}
