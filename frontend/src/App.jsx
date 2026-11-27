import React, { useState, useEffect } from 'react';
import Sidebar from './components/Sidebar';
import Navbar from './components/Navbar';
import Dashboard from './pages/Dashboard';
import ExcelSheetView from './pages/ExcelSheetView';
import UploadDataset from './pages/UploadDataset';
import DatasetOverview from './pages/DatasetOverview';
import ReplyValidation from './pages/ReplyValidation';
import ManualReview from './pages/ManualReview';
import ValidationHistory from './pages/ValidationHistory';
import ExportDataset from './pages/ExportDataset';
import Settings from './pages/Settings';

export default function App() {
  const [currentPage, setCurrentPage] = useState('excel-view');
  const [activeConvId, setActiveConvId] = useState(1);
  const [stats, setStats] = useState(null);
  const [health, setHealth] = useState(null);
  const [datasetsInfo, setDatasetsInfo] = useState(null);

  const fetchStatsAndHealth = async () => {
    try {
      const [statsRes, healthRes, dsRes] = await Promise.all([
        fetch('/api/dashboard/stats'),
        fetch('/api/health'),
        fetch('/api/datasets')
      ]);
      if (statsRes.ok) setStats(await statsRes.json());
      if (healthRes.ok) setHealth(await healthRes.json());
      if (dsRes.ok) setDatasetsInfo(await dsRes.json());
    } catch (err) {
      console.error('Error refreshing platform stats:', err);
    }
  };

  useEffect(() => {
    fetchStatsAndHealth();
  }, []);

  const handleSwitchDataset = async (datasetId) => {
    try {
      const res = await fetch(`/api/datasets/${datasetId}/activate`, { method: 'POST' });
      if (res.ok) {
        setActiveConvId(null);
        await fetchStatsAndHealth();
      }
    } catch (err) {
      console.error('Error switching dataset:', err);
    }
  };

  const handleSelectConversation = (id) => {
    setActiveConvId(id);
    setCurrentPage('review');
  };

  const activeDatasetId = datasetsInfo?.active_dataset_id;

  return (
    <div className="app-container">
      <Sidebar 
        currentPage={currentPage} 
        setCurrentPage={setCurrentPage} 
        stats={stats}
        health={health}
      />
      <div className="main-content">
        <Navbar 
          health={health} 
          stats={stats} 
          datasetsInfo={datasetsInfo}
          onSwitchDataset={handleSwitchDataset}
          onRefresh={fetchStatsAndHealth}
        />
        
        <main>
          {currentPage === 'excel-view' && (
            <ExcelSheetView 
              onSelectConversation={handleSelectConversation}
              setCurrentPage={setCurrentPage}
              onRefreshStats={fetchStatsAndHealth}
              activeDatasetId={activeDatasetId}
            />
          )}

          {currentPage === 'dashboard' && (
            <Dashboard 
              stats={stats} 
              setCurrentPage={setCurrentPage}
            />
          )}

          {currentPage === 'upload' && (
            <UploadDataset 
              onRefreshStats={fetchStatsAndHealth} 
              setCurrentPage={setCurrentPage}
              datasetsInfo={datasetsInfo}
              onSwitchDataset={handleSwitchDataset}
            />
          )}

          {currentPage === 'overview' && (
            <DatasetOverview 
              onSelectConversation={handleSelectConversation}
              setCurrentPage={setCurrentPage}
              activeDatasetId={activeDatasetId}
            />
          )}

          {currentPage === 'validation' && (
            <ReplyValidation 
              onRefreshStats={fetchStatsAndHealth}
              setCurrentPage={setCurrentPage}
              stats={stats}
            />
          )}

          {currentPage === 'review' && (
            <ManualReview 
              activeConvId={activeConvId}
              setActiveConvId={setActiveConvId}
              onRefreshStats={fetchStatsAndHealth}
              activeDatasetId={activeDatasetId}
            />
          )}

          {currentPage === 'history' && (
            <ValidationHistory />
          )}

          {currentPage === 'export' && (
            <ExportDataset stats={stats} datasetsInfo={datasetsInfo} />
          )}

          {currentPage === 'settings' && (
            <Settings onSettingsSaved={fetchStatsAndHealth} />
          )}
        </main>
      </div>
    </div>
  );
}
