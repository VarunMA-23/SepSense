import { useEffect, useMemo, useState } from 'react';
import { getApiUrl } from '../../config/api';
import {
  buildVitalSeries,
  formatClinicalTime,
  getLatestRisk,
  latestLabByTest,
  patientChartEndTime,
  patientLastEventTime,
  resolvePatientLocation,
  VITAL_CHANNELS,
} from '../../utils/clinicalMonitoring';
import { VitalTrendChart } from './VitalTrendChart';
import { LocationStrip } from './LocationStrip';
import WorldModelPanel from '../WorldModel/WorldModelPanel';
import { ClinicalCopilotPanel } from '../Copilot/ClinicalCopilotPanel';
import { useRecommendations } from '../../hooks/useRecommendations';
import '../WorldModel/WorldModelPanel.css';
import '../WorldModel/TrajectoryChart.css';
import '../WorldModel/WorldModelStyles.css';

const WINDOW_OPTIONS = [
  { label: '1h', minutes: 60 },
  { label: '3h', minutes: 180 },
  { label: '6h', minutes: 360 },
  { label: '24h', minutes: 1440 },
];

export function PatientMonitorDetail({ patient, endTime, onClose }) {
  const [chartWindow, setChartWindow] = useState(180);
  const [detailTab, setDetailTab] = useState('monitoring');
  const [encoderFeatureEnabled, setEncoderFeatureEnabled] = useState(false);
  const { getRecommendationForAlert, isConnected: recStreamConnected } = useRecommendations();

  useEffect(() => {
    const api = getApiUrl();
    fetch(`${api}/health`)
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => setEncoderFeatureEnabled(data?.encoder_simulator_enabled === true))
      .catch(() => setEncoderFeatureEnabled(false));
  }, []);

  useEffect(() => {
    if (!encoderFeatureEnabled && detailTab === 'encoder-simulator') {
      setDetailTab('world-model');
    }
  }, [encoderFeatureEnabled, detailTab]);
  const chartEnd =
    patientChartEndTime(patient, endTime) || patientLastEventTime(patient) || endTime;
  const vitals = buildVitalSeries(patient.chartevents);
  const risk = getLatestRisk(patient.sepsisAlerts);
  const location = resolvePatientLocation(patient);
  const labs = latestLabByTest(patient.labs);

  const history = useMemo(() => {
    const items = [];
    patient.admissions?.forEach((e) => {
      items.push({ time: e.event_time, type: 'Admission', detail: e.admission?.location });
    });
    patient.labs?.forEach((e) => {
      items.push({
        time: e.event_time,
        type: 'Lab',
        detail: `${e.lab?.test_name} ${e.lab?.value_numeric}`,
      });
    });
    Object.values(patient.chartevents || {}).forEach((block) => {
      block.values?.forEach((v) => {
        items.push({
          time: v.time,
          type: 'Vitals',
          detail: `${block.label} ${v.value_numeric}`,
        });
      });
    });
    patient.icuStays?.forEach((s) => {
      items.push({ time: s.intime, type: 'ICU', detail: s.careunit });
    });
    patient.sepsisAlerts?.forEach((a) => {
      items.push({
        time: a.event_time,
        type: 'Sepsis alert',
        detail: `${(a.prediction?.sepsis_probability * 100).toFixed(1)}% ${a.prediction?.risk_level}`,
      });
    });
    return items.sort((a, b) => new Date(b.time) - new Date(a.time));
  }, [patient]);

  if (!patient) return null;

  return (
    <div className="pmd-overlay" onClick={onClose} role="presentation">
      <div
        className="pmd-dialog"
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-labelledby="pmd-title"
      >
        <header className="pmd-header">
          <h2 id="pmd-title">Patient {patient.patient.subject_id} — monitoring detail</h2>
          <button type="button" className="pmd-close" onClick={onClose} aria-label="Close">
            ×
          </button>
        </header>

        <div className="pmd-tabs" role="tablist">
          <button
            type="button"
            role="tab"
            className={detailTab === 'monitoring' ? 'active' : ''}
            onClick={() => setDetailTab('monitoring')}
          >
            Live monitoring
          </button>
          <button
            type="button"
            role="tab"
            className={detailTab === 'world-model' ? 'active' : ''}
            onClick={() => setDetailTab('world-model')}
          >
            Encoder Simulator
          </button>
          {encoderFeatureEnabled ? (
            <button
              type="button"
              role="tab"
              className={detailTab === 'encoder-simulator' ? 'active' : ''}
              onClick={() => setDetailTab('encoder-simulator')}
            >
              Encoder Simulator
            </button>
          ) : null}
          <button
            type="button"
            role="tab"
            className={detailTab === 'copilot' ? 'active' : ''}
            onClick={() => setDetailTab('copilot')}
          >
            Clinical Copilot
          </button>
        </div>

        {detailTab === 'world-model' ? (
          <WorldModelPanel
            key={`wm-${patient.patient?.subject_id}`}
            patient={patient}
            defaultEngine="world-model"
            showEncoderToggle={encoderFeatureEnabled}
            headerTitle="Encoder Simulator"
          />
        ) : detailTab === 'encoder-simulator' ? (
          <WorldModelPanel
            key={`enc-${patient.patient?.subject_id}`}
            patient={patient}
            defaultEngine="encoder-simulator"
            showEncoderToggle={encoderFeatureEnabled}
          />
        ) : detailTab === 'copilot' ? (
          <ClinicalCopilotPanel key={patient.patient?.subject_id} patient={patient} />
        ) : (
          <>
        <LocationStrip location={location} />

        {risk ? (
          <div className="pmd-risk">
            Latest model output:{' '}
            <strong>{(risk.probability * 100).toFixed(1)}%</strong> ({risk.riskLevel})
            {risk.sofa != null ? <span> · SOFA {risk.sofa}</span> : null}
            <time> · {formatClinicalTime(risk.time)}</time>
          </div>
        ) : null}

        {risk ? (
          <section className="pmd-rag" aria-label="Clinical recommendations">
            <h3>Guideline recommendations (RAG)</h3>
            {!recStreamConnected ? (
              <p className="empty-hint">
                Recommendation stream offline — enable RAG on the backend and open this panel.
              </p>
            ) : null}
            {(() => {
              const rec = getRecommendationForAlert(patient.patient.subject_id, risk.time);
              if (!rec) {
                return (
                  <p className="empty-hint">
                    No recommendation yet for the latest alert (threshold ≥ 0.5, after ingest +
                    index).
                  </p>
                );
              }
              return (
                <div className="pmd-rag-body">
                  <p>{rec.clinical_rationale}</p>
                  <ul>
                    {rec.immediate_actions?.map((a) => (
                      <li key={`${a.action}-${a.timing}`}>
                        <strong>{a.priority}</strong> {a.action} — {a.timing}
                      </li>
                    ))}
                  </ul>
                  {rec.evidence_sources?.length ? (
                    <p className="pmd-rag-sources">
                      Sources:{' '}
                      {rec.evidence_sources
                        .map((s) => `${s.source_file} p.${s.page_number}`)
                        .join('; ')}
                    </p>
                  ) : null}
                </div>
              );
            })()}
          </section>
        ) : null}

        <div className="pmd-window-picker">
          <span>Trend window</span>
          {WINDOW_OPTIONS.map((opt) => (
            <button
              key={opt.minutes}
              type="button"
              className={chartWindow === opt.minutes ? 'active' : ''}
              onClick={() => setChartWindow(opt.minutes)}
            >
              {opt.label}
            </button>
          ))}
        </div>

        <div className="pmd-charts">
          {VITAL_CHANNELS.filter((ch) => vitals[ch.key]?.points?.length).map((ch) => (
            <VitalTrendChart
              key={ch.key}
              title={ch.short}
              unit={ch.unit}
              points={vitals[ch.key].points}
              windowMinutes={chartWindow}
              endTime={chartEnd}
              height={140}
            />
          ))}
        </div>

        <section className="pmd-labs">
          <h3>Laboratory history</h3>
          {labs.length === 0 ? (
            <p className="empty-hint">No labs received.</p>
          ) : (
            <table>
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Test</th>
                  <th>Value</th>
                  <th>Flag</th>
                </tr>
              </thead>
              <tbody>
                {[...patient.labs]
                  .sort((a, b) => new Date(b.event_time) - new Date(a.event_time))
                  .map((lab) => (
                    <tr key={lab.lab?.labevent_id || `${lab.event_time}-${lab.lab?.test_name}`}>
                      <td>{formatClinicalTime(lab.event_time)}</td>
                      <td>{lab.lab?.test_name}</td>
                      <td>
                        {lab.lab?.value_numeric} {lab.lab?.unit}
                      </td>
                      <td>{lab.lab?.flag || '—'}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
          )}
        </section>

        <section className="pmd-history">
          <h3>Chronological events</h3>
          <ol>
            {history.map((item, idx) => (
              <li key={`${item.time}-${item.type}-${idx}`}>
                <time>{formatClinicalTime(item.time)}</time>
                <strong>{item.type}</strong>
                <span>{item.detail}</span>
              </li>
            ))}
          </ol>
        </section>
          </>
        )}
      </div>
    </div>
  );
}
