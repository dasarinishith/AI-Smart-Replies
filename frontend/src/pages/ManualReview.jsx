import React, { useState, useEffect, useRef } from 'react';
import { 
  ChevronLeft, 
  ChevronRight, 
  Sparkles, 
  Check, 
  CheckCircle2, 
  XCircle, 
  AlertCircle, 
  Lock, 
  Save, 
  ShieldCheck, 
  RefreshCw
} from 'lucide-react';
import { parseJsonSafe } from '../utils/api';

const ALLOWED_INTENTS = [
  "Agreement",
  "Rejection",
  "Uncertain",
  "Question",
  "Suggestion",
  "Disapproval",
  "Request",
  "Gratitude",
  "Apology"
];

export default function ManualReview({ activeConvId, setActiveConvId, onRefreshStats, activeDatasetId }) {
  const [conv, setConv] = useState(null);
  const [navItems, setNavItems] = useState([]);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [generating, setGenerating] = useState(false);
  const [notification, setNotification] = useState(null);

  const [reply1, setReply1] = useState('');
  const [intent1, setIntent1] = useState('Agreement');
  const [reply2, setReply2] = useState('');
  const [intent2, setIntent2] = useState('Rejection');
  const [reply3, setReply3] = useState('');
  const [intent3, setIntent3] = useState('Question');

  const [aiSuggestions, setAiSuggestions] = useState(null);
  const nextTimerRef = useRef(null);

  const fetchNavIndex = async () => {
    try {
      const res = await fetch('/api/conversations-nav');
      if (res.ok) {
        const data = await res.json();
        setNavItems(data);
        if (data.length > 0 && (!activeConvId || !data.some(d => d.id === activeConvId))) {
          setActiveConvId(data[0].id);
        }
      }
    } catch (err) {
      console.error('Error loading nav items:', err);
    }
  };

  useEffect(() => {
    fetchNavIndex();
  }, [activeDatasetId]);

  const fetchConversation = async (id) => {
    setLoading(true);
    setNotification(null);
    setAiSuggestions(null);
    try {
      const res = await fetch(`/api/conversations/${id}`);
      const data = await parseJsonSafe(res);
      if (!res.ok) throw new Error(data.detail || 'Could not load conversation');
      setConv(data);

      if (data.replies && data.replies.length === 3) {
        setReply1(data.replies[0].current_reply_text);
        setIntent1(data.replies[0].current_intent);
        setReply2(data.replies[1].current_reply_text);
        setIntent2(data.replies[1].current_intent);
        setReply3(data.replies[2].current_reply_text);
        setIntent3(data.replies[2].current_intent);

        // Pre-populate cached suggestions if present
        const hasCached = data.replies.some(r => r.suggested_reply_text);
        if (hasCached) {
          setAiSuggestions(data.replies.map(r => ({
            reply_index: r.reply_index,
            suggested_reply_text: r.suggested_reply_text || r.current_reply_text,
            suggested_intent: r.suggested_intent || r.current_intent,
            word_count: (r.suggested_reply_text || '').trim().split(/\s+/).filter(Boolean).length,
            reasoning: r.suggestion_reason || 'Verified alternative adhering to all 15 criteria.'
          })));
        }
      }
    } catch (err) {
      setNotification({ type: 'error', text: err.message });
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (nextTimerRef.current) {
      clearTimeout(nextTimerRef.current);
      nextTimerRef.current = null;
    }
    if (activeConvId) {
      fetchConversation(activeConvId);
    }
    return () => {
      if (nextTimerRef.current) {
        clearTimeout(nextTimerRef.current);
        nextTimerRef.current = null;
      }
    };
  }, [activeConvId]);

  const countTokens = (text) => {
    if (!text) return 0;
    return text.trim().split(/\s+/).filter(Boolean).length;
  };

  const handleSave = async (markApproved = false) => {
    setSaving(true);
    setNotification(null);
    try {
      const payload = {
        replies: [
          { current_reply_text: reply1, current_intent: intent1 },
          { current_reply_text: reply2, current_intent: intent2 },
          { current_reply_text: reply3, current_intent: intent3 },
        ],
        mark_approved: markApproved
      };

      const res = await fetch(`/api/conversations/${conv.id}/replies`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      });
      const data = await parseJsonSafe(res);
      if (!res.ok) throw new Error(data.detail || 'Save failed');

      setConv(data);
      onRefreshStats();
      fetchNavIndex();

      setNotification({ 
        type: 'success', 
        text: markApproved ? 'Conversation approved and validated successfully!' : 'Changes saved successfully.' 
      });

      if (markApproved) {
        if (nextTimerRef.current) clearTimeout(nextTimerRef.current);
        nextTimerRef.current = setTimeout(() => {
          nextTimerRef.current = null;
          handleNext();
        }, 800);
      }
    } catch (err) {
      setNotification({ type: 'error', text: err.message });
    } finally {
      setSaving(false);
    }
  };

  const handleGenerateAiCorrections = async () => {
    setGenerating(true);
    setNotification(null);
    try {
      const res = await fetch(`/api/conversations/${conv.id}/generate-replies`, {
        method: 'POST'
      });
      const data = await parseJsonSafe(res);
      if (!res.ok) throw new Error(data.detail || 'AI generation failed');

      setAiSuggestions(data.suggestions);
      setNotification({
        type: 'success',
        text: 'Generated verified alternatives meeting the 3-4 word and punctuation rules!'
      });
    } catch (err) {
      setNotification({ type: 'error', text: err.message });
    } finally {
      setGenerating(false);
    }
  };

  const applySuggestion = (index, sugg) => {
    if (index === 1) {
      setReply1(sugg.suggested_reply_text);
      setIntent1(sugg.suggested_intent);
    } else if (index === 2) {
      setReply2(sugg.suggested_reply_text);
      setIntent2(sugg.suggested_intent);
    } else if (index === 3) {
      setReply3(sugg.suggested_reply_text);
      setIntent3(sugg.suggested_intent);
    }
    setNotification({
      type: 'success',
      text: `Applied suggestion to Reply ${index}. Click Save Changes or Approve & Next.`
    });
  };

  const currentIndex = navItems.findIndex(n => n.id === conv?.id);

  const handlePrev = () => {
    if (currentIndex > 0) {
      setActiveConvId(navItems[currentIndex - 1].id);
    }
  };

  const handleNext = () => {
    if (currentIndex !== -1 && currentIndex < navItems.length - 1) {
      setActiveConvId(navItems[currentIndex + 1].id);
    }
  };

  const handleJumpNextByStatus = (targetStatuses) => {
    const nextTarget = navItems.slice(currentIndex + 1).find(n => targetStatuses.includes(n.status));
    if (nextTarget) {
      setActiveConvId(nextTarget.id);
    } else {
      const wrapped = navItems.find(n => targetStatuses.includes(n.status));
      if (wrapped) setActiveConvId(wrapped.id);
      else setNotification({ type: 'error', text: 'No matching conversations found.' });
    }
  };

  const renderChatBubbles = (chatText) => {
    if (!chatText) return null;
    const lines = chatText.split('\n').filter(Boolean);
    let firstSpeaker = null;

    return lines.map((line, idx) => {
      const colonIdx = line.indexOf(':');
      let speaker = 'Speaker';
      let message = line;
      if (colonIdx !== -1) {
        speaker = line.slice(0, colonIdx).trim();
        message = line.slice(colonIdx + 1).trim();
      }

      if (idx === 0) firstSpeaker = speaker;
      const isFirst = speaker === firstSpeaker;

      return (
        <div key={idx} className={`chat-bubble ${isFirst ? 'speaker-a' : 'speaker-b'}`}>
          <div className="chat-speaker-name">{speaker}</div>
          <div>{message}</div>
        </div>
      );
    });
  };

  if (loading && !conv) {
    return (
      <div className="page-container" style={{ textAlign: 'center', padding: '80px' }}>
        <RefreshCw size={32} className="animate-spin" color="var(--primary)" style={{ margin: '0 auto 16px' }} />
        <p style={{ color: 'var(--text-muted)' }}>Loading conversation review card...</p>
      </div>
    );
  }

  if (!conv) {
    return (
      <div className="page-container" style={{ textAlign: 'center', padding: '80px' }}>
        <p style={{ color: 'var(--text-muted)' }}>No conversation selected.</p>
      </div>
    );
  }

  const repliesState = [
    { num: 1, text: reply1, setText: setReply1, intent: intent1, setIntent: setIntent1, orig: conv.replies?.[0] },
    { num: 2, text: reply2, setText: setReply2, intent: intent2, setIntent: setIntent2, orig: conv.replies?.[1] },
    { num: 3, text: reply3, setText: setReply3, intent: intent3, setIntent: setIntent3, orig: conv.replies?.[2] },
  ];

  const currentIntents = [intent1.trim().toLowerCase(), intent2.trim().toLowerCase(), intent3.trim().toLowerCase()];
  const hasDuplicateIntents = new Set(currentIntents).size < 3;

  return (
    <div className="page-container" style={{ maxWidth: '1320px' }}>
      {/* Navigation Top Header */}
      <div className="page-header" style={{ flexWrap: 'wrap', gap: '14px' }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: '10px', flexWrap: 'wrap' }}>
          <button className="btn btn-secondary btn-sm" onClick={handlePrev} disabled={currentIndex <= 0}>
            <ChevronLeft size={16} /> Prev
          </button>

          <select 
            className="form-select"
            value={conv.id}
            onChange={(e) => setActiveConvId(Number(e.target.value))}
            style={{ width: '210px', padding: '6px 10px', fontSize: '13px' }}
          >
            {navItems.map((item, idx) => (
              <option key={item.id} value={item.id}>
                #{idx + 1} (Row {item.row_index}) - {item.status.toUpperCase()}
              </option>
            ))}
          </select>

          <button className="btn btn-secondary btn-sm" onClick={handleNext} disabled={currentIndex >= navItems.length - 1}>
            Next <ChevronRight size={16} />
          </button>

          <button 
            className="btn btn-secondary btn-sm" 
            onClick={() => handleJumpNextByStatus(['invalid'])}
            style={{ background: '#fef2f2', color: '#991b1b', borderColor: '#fecaca' }}
          >
            Next Failed
          </button>

          <button 
            className="btn btn-secondary btn-sm" 
            onClick={() => handleJumpNextByStatus(['pending', 'invalid'])}
            style={{ background: '#f5f3ff', color: 'var(--primary)', borderColor: '#ddd6fe' }}
          >
            Next Unapproved
          </button>
        </div>

        <div style={{ display: 'flex', gap: '10px' }}>
          <button 
            className="btn btn-secondary" 
            onClick={handleGenerateAiCorrections}
            disabled={generating}
            style={{ color: '#6d28d9', borderColor: '#ddd6fe', background: '#faf5ff' }}
          >
            <Sparkles size={16} /> {generating ? 'Generating...' : 'Regenerate AI Suggestions'}
          </button>
          <button 
            className="btn btn-primary" 
            onClick={() => handleSave(false)}
            disabled={saving}
          >
            <Save size={16} /> Save Changes
          </button>
          <button 
            className="btn btn-success" 
            onClick={() => handleSave(true)}
            disabled={saving}
          >
            <ShieldCheck size={16} /> Approve & Next
          </button>
        </div>
      </div>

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
          <span style={{ fontSize: '14px', fontWeight: 500 }}>{notification.text}</span>
        </div>
      )}

      {/* Conversation-Level Rules Banner */}
      <div className="card" style={{ marginBottom: '20px', padding: '14px 20px', background: '#ffffff' }}>
        <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '10px' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '16px' }}>
            <span style={{ fontSize: '13px', fontWeight: 700, color: 'var(--text-main)' }}>
              Conversation-Level Criteria:
            </span>
            <span className={`badge ${!hasDuplicateIntents ? 'badge-success' : 'badge-error'}`}>
              {!hasDuplicateIntents ? <Check size={12} /> : <XCircle size={12} />}
              Rule 6: 3 Distinct Intents {!hasDuplicateIntents ? '(Passed)' : '(Duplicate Found!)'}
            </span>
            {conv.conversation_rules?.map(cr => cr.rule_id === 15 && (
              <span key={cr.rule_id} className={`badge ${cr.passed ? 'badge-success' : 'badge-error'}`} title={cr.details}>
                {cr.passed ? <Check size={12} /> : <XCircle size={12} />}
                Rule 15: {cr.rule_name}
              </span>
            ))}
          </div>

          <span className="badge badge-purple" style={{ textTransform: 'uppercase' }}>
            Status: {conv.status}
          </span>
        </div>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: '400px 1fr', gap: '24px' }}>
        <div className="card" style={{ height: 'fit-content' }}>
          <div className="card-header">
            <div className="card-title">
              <Lock size={16} color="var(--primary)" /> Original Conversation
            </div>
            <span className="badge badge-purple" style={{ fontSize: '11px' }}>
              Read-Only
            </span>
          </div>
          <p style={{ fontSize: '12px', color: 'var(--text-muted)', marginBottom: '14px' }}>
            Preserved character-for-character including exact spelling, punctuation, and grammar.
          </p>

          <div className="chat-box" style={{ maxHeight: '550px', overflowY: 'auto' }}>
            {renderChatBubbles(conv.original_chat)}
          </div>
        </div>

        <div style={{ display: 'flex', flexDirection: 'column', gap: '20px' }}>
          {repliesState.map(({ num, text, setText, intent, setIntent, orig }) => {
            const wc = countTokens(text);
            const wcValid = wc === 3 || wc === 4;
            const intentLower = intent.trim().toLowerCase();
            const isQuestion = intentLower === 'question';
            const punctValid = isQuestion ? text.trim().endsWith('?') : text.trim().endsWith('.');
            const prefixValid =
              intentLower === 'rejection'
                ? text.trim().startsWith('No,')
                : intentLower === 'request'
                  ? /^Please\s+\S/.test(text.trim())
                  : true;
            const suggestion = aiSuggestions?.find(s => s.reply_index === num);

            return (
              <div 
                key={num} 
                className="card" 
                style={{ 
                  borderLeftWidth: '5px', 
                  borderLeftColor: wcValid && punctValid && prefixValid && orig?.status !== 'invalid' ? 'var(--success)' : 'var(--error)' 
                }}
              >
                <div className="card-header" style={{ marginBottom: '12px' }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
                    <span style={{ 
                      width: '26px', 
                      height: '26px', 
                      borderRadius: '50%', 
                      background: 'var(--primary)', 
                      color: 'white', 
                      display: 'flex', 
                      alignItems: 'center', 
                      justifyContent: 'center',
                      fontWeight: 700,
                      fontSize: '13px'
                    }}>
                      {num}
                    </span>
                    <strong style={{ fontSize: '15px' }}>Reply {num}</strong>
                  </div>

                  <div style={{ display: 'flex', gap: '8px', alignItems: 'center' }}>
                    <span className={`badge ${wcValid ? 'badge-success' : 'badge-error'}`} style={{ fontFamily: 'JetBrains Mono, monospace' }}>
                      {wc} {wc === 1 ? 'word' : 'words'} {wcValid ? '(Valid: 3–4 words)' : '(Invalid)'}
                    </span>
                    <span className={`badge ${punctValid ? 'badge-success' : 'badge-error'}`}>
                      {punctValid ? 'Punctuation: OK' : isQuestion ? 'Must end with ?' : 'Must end with .'}
                    </span>
                    {intentLower === 'rejection' && (
                      <span className={`badge ${prefixValid ? 'badge-success' : 'badge-error'}`}>
                        {prefixValid ? 'Starts with No,: OK' : 'Must start with No,'}
                      </span>
                    )}
                    {intentLower === 'request' && (
                      <span className={`badge ${prefixValid ? 'badge-success' : 'badge-error'}`}>
                        {prefixValid ? 'Starts with Please: OK' : 'Must start with Please'}
                      </span>
                    )}
                  </div>
                </div>

                <div style={{ display: 'grid', gridTemplateColumns: '1fr 220px', gap: '14px', marginBottom: '12px' }}>
                  <div>
                    <label className="form-label">
                      Reply Text (3–4 words{intentLower === 'rejection' ? ', start with "No,"' : intentLower === 'request' ? ', start with "Please "' : intentLower === 'agreement' ? ', prefer "Yes,"' : ''}, end with {isQuestion ? '?' : '.'}):
                    </label>
                    <input
                      type="text"
                      className="form-input"
                      value={text}
                      onChange={(e) => setText(e.target.value)}
                      style={{ 
                        width: '100%', 
                        fontWeight: 600, 
                        borderColor: wcValid && punctValid && prefixValid ? 'var(--border)' : 'var(--error)' 
                      }}
                    />
                  </div>

                  <div>
                    <label className="form-label">Intent Category (9 available):</label>
                    <select
                      className="form-select"
                      value={intent}
                      onChange={(e) => setIntent(e.target.value)}
                      style={{ width: '100%', fontWeight: 600 }}
                    >
                      {ALLOWED_INTENTS.map((cat) => (
                        <option key={cat} value={cat}>{cat}</option>
                      ))}
                    </select>
                  </div>
                </div>

                {suggestion && (
                  <div style={{ 
                    background: '#f5f3ff', 
                    border: '1px solid #ddd6fe', 
                    borderRadius: '8px', 
                    padding: '12px 14px',
                    marginBottom: '12px',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: '12px'
                  }}>
                    <div>
                      <div style={{ display: 'flex', alignItems: 'center', gap: '6px', fontSize: '12px', color: '#6d28d9', fontWeight: 600 }}>
                        <Sparkles size={14} /> Verified Suggestion:
                      </div>
                      <div style={{ fontWeight: 700, fontSize: '14px', color: '#1e1b4b', marginTop: '2px' }}>
                        "{suggestion.suggested_reply_text}" <span style={{ opacity: 0.6 }}>({suggestion.word_count} words)</span>
                      </div>
                      <div style={{ fontSize: '12px', color: 'var(--text-muted)' }}>
                        Intent: <strong>{suggestion.suggested_intent}</strong> &bull; {suggestion.reasoning}
                      </div>
                    </div>
                    <button 
                      className="btn btn-secondary btn-sm"
                      onClick={() => applySuggestion(num, suggestion)}
                      style={{ borderColor: 'var(--primary)', color: 'var(--primary)', background: 'white', flexShrink: 0 }}
                    >
                      Apply Suggestion
                    </button>
                  </div>
                )}

                {orig?.validation_results && orig.validation_results.length > 0 && (
                  <div style={{ borderTop: '1px solid #f1f5f9', paddingTop: '10px' }}>
                    <div style={{ fontSize: '11px', fontWeight: 700, textTransform: 'uppercase', color: 'var(--text-muted)', marginBottom: '6px' }}>
                      Validation Criteria Breakdown:
                    </div>
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
                      {orig.validation_results.map((vr) => (
                        <span 
                          key={vr.id || vr.rule_id} 
                          className={`badge ${vr.passed ? 'badge-success' : 'badge-error'}`}
                          title={vr.details}
                          style={{ fontSize: '11px', padding: '2px 8px' }}
                        >
                          {vr.passed ? <Check size={10} /> : <XCircle size={10} />}
                          Rule {vr.rule_id}: {vr.rule_name}
                        </span>
                      ))}
                    </div>
                    {orig.validation_results.some(vr => !vr.passed) && (
                      <div style={{ marginTop: '8px', fontSize: '12px', color: 'var(--error-text)', background: '#fef2f2', padding: '8px 10px', borderRadius: '6px' }}>
                        {orig.validation_results.filter(vr => !vr.passed).map(vr => (
                          <div key={vr.id || vr.rule_id}><strong>Rule {vr.rule_id}:</strong> {vr.details}</div>
                        ))}
                      </div>
                    )}
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
