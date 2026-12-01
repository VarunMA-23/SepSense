import { useMemo, useState } from 'react';
import { formatClinicalTime } from '../../utils/clinicalMonitoring';

const TYPE_LABELS = {
  admission: 'Admission',
  lab: 'Lab',
  vitals: 'Vitals',
  icu: 'ICU',
  sepsis_alert: 'Sepsis alert',
};

export function ClinicalEventFeed({ events = [], patients = [] }) {
  const [patientFilter, setPatientFilter] = useState('all');
  const [typeFilter, setTypeFilter] = useState('all');

  const patientIds = useMemo(
    () => [...new Set(patients.map((p) => p.patient.subject_id))].sort(),
    [patients]
  );

  const filtered = useMemo(() => {
    return events.filter((e) => {
      if (patientFilter !== 'all' && e.patientId !== patientFilter) return false;
      if (typeFilter !== 'all' && e.type !== typeFilter) return false;
      return true;
    });
  }, [events, patientFilter, typeFilter]);

  return (
    <section className="clinical-event-feed" aria-label="Clinical event feed">
      <header className="cef-header">
        <h3>Clinical event feed</h3>
        <div className="cef-filters">
          <label>
            Patient
            <select value={patientFilter} onChange={(e) => setPatientFilter(e.target.value)}>
              <option value="all">All</option>
              {patientIds.map((id) => (
                <option key={id} value={id}>
                  {id}
                </option>
              ))}
            </select>
          </label>
          <label>
            Type
            <select value={typeFilter} onChange={(e) => setTypeFilter(e.target.value)}>
              <option value="all">All</option>
              {Object.entries(TYPE_LABELS).map(([k, label]) => (
                <option key={k} value={k}>
                  {label}
                </option>
              ))}
            </select>
          </label>
        </div>
      </header>
      <ol className="cef-list">
        {filtered.length === 0 ? (
          <li className="cef-empty">Waiting for streaming events…</li>
        ) : (
          filtered.map((e) => (
            <li key={e.id} className={`cef-item type-${e.type}`}>
              <time>{formatClinicalTime(e.eventTime)}</time>
              <span className="cef-type">{TYPE_LABELS[e.type] || e.type}</span>
              <span className="cef-patient">{e.patientId || '—'}</span>
              <span className="cef-summary">{e.summary}</span>
              {e.dataClass ? (
                <span className={`provenance-chip ${e.dataClass.toLowerCase()}`}>
                  {e.dataClass}
                </span>
              ) : null}
              {e.pluginId ? <span className="cef-plugin">{e.pluginId}</span> : null}
            </li>
          ))
        )}
      </ol>
    </section>
  );
}