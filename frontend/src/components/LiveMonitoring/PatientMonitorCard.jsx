import {
  buildVitalSeries,
  formatClinicalTime,
  getLatestRisk,
  isElevatedRisk,
  latestLabByTest,
  parseClinicalTime,
  patientChartEndTime,
  patientLastEventTime,
  patientLastVitalTime,
  resolvePatientLocation,
} from '../../utils/clinicalMonitoring';
import { VitalTrendChart } from './VitalTrendChart';
import { LocationStrip } from './LocationStrip';

const DISPLAY_VITALS = ['heart_rate', 'sbp', 'dbp', 'spo2', 'resp_rate', 'temperature', 'gcs'];
const CHART_KEYS = ['heart_rate', 'map', 'spo2'];
/** Stale relative to latest vital + simulation clock (15 min tick stream). */
const STALE_MS = 20 * 60 * 1000;

function VitalTile({ channel, now }) {
  if (!channel?.latest) {
    return (
      <div className="vital-tile missing">
        <span className="vital-short">{channel?.short || '—'}</span>
        <span className="vital-value">—</span>
        <span className="vital-meta">Not received</span>
      </div>
    );
  }
  const age = now - new Date(channel.latest.time).getTime();
  const stale = STALE_MS > 0 && age > STALE_MS;
  return (
    <div className={`vital-tile ${stale ? 'stale' : ''}`}>
      <span className="vital-short">{channel.short}</span>
      <span className="vital-value">
        {channel.latest.value}
        {channel.latest.unit ? <small>{channel.latest.unit}</small> : null}
      </span>
      <span className="vital-meta">
        {stale ? 'Stale · ' : ''}
        {formatClinicalTime(channel.latest.time)}
      </span>
    </div>
  );
}

export function PatientMonitorCard({
  patient,
  windowMinutes,
  endTime,
  dataClass,
  onSelect,
}) {
  const vitals = buildVitalSeries(patient.chartevents);
  const location = resolvePatientLocation(patient);
  const risk = getLatestRisk(patient.sepsisAlerts);
  const labs = latestLabByTest(patient.labs).slice(0, 4);
  const lastEvt = patientLastEventTime(patient);
  const vitalLatest = patientLastVitalTime(patient);
  const chartEnd =
    patientChartEndTime(patient, endTime) || vitalLatest || patientLastEventTime(patient) || endTime;
  const freshnessAnchor = parseClinicalTime(vitalLatest || chartEnd);
  const clockFallback = parseClinicalTime(endTime || chartEnd);
  const nowMs = Number.isNaN(freshnessAnchor)
    ? (Number.isNaN(clockFallback) ? 0 : clockFallback)
    : freshnessAnchor;

  return (
    <article
      className={`patient-monitor-card ${isElevatedRisk(risk) ? 'risk-elevated' : ''}`}
      onClick={() => onSelect(patient)}
      onKeyDown={(e) => e.key === 'Enter' && onSelect(patient)}
      role="button"
      tabIndex={0}
    >
      <header className="pmc-header">
        <div>
          <h3>
            Patient {patient.patient.subject_id}
            {patient.patient.age != null ? <span> · {patient.patient.age}y</span> : null}
            {patient.patient.gender ? <span> {patient.patient.gender}</span> : null}
          </h3>
          <p className="pmc-sub">
            Last event {formatClinicalTime(lastEvt)}
            {dataClass ? (
              <span className={`provenance-chip ${dataClass.toLowerCase()}`}>{dataClass}</span>
            ) : null}
          </p>
        </div>
        {risk ? (
          <div className={`risk-pill risk-${(risk.riskLevel || 'low').toLowerCase()}`}>
            {(risk.probability * 100).toFixed(0)}%
            <span>{risk.riskLevel}</span>
          </div>
        ) : (
          <div className="risk-pill risk-none">No ML alert</div>
        )}
      </header>

      <LocationStrip location={location} />

      <div className="vital-grid">
        {DISPLAY_VITALS.map((key) => (
          <VitalTile key={key} channel={vitals[key]} now={nowMs} />
        ))}
      </div>

      <div className="vital-charts-row">
        {CHART_KEYS.map((key) => {
          const ch = vitals[key];
          if (!ch?.points?.length) return null;
          return (
            <VitalTrendChart
              key={`${key}-${ch.points.length}-${ch.points[ch.points.length - 1]?.time}`}
              title={ch.short}
              unit={ch.unit}
              points={ch.points}
              windowMinutes={windowMinutes}
              endTime={null}
              height={110}
            />
          );
        })}
      </div>

      {labs.length > 0 ? (
        <div className="lab-strip">
          <span className="lab-strip-label">Latest labs</span>
          <ul>
            {labs.map((lab) => {
              const abnormal = lab.lab?.flag?.toUpperCase() === 'ABNORMAL';
              return (
                <li key={lab.lab?.labevent_id || `${lab.event_time}-${lab.lab?.test_name}`}>
                  <span className={abnormal ? 'lab-abn' : ''}>{lab.lab?.test_name}</span>
                  <span>
                    {lab.lab?.value_numeric} {lab.lab?.unit}
                  </span>
                  <time>{formatClinicalTime(lab.event_time)}</time>
                </li>
              );
            })}
          </ul>
        </div>
      ) : (
        <p className="empty-hint">No laboratory results received yet.</p>
      )}
    </article>
  );
}