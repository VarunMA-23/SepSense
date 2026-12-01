import { useCallback, useEffect, useState } from 'react';
import { apiUrl } from '../../config/api';
import { demoMode } from '../../data/demoData';
import './DataSources.css';

const dataClassClass = (value) => {
  if (!value) return 'source-unknown';
  return `source-${value.toLowerCase()}`;
};

export const DataSources = () => {
  const [plugins, setPlugins] = useState([]);
  const [statuses, setStatuses] = useState({});
  const [busy, setBusy] = useState(null);
  const [message, setMessage] = useState('');
  const [error, setError] = useState('');
  const [patientCount, setPatientCount] = useState(3);
  const [mimicIds, setMimicIds] = useState('10000032, 10000980');
  const [startTime, setStartTime] = useState('2110-01-01 00:00:00');

  const refresh = useCallback(async () => {
    if (demoMode) return;
    try {
      const listRes = await fetch(apiUrl('/api/data-sources'));
      if (!listRes.ok) {
        setPlugins([]);
        if (listRes.status === 503) {
          setError(
            'Producer service unavailable on port 9001. Start: uvicorn producer_service.main:app --port 9001',
          );
        } else {
          setError(`Backend returned ${listRes.status} for /api/data-sources.`);
        }
        return;
      }
      setError('');
      const { plugins: listed } = await listRes.json();
      setPlugins(listed || []);
      if (!listed?.length) {
        setError(
          'Producer is up but no adapter plugins are registered. Restart the producer service from the repo root.',
        );
        return;
      }
      const next = {};
      for (const p of listed || []) {
        const st = await fetch(apiUrl(`/api/data-sources/${p.plugin_id}/status`));
        if (st.ok) next[p.plugin_id] = await st.json();
      }
      setStatuses(next);
    } catch {
      setPlugins([]);
      setError(
        'Cannot reach backend API (port 8000). Set VITE_API_URL and run: uvicorn backend.api.main:app --port 8000',
      );
    }
  }, []);

  useEffect(() => {
    if (demoMode) return undefined;
    refresh();
    const t = setInterval(refresh, 4000);
    return () => clearInterval(t);
  }, [refresh]);

  const startPlugin = async (pluginId) => {
    if (demoMode) {
      setMessage('Static preview mode — set VITE_DEMO_MODE=false for live data sources.');
      return;
    }
    setBusy(pluginId);
    setError('');
    setMessage('');
    const body =
      pluginId === 'synthetic-generator'
        ? {
            start_time: startTime,
            tick_minutes: 15,
            tick_interval: 2,
            config: { patient_count: Number(patientCount), seed: 42 },
          }
        : {
            start_time: startTime,
            tick_minutes: 15,
            tick_interval: 2,
            config: {
              subject_ids: mimicIds
                .split(/[\s,]+/)
                .filter(Boolean)
                .map((x) => Number(x)),
              start_time: startTime,
            },
          };
    try {
      const res = await fetch(apiUrl(`/api/data-sources/${pluginId}/start`), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(data.detail || `Start failed (${res.status})`);
      }
      setMessage(`Started ${pluginId}. Events are streaming via Kafka.`);
      await refresh();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(null);
    }
  };

  const stopPlugin = async (pluginId) => {
    setBusy(pluginId);
    try {
      await fetch(apiUrl(`/api/data-sources/${pluginId}/stop`), { method: 'POST' });
      setMessage(`Stopped ${pluginId}.`);
      await refresh();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(null);
    }
  };

  if (demoMode) {
    return (
      <section className="data-sources panel" id="data-sources">
        <span className="micro-label">Data sources</span>
        <h2>Adapter plugins</h2>
        <p className="data-sources-note demo-banner">
          <strong>Static preview</strong> — sample data is embedded in the app for offline UI
          review only. It is not a live clinical feed. Set <code>VITE_DEMO_MODE=false</code> and
          start Kafka + producer service to use Synthetic or MIMIC replay adapters.
        </p>
      </section>
    );
  }

  return (
    <section className="data-sources panel" id="data-sources">
      <span className="micro-label">Data sources</span>
      <h2>Adapter plugins</h2>
      <p className="data-sources-note">
        One primary source runs at a time. Synthetic data is clearly simulated and never real PHI.
      </p>

      <div className="ds-config-row">
        <label>
          Simulation start
          <input value={startTime} onChange={(e) => setStartTime(e.target.value)} />
        </label>
        <label>
          Synthetic patient count
          <input
            type="number"
            min={1}
            max={10}
            value={patientCount}
            onChange={(e) => setPatientCount(e.target.value)}
          />
        </label>
        <label>
          MIMIC subject IDs
          <input value={mimicIds} onChange={(e) => setMimicIds(e.target.value)} />
        </label>
      </div>

      {message && <p className="ds-message">{message}</p>}
      {error && <p className="ds-error" role="alert">{error}</p>}

      <ul className="ds-plugin-list">
        {plugins.map((p) => {
          const st = statuses[p.plugin_id] || {};
          const running = st.runtime === 'running';
          return (
            <li key={p.plugin_id} className="ds-plugin-card">
              <div className="ds-plugin-head">
                <h3>{p.name}</h3>
                <span className={`source-badge ${dataClassClass(p.data_class)}`}>
                  {p.data_class}
                </span>
              </div>
              <p>{p.description}</p>
              <dl className="ds-stats">
                <div className="ds-stat-pair">
                  <dt>Connection</dt>
                  <dd>{st.connection || 'unknown'}</dd>
                </div>
                <div className="ds-stat-pair">
                  <dt>Runtime</dt>
                  <dd>{st.runtime || 'stopped'}</dd>
                </div>
                <div className="ds-stat-pair">
                  <dt>Events</dt>
                  <dd>{JSON.stringify(st.totals || {})}</dd>
                </div>
              </dl>
              <div className="ds-actions">
                <button
                  type="button"
                  className="pill-button primary"
                  disabled={busy === p.plugin_id || running}
                  onClick={() => startPlugin(p.plugin_id)}
                >
                  Start
                </button>
                <button
                  type="button"
                  className="pill-button secondary"
                  disabled={busy === p.plugin_id || !running}
                  onClick={() => stopPlugin(p.plugin_id)}
                >
                  Stop
                </button>
              </div>
            </li>
          );
        })}
      </ul>
      {plugins.length === 0 && !error && (
        <p className="ds-error">Loading data source plugins…</p>
      )}
    </section>
  );
};