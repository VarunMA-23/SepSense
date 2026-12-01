/**
 * ScenarioComparison
 * Table showing delta metrics for each scenario vs baseline.
 */

const RELATIVE_ICONS = {
  better:  '↑',
  worse:   '↓',
  similar: '→',
};

function Delta({ value, invert = false }) {
  if (value == null) return <span className="sc-na">—</span>;
  const positive = invert ? value < 0 : value > 0;
  const cls = Math.abs(value) < 0.01
    ? 'sc-delta--neutral'
    : positive ? 'sc-delta--better' : 'sc-delta--worse';
  return (
    <span className={`sc-delta ${cls}`}>
      {value > 0 ? '+' : ''}{value.toFixed(3)}
    </span>
  );
}

export function ScenarioComparison({ comparisons }) {
  if (!comparisons?.length) return null;

  return (
    <div className="sc-wrap">
      <table className="sc-table">
        <thead>
          <tr>
            <th>Scenario</th>
            <th>ΔMAP (mmHg)</th>
            <th>ΔHeart Rate</th>
            <th>ΔLactate</th>
            <th>ΔMortality Prob</th>
            <th>Overall</th>
          </tr>
        </thead>
        <tbody>
          {comparisons.map((cmp, i) => (
            <tr key={i}>
              <td><strong>{cmp.scenario_name}</strong></td>
              <td><Delta value={cmp.delta_meanbp} /></td>
              <td><Delta value={cmp.delta_heart_rate} invert /></td>
              <td><Delta value={cmp.delta_lactate} invert /></td>
              <td><Delta value={cmp.delta_mortality_prob} invert /></td>
              <td>
                <span className={`sc-relative sc-relative--${cmp.relative_improvement}`}>
                  {RELATIVE_ICONS[cmp.relative_improvement] || '?'} {cmp.relative_improvement}
                </span>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="sc-caveat">
        Δ = predicted value minus baseline at final step.
        Positive MAP and negative mortality are more favourable.
        These are simulation comparisons, not clinical recommendations.
      </p>
    </div>
  );
}
