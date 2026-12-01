import { useMemo, useState } from 'react';
import { useSimulationClock } from '../../hooks/useSimulationClock';
import { patientLastEventTime, resolveChartEndTime } from '../../utils/clinicalMonitoring';
import { MonitoringSummary } from './MonitoringSummary';
import { PatientMonitorCard } from './PatientMonitorCard';
import { ClinicalEventFeed } from './ClinicalEventFeed';
import { PatientMonitorDetail } from './PatientMonitorDetail';
import './LiveMonitoring.css';

const WINDOW_OPTIONS = [
  { label: '1h', minutes: 60 },
  { label: '3h', minutes: 180 },
  { label: '6h', minutes: 360 },
];

export function LiveMonitoringDashboard({
  patients,
  connectionStatus,
  clinicalEventFeed,
}) {
  const { currentTime } = useSimulationClock();
  const [windowMinutes, setWindowMinutes] = useState(180);
  const [selectedPatientId, setSelectedPatientId] = useState(null);

  const chartEndTime = useMemo(() => {
    if (!patients.length) return currentTime || null;
    let latest = null;
    patients.forEach((p) => {
      const t = patientLastEventTime(p);
      if (t && (!latest || new Date(t) > new Date(latest))) latest = t;
    });
    return resolveChartEndTime(currentTime, latest) || latest || currentTime;
  }, [patients, currentTime]);

  const selectedPatient = useMemo(() => {
    if (!selectedPatientId) return null;
    return (
      patients.find((p) => String(p.patient.subject_id) === String(selectedPatientId)) || null
    );
  }, [patients, selectedPatientId]);

  return (
    <div className="live-monitoring">
      <MonitoringSummary
        patients={patients}
        connectionStatus={connectionStatus}
        clinicalEventFeed={clinicalEventFeed}
        simulationTime={currentTime}
      />

      <div className="lm-controls">
        <div className="lm-window-label">
          <span>Chart time window</span>
          {WINDOW_OPTIONS.map((opt) => (
            <button
              key={opt.minutes}
              type="button"
              className={windowMinutes === opt.minutes ? 'active' : ''}
              onClick={() => setWindowMinutes(opt.minutes)}
            >
              {opt.label}
            </button>
          ))}
        </div>
      </div>

      <div className="lm-layout">
        <div className="lm-panels">
          {patients.length === 0 ? (
            <p className="lm-empty">
              No patients in monitor. Start a data source or wait for admissions on the SSE streams.
            </p>
          ) : (
            patients.map((patient) => (
              <PatientMonitorCard
                key={patient.patient.subject_id}
                patient={patient}
                windowMinutes={windowMinutes}
                endTime={chartEndTime}
                dataClass={patient.dataClass}
                onSelect={(p) => setSelectedPatientId(p.patient.subject_id)}
              />
            ))
          )}
        </div>

        <ClinicalEventFeed events={clinicalEventFeed} patients={patients} />
      </div>

      {selectedPatient ? (
        <PatientMonitorDetail
          patient={selectedPatient}
          endTime={chartEndTime}
          onClose={() => setSelectedPatientId(null)}
        />
      ) : null}
    </div>
  );
}