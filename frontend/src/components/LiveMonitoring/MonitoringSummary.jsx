import { useEffect, useState } from 'react';
import { apiUrl } from '../../config/api';
import { demoMode } from '../../data/demoData';
import { getLatestRisk, isElevatedRisk, patientLastEventTime, formatClinicalTime } from '../../utils/clinicalMonitoring';

const STREAM_LABELS = {
  admissions: 'Admissions',
  labs: 'Labs',
  icu: 'ICU',
  vitals: 'Vitals',
  sepsisAlerts: 'Alerts',
};

export function MonitoringSummary({
  patients,
  connectionStatus,
  clinicalEventFeed,
  simulationTime,
}) {
  const [activeSource, setActiveSource] = useState('—');

  useEffect(() => {
    if (demoMode) {
      setActiveSource('Demo (static)');
      return undefined;
    }
    let active = true;
    const load = async () => {
      try {
        const res = await fetch(apiUrl('/api/data-sources'));
        if (!res.ok || !active) return;
        const { plugins } = await res.json();
        for (const p of plugins || []) {
          const st = await fetch(apiUrl(`/api/data-sources/${p.plugin_id}/status`));
          if (!st.ok) continue;
          const status = await st.json();
          if (status.runtime === 'running') {
            setActiveSource(`${status.name} (${status.data_class})`);
            return;
          }
        }
        setActiveSource('No active producer');
      } catch {
        if (active) setActiveSource('Producer unreachable');
      }
    };
    load();
    const t = setInterval(load, 5000);
    return () => {
      active = false;
      clearInterval(t);
    };
  }, []);

  const elevated = patients.filter((p) => isElevatedRisk(getLatestRisk(p.sepsisAlerts))).length;
  const icuCount = patients.filter((p) => (p.icuStays || []).length > 0).length;
  const latestFeed = clinicalEventFeed[0];
  const streamsOk = Object.values(connectionStatus).filter((s) => s === 'connected').length;
  const streamTotal = Object.keys(connectionStatus).length;

  const dataClasses = [...new Set(patients.map((p) => p.dataClass).filter(Boolean))];
  const isSynthetic = dataClasses.includes('SYNTHETIC');
  const producerStopped =
    !demoMode
    && (activeSource === 'No active producer'
      || activeSource === 'Producer unreachable'
      || activeSource === '—');

  let latestPatientEvent = null;
  patients.forEach((p) => {
    const t = patientLastEventTime(p);
    if (!t) return;
    if (!latestPatientEvent || new Date(t) > new Date(latestPatientEvent)) latestPatientEvent = t;
  });

  return (
    <div className="monitoring-summary">
      {producerStopped ? (
        <div className="simulated-banner lm-stream-warning" role="alert">
          <strong>Vital streams paused</strong>
          <span>
            Charts only move when a data source is running. In Controls → start{' '}
            <strong>Synthetic Patient Generator</strong> (or MIMIC replay) and keep the backend on port 8000.
          </span>
        </div>
      ) : null}
      {isSynthetic ? (
        <div className="simulated-banner" role="status">
          <strong>Simulated clinical data</strong>
          <span>Readings are not real patient observations.</span>
          {simulationTime ? <span>Simulation clock: {formatClinicalTime(simulationTime)}</span> : null}
          <span>Wall clock: {formatClinicalTime(new Date().toISOString())}</span>
        </div>
      ) : null}
      <div className="summary-grid">
        <SummaryStat label="Active patients" value={patients.length} />
        <SummaryStat
          label="Latest pipeline event"
          value={latestFeed ? formatClinicalTime(latestFeed.eventTime) : '—'}
          hint={latestFeed?.summary}
        />
        <SummaryStat
          label="Latest patient event"
          value={latestPatientEvent ? formatClinicalTime(latestPatientEvent) : '—'}
        />
        <SummaryStat label="Elevated model risk" value={elevated} accent />
        <SummaryStat label="ICU patients" value={icuCount} />
        <SummaryStat label="Active data source" value={activeSource} compact />
        <SummaryStat
          label="SSE streams"
          value={`${streamsOk}/${streamTotal} connected`}
          hint={Object.entries(connectionStatus)
            .map(([k, v]) => `${STREAM_LABELS[k] || k}: ${v}`)
            .join(' · ')}
        />
      </div>
    </div>
  );
}

function SummaryStat({ label, value, hint, accent, compact }) {
  return (
    <div className={`summary-stat ${accent ? 'accent' : ''} ${compact ? 'compact' : ''}`}>
      <span className="summary-label">{label}</span>
      <span className="summary-value">{value}</span>
      {hint ? <span className="summary-hint">{hint}</span> : null}
    </div>
  );
}