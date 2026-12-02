/**
 * WorldModelPanel – Clinical World Model integration panel
 *
 * Displays:
 *   A. Scenario outcome probabilities (table)
 *   B. Counterfactual Scenario Comparison
 *   C. Future Deterioration Signals
 *   D. Model Confidence / Data Quality
 *   E. Simulation Controls
 *
 * All outputs are labelled as SIMULATED PREDICTIONS.
 * No predicted values are mixed into the actual patient timeline.
 */

import { useState, useEffect, useCallback } from 'react';
import { VITAL_CHANNELS } from '../../utils/clinicalMonitoring';
import { useWorldModel } from '../../hooks/useWorldModel';
import { DeteriorationSignals } from './DeteriorationSignals';
import { ScenarioComparison } from './ScenarioComparison';
import { ScenarioProbabilityTable } from './ScenarioProbabilityTable';
import { SimulationControls } from './SimulationControls';
import { SimulationOrchestrator } from './SimulationOrchestrator';
import './WorldModelPanel.css';

/** Pause before pipeline animation so Run feels deliberate. */
const PRE_RUN_DELAY_MS = 2_500;

/**
 * Build observation history from a patient's chartevents and labs.
 * Maps SepSense data into ClinicalObservation schema.
 */
function buildObservationHistory(patient) {
  if (!patient) return [];

  // Collect time-stamped observations from chartevents
  const obsByTime = new Map();

  // Process chartevents (vitals)
  const LABEL_MAP = {
    'heart rate':                              'heart_rate',
    'respiratory rate':                        'resp_rate',
    'o2 saturation pulseoxymetry':             'spo2',
    'o2 saturation':                           'spo2',
    'temperature fahrenheit':                  'temperature',
    'temperature celsius':                     'temperature',
    'non invasive blood pressure systolic':    'sbp',
    'arterial blood pressure systolic':        'sbp',
    'non invasive blood pressure diastolic':   'dbp',
    'arterial blood pressure diastolic':       'dbp',
    'non invasive blood pressure mean':        'map',
    'arterial blood pressure mean':            'map',
    'gcs total':                               'gcs_total',
    'glascow coma scale total':                'gcs_total',
  };

  const itemIdToKey = new Map();
  VITAL_CHANNELS.forEach((ch) => {
    ch.itemIds.forEach((id) => itemIdToKey.set(Number(id), ch.key));
  });

  Object.entries(patient.chartevents || {}).forEach(([itemid, ce]) => {
    const featureName =
      itemIdToKey.get(Number(itemid))
      || LABEL_MAP[(ce.label || '').toLowerCase()];
    if (!featureName) return;
    (ce.values || []).forEach(({ time, value_numeric }) => {
      if (value_numeric == null || !time) return;
      const obs = obsByTime.get(time) || { timestamp: time };
      let val = value_numeric;
      if (featureName === 'temperature' && (ce.label || '').toLowerCase().includes('fahrenheit')) {
        val = ((val - 32) * 5) / 9;
      }
      obs[featureName] = val;
      obsByTime.set(time, obs);
    });
  });

  // Process labs
  const LAB_MAP = {
    'creatinine':     'creatinine',
    'lactate':        'lactate',
    'platelet count': 'platelets',
    'platelets':      'platelets',
    'bilirubin, total': 'bilirubin',
    'pco2':           'paco2',
  };

  (patient.labs || []).forEach((lab) => {
    const featureName = LAB_MAP[(lab.lab?.test_name || '').toLowerCase()];
    if (!featureName) return;
    const time = lab.event_time;
    if (!time || lab.lab?.value_numeric == null) return;
    const obs = obsByTime.get(time) || { timestamp: time };
    obs[featureName] = lab.lab.value_numeric;
    obsByTime.set(time, obs);
  });

  return Array.from(obsByTime.values())
    .sort((a, b) => new Date(a.timestamp) - new Date(b.timestamp))
    .slice(-12);  // last 12 steps (48h equivalent)
}

function buildStaticFeatures(patient) {
  const ctx = patient?.admissions?.[patient.admissions.length - 1]?.clinical_context
    || patient?.labs?.[0]?.clinical_context
    || null;
  return {
    age:    patient?.patient?.age ?? ctx?.age ?? null,
    gender: patient?.patient?.gender ?? ctx?.gender ?? null,
    charlson_comorbidity_index: null,
  };
}

// ============================================================
// Main component
// ============================================================

