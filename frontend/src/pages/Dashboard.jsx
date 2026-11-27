import React from 'react';
import { 
  CheckCircle2, 
  XCircle, 
  Clock, 
  Layers, 
  ArrowRight, 
  BarChart3, 
  ShieldCheck, 
  Check, 
  AlertCircle
} from 'lucide-react';

export default function Dashboard({ stats, setCurrentPage, onTriggerValidation }) {
  const metricCards = [
    { title: 'Total Conversations', value: stats?.total_conversations || 0, icon: Layers, type: 'neutral' },
    { title: 'Total Replies', value: stats?.total_replies || 0, icon: Layers, type: 'neutral' },
    { title: 'Valid Replies', value: stats?.valid_replies || 0, icon: CheckCircle2, type: 'valid' },
    { title: 'Invalid Replies', value: stats?.invalid_replies || 0, icon: XCircle, type: 'invalid' },
    { title: 'Pending Reviews', value: stats?.pending_reviews || 0, icon: Clock, type: 'warning' },
    { title: 'Completion Rate', value: `${stats?.completion_percentage || 0}%`, icon: ShieldCheck, type: 'purple' },
  ];

  const ruleNames = [
    "Contextual Relevance", "Speaker Perspective", "Naturalness", "Intent Accuracy",
    "Single Intent", "Intent Uniqueness", "Word Count (3-4)", "Grammar",
    "Tone (Simple/Informal)", "Logical Consistency", "Redundancy", "Assumptions",
    "Clarity", "Punctuation (? / .)", "Repetition Across Samples"
  ];

  return (
    <div className="page-container">
      <div className="page-header">
        <div>
          <h1 className="page-title">Dashboard Overview</h1>
          <p className="page-description">Real-time conversational validation, intent distribution & compliance analytics.</p>
        </div>
        <div style={{ display: 'flex', gap: '12px' }}>
          <button className="btn btn-secondary" onClick={() => setCurrentPage('review')}>
            Manual Review <ArrowRight size={16} />
          </button>
          <button className="btn btn-primary" onClick={() => setCurrentPage('validation')}>
            Run Validation Batch
          </button>
        </div>
      </div>

      {/* Metrics Grid */}
      <div className="metrics-grid">
        {metricCards.map((card, i) => (
          <div key={i} className={`metric-card ${card.type}`}>
            <span className="metric-title">{card.title}</span>
            <div className="metric-value">{card.value}</div>
          </div>
        ))}
      </div>

      {/* Validation Completion Bar */}
      <div className="card" style={{ marginBottom: '24px' }}>
        <div className="card-header">
          <div className="card-title">
            <ShieldCheck size={20} color="var(--primary)" /> Dataset Review Progress
          </div>
          <span style={{ fontWeight: 700, color: 'var(--primary)' }}>
            {stats?.completion_percentage || 0}% Completed
          </span>
        </div>
        <div className="progress-bar-bg">
          <div 
            className="progress-bar-fill" 
            style={{ width: `${Math.max(stats?.completion_percentage || 0, 5)}%` }}
          />
        </div>
      </div>

      {/* 2-Column Split: Intent Distribution & 15 Rules Checklist */}
      <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '24px' }}>
        {/* Intent Distribution Card */}
        <div className="card">
          <div className="card-header">
            <div className="card-title">
              <BarChart3 size={18} color="var(--primary)" /> Intent Distribution (All 9 Categories)
            </div>
          </div>
          <p style={{ fontSize: '13px', color: 'var(--text-muted)', marginBottom: '16px' }}>
            Enforces 3 unique intents per conversation. No duplicates permitted.
          </p>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '10px' }}>
            {stats?.intent_distribution && Object.keys(stats.intent_distribution).length > 0 ? (
              Object.entries(stats.intent_distribution).map(([intent, count]) => {
                const total = stats.total_replies || 1;
                const pct = Math.round((count / total) * 100);
                return (
                  <div key={intent} style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: '13px' }}>
                      <span style={{ fontWeight: 600 }}>{intent}</span>
                      <span style={{ color: 'var(--text-muted)' }}>{count} ({pct}%)</span>
                    </div>
                    <div style={{ height: '6px', background: '#f1f5f9', borderRadius: '4px', overflow: 'hidden' }}>
                      <div style={{ height: '100%', width: `${pct}%`, background: 'var(--primary)' }} />
                    </div>
                  </div>
                );
              })
            ) : (
              <div style={{ textAlign: 'center', padding: '24px', color: 'var(--text-muted)', fontSize: '14px' }}>
                Load or validate dataset to view intent breakdown.
              </div>
            )}
          </div>
        </div>

        {/* 15 Validation Rules Reference Card */}
        <div className="card">
          <div className="card-header">
            <div className="card-title">
              <CheckCircle2 size={18} color="var(--success)" /> 15 Validation Criteria Status
            </div>
            <span className="badge badge-purple">AI + Python</span>
          </div>
          <p style={{ fontSize: '13px', color: 'var(--text-muted)', marginBottom: '16px' }}>
            Automated compliance check across deterministic rules and Gemini conversational evaluation.
          </p>

          <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', maxHeight: '380px', overflowY: 'auto' }}>
            {ruleNames.map((ruleName, idx) => {
              const ruleId = idx + 1;
              const ruleStat = stats?.rule_pass_rates?.[ruleId];
              const isPython = [6, 7, 14, 15].includes(ruleId);
              return (
                <div 
                  key={ruleId}
                  style={{ 
                    display: 'flex', 
                    alignItems: 'center', 
                    justifyContent: 'space-between', 
                    padding: '8px 12px', 
                    background: '#f8fafc', 
                    borderRadius: '8px',
                    fontSize: '13px' 
                  }}
                >
                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                    <span style={{ fontWeight: 700, color: 'var(--primary)', width: '22px' }}>{ruleId}.</span>
                    <span>{ruleName}</span>
                  </div>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                    <span style={{ fontSize: '11px', color: 'var(--text-muted)' }}>
                      {isPython ? 'Python' : 'Gemini'}
                    </span>
                    {ruleStat ? (
                      <span className={`badge ${ruleStat.failed === 0 ? 'badge-success' : 'badge-error'}`} style={{ fontSize: '11px', padding: '2px 8px' }}>
                        {ruleStat.failed === 0 ? `${ruleStat.passed} Passed` : `${ruleStat.failed} Failed`}
                      </span>
                    ) : (
                      <span className="badge badge-neutral" style={{ fontSize: '11px', padding: '2px 8px' }}>
                        Ready
                      </span>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </div>
  );
}
