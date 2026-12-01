/**
 * InputQualityBadge
 * Shows model availability, missing inputs, stale observations
 * and prediction limitations.
 */

export function InputQualityBadge({ quality }) {
  if (!quality) return null;

  const pct = Math.round(quality.missing_fraction * 100);
  const viable = quality.inference_viable;

  return (
    <div className={`iq-badge ${viable ? 'iq-badge--ok' : 'iq-badge--warn'}`}>
      <div className="iq-badge__header">
        <span className="iq-badge__label">Input Quality</span>
        <span className={`iq-badge__status ${viable ? 'iq-status--ok' : 'iq-status--warn'}`}>
          {viable ? 'Inference viable' : 'Poor data quality'}
        </span>
      </div>

      <div className="iq-badge__stats">
        <span>{quality.observation_count} observation(s)</span>
        <span>{pct}% features missing</span>
        {quality.most_recent_observation_hours_ago != null && (
          <span>Latest obs {quality.most_recent_observation_hours_ago.toFixed(1)}h ago</span>
        )}
      </div>

      {quality.warnings?.length > 0 && (
        <ul className="iq-badge__warnings">
          {quality.warnings.map((w, i) => (
            <li key={i}>{w}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