export default function WorldModelPanel({
  patient,
  onClose,
  defaultEngine = 'world-model',
  showEncoderToggle = false,
  headerTitle = null,
}) {
  const patientId = patient?.patient?.subject_id;
  const [engine, setEngine] = useState(defaultEngine);

  const {
    status, simulation, loading, error,
    fetchStatus, runSimulation,
  } = useWorldModel(patientId, engine);

  const [horizonSteps, setHorizonSteps]   = useState(6);
  const [activeScenario, setActiveScenario] = useState('baseline');
  const [localMessage, setLocalMessage]   = useState('');
  const [pipelineBusy, setPipelineBusy] = useState(false);
  const [preparingPipeline, setPreparingPipeline] = useState(false);
  const [showOrchestrator, setShowOrchestrator] = useState(false);
  const [apiComplete, setApiComplete] = useState(false);
  const hasRun = Boolean(simulation?.trajectories?.length);
  const resultsVisible = hasRun && !loading && !pipelineBusy;

  useEffect(() => {
    if (!patientId) return undefined;
    fetchStatus();
    const t = setInterval(fetchStatus, 5000);
    return () => clearInterval(t);
  }, [patientId, fetchStatus]);

  const handleRunSimulation = useCallback(async () => {
    setLocalMessage('');
    const obsHistory  = buildObservationHistory(patient);
    const staticFeats = buildStaticFeatures(patient);
    const serverObs = status?.observation_count ?? 0;
    const observationHistory =
      serverObs > 0 ? [] : obsHistory;

    if (!obsHistory.length && serverObs === 0) {
      setLocalMessage(
        'No vitals or labs for this patient yet. Start a data source (e.g. Synthetic Generator), '
        + 'wait until vitals appear on the live monitor, then run again.'
      );
      return;
    }

    setPipelineBusy(true);
    setPreparingPipeline(true);
    setShowOrchestrator(false);
    setApiComplete(false);

    const apiPromise = runSimulation({
      observationHistory,
      staticFeatures: staticFeats,
      horizonSteps,
    });

    await new Promise((resolve) => {
      setTimeout(resolve, PRE_RUN_DELAY_MS);
    });

    setPreparingPipeline(false);
    setShowOrchestrator(true);

    const result = await apiPromise;

    if (!result?.trajectories?.length) {
      setPipelineBusy(false);
      setShowOrchestrator(false);
      setPreparingPipeline(false);
      setApiComplete(false);
      if (result === undefined) {
        return;
      }
      setLocalMessage('Simulation finished but returned no trajectories.');
      return;
    }

    setApiComplete(true);
  }, [patient, horizonSteps, runSimulation, status?.observation_count]);

  const handleOrchestratorFinished = useCallback(() => {
    setPipelineBusy(false);
    setShowOrchestrator(false);
    setApiComplete(false);
  }, []);

  // -------------------------------------------------------------------------
  // Derived data
  // -------------------------------------------------------------------------
  const trajectories = simulation?.trajectories || [];
  const activeTrajectory = trajectories.find(
    (t) => t.scenario?.name === activeScenario
  ) || trajectories[0];

  const comparisons = simulation?.comparisons || [];
  const signals = activeTrajectory?.deterioration_signals || [];
  // -------------------------------------------------------------------------
  // Render
  // -------------------------------------------------------------------------
  if (!patientId) return null;

  return (
    <div className="wm-panel" role="region" aria-label="Patient Future Intelligence">
      {/* Header */}
      <div className="wm-panel__header">
        <div className="wm-panel__title-row">
          <h3 className="wm-panel__title">
            {headerTitle
              || (engine === 'encoder-simulator'
                ? 'Encoder Simulator (SepDreamer AFI + RSSM)'
                : 'Patient Future Intelligence (GRU World Model)')}
            <span className="wm-simulation-badge">SIMULATED PREDICTIONS</span>
          </h3>
          <div style={{ display: 'flex', gap: '6px', alignItems: 'center' }}>
            {showEncoderToggle ? (
              <>
                <button
                  type="button"
                  className={`wm-btn ${engine === 'world-model' ? 'wm-btn--primary' : ''}`}
                  onClick={() => setEngine('world-model')}
                >
                  GRU World Model
                </button>
                <button
                  type="button"
                  className={`wm-btn ${engine === 'encoder-simulator' ? 'wm-btn--primary' : ''}`}
                  onClick={() => setEngine('encoder-simulator')}
                >
                  Encoder Simulator
                </button>
              </>
            ) : null}
            {onClose && (
              <button className="wm-panel__close" onClick={onClose} aria-label="Close">
                ×
              </button>
            )}
          </div>
        </div>
        <p className="wm-panel__disclaimer">
          ⚠ All outputs below are model-generated simulations, not clinical measurements.
          Never use these predictions as the sole basis for treatment decisions.
        </p>
      </div>

      {status && (
        <div className="wm-stream-stats" aria-label="Live World Model ingestion">
          <div>
            <strong>Model</strong>
            <span>
              {status.model_available
                ? 'Available'
                : engine === 'encoder-simulator'
                  ? 'Loads on first run'
                  : 'Unavailable'}
            </span>
          </div>
          <div>
            <strong>Observations received</strong>
            <span>{status.observation_count ?? 0}</span>
          </div>
          <div>
            <strong>Last observation</strong>
            <span>{status.last_observation_at || '—'}</span>
          </div>
          <div>
            <strong>Last prediction</strong>
            <span>{status.last_prediction_at || '—'}</span>
          </div>
          {status.data_class && (
            <div>
              <strong>Provenance</strong>
              <span className={`provenance-chip ${status.data_class.toLowerCase()}`}>
                {status.data_class}
              </span>
            </div>
          )}
        </div>
      )}

      {/* Live update indicator */}

      {/* Controls */}
      <SimulationControls
        status={status}
        loading={loading || pipelineBusy}
        horizonSteps={horizonSteps}
        onHorizonChange={setHorizonSteps}
        onRun={handleRunSimulation}
        scenarios={trajectories.map((t) => t.scenario?.name)}
        activeScenario={activeScenario}
        onScenarioChange={setActiveScenario}
        encoderDeferred={engine === 'encoder-simulator'}
        panelObservationCount={buildObservationHistory(patient).length}
        readyLabel={headerTitle ? 'Simulator ready' : 'World Model ready'}
        unavailableLabel={headerTitle ? 'Simulator unavailable' : 'World Model unavailable'}
      />

      {/* Error */}
      {localMessage && (
        <div className="wm-error wm-hint" role="status">
          {localMessage}
        </div>
      )}

      {error && (
        <div className="wm-error" role="alert">
          <strong>Error:</strong> {error}
        </div>
      )}

      {preparingPipeline && pipelineBusy && (
        <div className="wm-loading" aria-live="polite">
          Preparing simulation…
        </div>
      )}

      {showOrchestrator && pipelineBusy && (
        <SimulationOrchestrator
          running={showOrchestrator}
          apiComplete={apiComplete}
          onFinished={handleOrchestratorFinished}
          engine={engine}
        />
      )}

      {/* Safety warnings */}
      {simulation?.safety_warnings?.length > 0 && (
        <div className="wm-safety-warnings">
          {simulation.safety_warnings.map((w, i) => (
            <div key={i} className="wm-safety-warning">{w}</div>
          ))}
        </div>
      )}

      {/* Scenario probabilities (replaces trajectory charts) */}
      {resultsVisible && trajectories.length > 0 && (
        <section className="wm-section">
          <h4 className="wm-section__title">Scenario outcome probabilities</h4>
          <ScenarioProbabilityTable
            trajectories={trajectories}
            activeScenario={activeScenario}
          />
        </section>
      )}

      {/* Scenario Comparison */}
      {resultsVisible && comparisons.length > 0 && (
        <section className="wm-section">
          <h4 className="wm-section__title">Scenario Comparison vs Baseline</h4>
          <ScenarioComparison comparisons={comparisons} />
        </section>
      )}

      {/* Deterioration Signals */}
      {resultsVisible && signals.length > 0 && (
        <section className="wm-section">
          <h4 className="wm-section__title">Predicted Deterioration Signals</h4>
          <DeteriorationSignals signals={signals} />
        </section>
      )}

      {/* Outcome prediction */}
      {resultsVisible && activeTrajectory?.predicted_outcome && (
        <section className="wm-section wm-outcome">
          <h4 className="wm-section__title">Predicted 90-day Outcome</h4>
          <div className={`wm-outcome__badge wm-outcome--${activeTrajectory.predicted_outcome}`}>
            {activeTrajectory.predicted_outcome === 'death'
              ? `Elevated mortality risk (${(activeTrajectory.predicted_mortality_probability * 100).toFixed(1)}%)`
              : `Survival likely (${((1 - activeTrajectory.predicted_mortality_probability) * 100).toFixed(1)}%)`
            }
          </div>
          <p className="wm-outcome__caveat">
            90-day mortality prediction from the World Model.
            This is a research-grade estimate, not a clinical prognosis.
          </p>
        </section>
      )}

      {/* Empty state */}
      {!hasRun && !loading && !pipelineBusy && !error && !localMessage && (
        <div className="wm-empty">
          <p>Run a simulation to see scenario outcome probabilities for this patient.</p>
          <p className="wm-empty__sub">
            Requires at least one vital or lab on this patient (from live streams or ingested
            on the backend). Observations in panel:{' '}
            {buildObservationHistory(patient).length}
            {status?.observation_count != null
              ? ` · server history: ${status.observation_count}`
              : ''}
            .
          </p>
        </div>
      )}

    </div>
  );
}
