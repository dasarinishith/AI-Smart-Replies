import React from 'react';
import {
  LayoutDashboard,
  FileSpreadsheet,
  Upload,
  TableProperties,
  CheckCircle2,
  Edit3,
  History,
  Download,
  Settings,
  Sparkles,
  MessageSquare
} from 'lucide-react';

export default function Sidebar({ currentPage, setCurrentPage, stats, health }) {
  const navItems = [
    { id: 'dashboard', label: 'Dashboard', icon: LayoutDashboard },
    { id: 'excel-view', label: 'Excel Sheet View (All)', icon: FileSpreadsheet },
    { id: 'upload', label: 'Upload Dataset', icon: Upload },
    { id: 'overview', label: 'Dataset Overview', icon: TableProperties },
    { id: 'validation', label: 'Reply Validation', icon: CheckCircle2 },
    { id: 'review', label: 'Manual Review', icon: Edit3 },
    { id: 'history', label: 'Validation History', icon: History },
    { id: 'export', label: 'Export Dataset', icon: Download },
    { id: 'settings', label: 'Settings', icon: Settings },
  ];

  return (
    <aside className="sidebar">
      <div className="sidebar-header">
        <div className="sidebar-logo-icon">
          <MessageSquare size={22} />
        </div>
        <div>
          <div className="sidebar-title">Smart Replies</div>
          <div className="sidebar-subtitle">Validation Platform</div>
        </div>
      </div>

      <nav className="sidebar-nav">
        {navItems.map((item) => {
          const Icon = item.icon;
          const isActive = currentPage === item.id;
          return (
            <button
              key={item.id}
              className={`nav-item ${isActive ? 'active' : ''}`}
              onClick={() => setCurrentPage(item.id)}
            >
              <Icon size={18} />
              <span>{item.label}</span>
            </button>
          );
        })}
      </nav>

      <div className="sidebar-footer">
        <div style={{ display: 'flex', alignItems: 'center', gap: '8px', marginBottom: '8px' }}>
          <Sparkles size={16} color="var(--primary)" />
          <span style={{ fontSize: '12px', fontWeight: 600 }}>100% Accuracy Mode</span>
        </div>
        <div style={{ fontSize: '11px', color: 'var(--text-muted)' }}>
          Engine: <code style={{ color: 'var(--primary)', fontWeight: 600 }}>{health?.active_model || 'gemini-3.5-flash-lite'}</code>
        </div>
      </div>
    </aside>
  );
}
