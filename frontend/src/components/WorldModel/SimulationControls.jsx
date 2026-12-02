/**
 * SimulationControls
 * Horizon selector, scenario tabs, and Run button.
 */

const HORIZON_OPTIONS = [
  { value: 2,  label: '+8h' },
  { value: 3,  label: '+12h' },
  { value: 6,  label: '+24h' },
  { value: 9,  label: '+36h' },
  { value: 12, label: '+48h' },
];

export function SimulationControls({
  status,
  loading,
  horizonSteps,
  onHorizonChange,
  onRun,
  scenarios = [],
  activeScenario,
  onScenarioChange,
  encoderDeferred = false,
  panelObservationCount = 0,
  readyLabel = 'World Model ready',
  unavailableLabel = 'World Model unavailable',
}) {
  const weightsReady = status?.model_available === true;
  const serverObs = status?.observation_count ?? 0;
  const hasObservations = serverObs > 0 || panelObservationCount > 0;
  const canRun = weightsReady || (encoderDeferred && hasObservations);
  const statusOk = weightsReady || (encoderDeferred && hasObservations);

  return (
    <div className="sc-controls">
      {/* Model availability indicator */}
      <div className="sc-controls__status">
        <span className={`sc-model-dot ${statusOk ? 'sc-model-dot--ok' : 'sc-model-dot--err'}`} />
        <span className="sc-model-label">
          {weightsReady
            ? readyLabel
            : encoderDeferred && hasObservations
              ? (status?.warnings?.some((w) => /loading sepdreamer/i.test(w))
                  ? 'Loading encoder weights (first run, ~1–5 min)…'
                  : 'Encoder loads on first run (allow up to 6 min)')
              : unavailableLabel}
        </span>
        {status?.observation_count != null && (
          <span className="sc-obs-count">
            {status.observation_count} obs in history
          </span>
        )}
      </div>

      {/* Horizon selector */}
      <div className="sc-controls__row">
        <label className="sc-controls__label" htmlFor="wm-horizon">
          Prediction horizon
        </label>
        <div className="sc-horizon-pills">
          {HORIZON_OPTIONS.map((opt) => (
            <button
              key={opt.value}
              className={`sc-horizon-pill ${horizonSteps === opt.value ? 'sc-horizon-pill--active' : ''}`}
              onClick={() => onHorizonChange(opt.value)}
              aria-pressed={horizonSteps === opt.value}
            >
              {opt.label}
            </button>
          ))}
        </div>
      </div>

      {/* Scenario selector (only after a run) */}
      {scenarios.length > 0 && (
        <div className="sc-controls__row">
          <label className="sc-controls__label">View scenario</label>
          <div className="sc-scenario-tabs">
            {scenarios.map((name) => (
              <button
                key={name}
                className={`sc-scenario-tab ${activeScenario === name ? 'sc-scenario-tab--active' : ''}`}
                onClick={() => onScenarioChange(name)}
              >
                {name}
              </button>
            ))}
          </div>
        </div>
      )}

      {/* Run button */}
      <button
        className="sc-run-btn"
        onClick={onRun}
        disabled={loading || !canRun}
        aria-busy={loading}
      >
        {loading ? 'Simulating…' : 'Run simulation'}
      </button>
    </div>
  );
}
