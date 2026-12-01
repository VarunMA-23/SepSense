import { LOCATION_STAGES, formatClinicalTime } from '../../utils/clinicalMonitoring';

export function LocationStrip({ location }) {
  const activeIdx = LOCATION_STAGES.findIndex((s) => s.id === location.stageId);

  return (
    <div className="location-strip">
      <div className="location-track" role="list" aria-label="Patient location">
        {LOCATION_STAGES.map((stage, idx) => {
          const state = activeIdx === -1
            ? 'unknown'
            : idx < activeIdx
              ? 'passed'
              : idx === activeIdx
                ? 'current'
                : 'upcoming';
          return (
            <div key={stage.id} className={`location-node ${state}`} role="listitem">
              <span className="location-dot" aria-hidden="true" />
              <span className="location-label">{stage.label}</span>
            </div>
          );
        })}
      </div>
      <p className="location-meta">
        <strong>{location.label}</strong>
        {location.at ? (
          <span> · since {formatClinicalTime(location.at)}</span>
        ) : (
          <span> · {location.source ? `from ${location.source}` : 'awaiting admission event'}</span>
        )}
      </p>
    </div>
  );
}