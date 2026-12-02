/**
 * ScenarioProbabilityTable — 90-day outcome probabilities per counterfactual scenario.
 */

const SCENARIO_ORDER = ['baseline', 'fluids_only', 'vasopressors_only', 'combined'];

const SCENARIO_LABELS = {
  baseline: 'Baseline',
  fluids_only: 'Fluids only',
  vasopressors_only: 'Vasopressors only',
  combined: 'Combined',
};

function pct(value) {
  if (value == null || Number.isNaN(value)) return '—';
  return `${(value * 100).toFixed(1)}%`;
}

function orderTrajectories(trajectories) {
  if (!trajectories?.length) return [];
  const byName = new Map(
    trajectories.map((t) => [t.scenario?.name, t]),
  );
  const ordered = SCENARIO_ORDER.map((name) => byName.get(name)).filter(Boolean);
  const rest = trajectories.filter(
    (t) => !SCENARIO_ORDER.includes(t.scenario?.name),
  );
  return [...ordered, ...rest];
}

export function ScenarioProbabilityTable({ trajectories, activeScenario }) {
  const rows = orderTrajectories(trajectories);
  if (!rows.length) return null;

  return (
    <div className="sc-wrap">
      <table className="sc-table sp-table">
        <thead>
          <tr>
            <th>Scenario</th>
            <th>90-day mortality (simulated)</th>
            <th>90-day survival (simulated)</th>
            <th>Predicted outcome</th>
            <th>Deterioration risk</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((traj) => {
            const name = traj.scenario?.name;
            const mort = traj.predicted_mortality_probability;
            const survival =
              mort != null ? Math.max(0, Math.min(1, 1 - mort)) : null;
            const isActive = name === activeScenario;
            return (
              <tr
                key={name || traj.simulation_id}
                className={isActive ? 'sp-table__row--active' : undefined}
              >
                <td>
                  <strong>{SCENARIO_LABELS[name] || name || '—'}</strong>
                  {isActive ? (
                    <span className="sp-table__active-tag">viewing</span>
                  ) : null}
                </td>
                <td>{pct(mort)}</td>
                <td>{pct(survival)}</td>
                <td className="sp-table__outcome">
                  {traj.predicted_outcome === 'death'
                    ? 'Elevated mortality risk'
                    : traj.predicted_outcome === 'release'
                      ? 'Survival likely'
                      : '—'}
                </td>
                <td>
                  <span className={`sp-risk sp-risk--${(traj.overall_deterioration_risk || 'LOW').toLowerCase()}`}>
                    {traj.overall_deterioration_risk || '—'}
                  </span>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      <p className="sc-caveat">
        Probabilities come from the World Model outcome head (simulated, not observed).
        Compare scenarios using the table below.
      </p>
    </div>
  );
}
