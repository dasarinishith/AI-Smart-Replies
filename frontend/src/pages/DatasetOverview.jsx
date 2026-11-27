import React, { useState, useEffect } from 'react';
import { Search, Filter, CheckCircle2, XCircle, Clock, Edit2, ArrowRight } from 'lucide-react';

export default function DatasetOverview({ onSelectConversation, setCurrentPage, activeDatasetId }) {
  const [conversations, setConversations] = useState([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [statusFilter, setStatusFilter] = useState('all');
  const [search, setSearch] = useState('');
  const [loading, setLoading] = useState(false);

  const fetchConversations = async () => {
    setLoading(true);
    try {
      const q = new URLSearchParams({
        page: page.toString(),
        limit: '15',
        status: statusFilter,
        search: search
      });
      const res = await fetch(`/api/conversations?${q}`);
      const data = await res.json();
      setConversations(data.items || []);
      setTotal(data.total || 0);
    } catch (err) {
      console.error('Error fetching conversations:', err);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchConversations();
  }, [page, statusFilter, activeDatasetId]);

  const handleSearchSubmit = (e) => {
    e.preventDefault();
    setPage(1);
    fetchConversations();
  };

  return (
    <div className="page-container">
      <div className="page-header">
        <div>
          <h1 className="page-title">Dataset Overview</h1>
          <p className="page-description">Browse and filter all conversations and replies from the Smart Replies sheet.</p>
        </div>
      </div>

      {/* Filters & Search */}
      <div className="card" style={{ marginBottom: '20px', padding: '16px' }}>
        <div style={{ display: 'flex', gap: '16px', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap' }}>
          <form onSubmit={handleSearchSubmit} style={{ display: 'flex', gap: '8px', flex: 1, minWidth: '280px' }}>
            <input
              type="text"
              className="form-input"
              placeholder="Search conversations by keywords or speakers..."
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              style={{ flex: 1 }}
            />
            <button type="submit" className="btn btn-secondary">
              <Search size={16} /> Search
            </button>
          </form>

          <div style={{ display: 'flex', alignItems: 'center', gap: '8px' }}>
            <Filter size={16} color="var(--text-muted)" />
            <span style={{ fontSize: '13px', fontWeight: 600 }}>Status:</span>
            <select
              className="form-select"
              value={statusFilter}
              onChange={(e) => { setStatusFilter(e.target.value); setPage(1); }}
            >
              <option value="all">All ({total})</option>
              <option value="pending">Pending</option>
              <option value="valid">Valid</option>
              <option value="invalid">Invalid</option>
              <option value="approved">Approved</option>
            </select>
          </div>
        </div>
      </div>

      {/* Table */}
      <div className="table-container">
        <table className="custom-table">
          <thead>
            <tr>
              <th style={{ width: '60px' }}>Row</th>
              <th style={{ width: '40%' }}>Original Conversation (Read-Only)</th>
              <th>3 Suggested Replies & Intents</th>
              <th style={{ width: '100px' }}>Status</th>
              <th style={{ width: '90px' }}>Action</th>
            </tr>
          </thead>
          <tbody>
            {loading ? (
              <tr>
                <td colSpan={5} style={{ textAlign: 'center', padding: '40px', color: 'var(--text-muted)' }}>
                  Loading conversations...
                </td>
              </tr>
            ) : conversations.length === 0 ? (
              <tr>
                <td colSpan={5} style={{ textAlign: 'center', padding: '40px', color: 'var(--text-muted)' }}>
                  No conversations match the current criteria.
                </td>
              </tr>
            ) : (
              conversations.map((conv) => (
                <tr key={conv.id}>
                  <td style={{ fontWeight: 700, color: 'var(--primary)' }}>
                    #{conv.row_index}
                  </td>
                  <td>
                    <div style={{ 
                      fontSize: '13px', 
                      whiteSpace: 'pre-line', 
                      maxHeight: '110px', 
                      overflowY: 'hidden',
                      textOverflow: 'ellipsis',
                      color: '#334155',
                      lineHeight: 1.45,
                      background: '#f8fafc',
                      padding: '8px 10px',
                      borderRadius: '6px',
                      border: '1px solid #f1f5f9'
                    }}>
                      {conv.original_chat
                        ? (conv.original_chat.length > 180 ? `${conv.original_chat.slice(0, 180)}...` : conv.original_chat)
                        : ''}
                    </div>
                  </td>
                  <td>
                    <div style={{ display: 'flex', flexDirection: 'column', gap: '6px' }}>
                      {conv.replies.map((r, i) => (
                        <div key={r.id} style={{ fontSize: '12px', display: 'flex', alignItems: 'center', gap: '8px' }}>
                          <span style={{ fontWeight: 700, color: 'var(--primary)' }}>{i + 1}.</span>
                          <span style={{ fontWeight: 500 }}>"{r.current_reply_text}"</span>
                          <span className="badge badge-purple" style={{ fontSize: '10px', padding: '1px 6px' }}>
                            {r.current_intent}
                          </span>
                        </div>
                      ))}
                    </div>
                  </td>
                  <td>
                    {conv.status === 'valid' && <span className="badge badge-success"><CheckCircle2 size={12} /> Valid</span>}
                    {conv.status === 'invalid' && <span className="badge badge-error"><XCircle size={12} /> Invalid</span>}
                    {conv.status === 'pending' && <span className="badge badge-warning"><Clock size={12} /> Pending</span>}
                    {conv.status === 'approved' && <span className="badge badge-success" style={{ background: '#dcfce7' }}>Approved</span>}
                  </td>
                  <td>
                    <button 
                      className="btn btn-secondary btn-sm"
                      onClick={() => {
                        onSelectConversation(conv.id);
                        setCurrentPage('review');
                      }}
                    >
                      <Edit2 size={12} /> Review
                    </button>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {/* Pagination */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginTop: '16px' }}>
        <span style={{ fontSize: '13px', color: 'var(--text-muted)' }}>
          Showing page {page} of {Math.max(1, Math.ceil(total / 15))} ({total} total conversations)
        </span>
        <div style={{ display: 'flex', gap: '8px' }}>
          <button 
            className="btn btn-secondary btn-sm" 
            onClick={() => setPage((p) => Math.max(1, p - 1))}
            disabled={page === 1}
          >
            Previous
          </button>
          <button 
            className="btn btn-secondary btn-sm" 
            onClick={() => setPage((p) => p + 1)}
            disabled={page * 15 >= total}
          >
            Next
          </button>
        </div>
      </div>
    </div>
  );
}
