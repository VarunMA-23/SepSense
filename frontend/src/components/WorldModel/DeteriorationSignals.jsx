/**
 * DeteriorationSignals
 * Shows predicted deterioration indicators with supporting variables,
 * time horizon and severity.
 */

const SEVERITY_CLASS = {
  CRITICAL: 'det-critical',
  HIGH:     'det-high',
  MODERATE: 'det-moderate',
  LOW:      'det-low',
};

const VARIABLE_LABELS = {
  meanbp:                 'Mean Arterial Pressure',
  heart_rate:             'Heart Rate',
  lactate:                'Lactate',
  creatinine:             'Creatinine',
  platelet:               'Platelets',
  bilirubin_total:        'Bilirubin',
  resp_rate:              'Respiratory Rate',
  spo2:                   'SpO₂',
  ventilation_probability:'Ventilation Probability',
};

export function DeteriorationSignals({ signals }) {
  if (!signals?.length) return null;

  return (
    <div className="det-signals">
      {signals.map((sig, i) => (
        <div key={i} className={`det-signal ${SEVERITY_CLASS[sig.severity] || ''}`}>
          <div className="det-signal__header">
            <span className="det-signal__var">
              {VARIABLE_LABELS[sig.variable] || sig.variable}
            </span>
            <span className="det-signal__severity">{sig.severity}</span>
          </div>
          <div className="det-signal__body">
            <span>
              Predicted to reach{' '}
              <strong>{sig.predicted_value?.toFixed(2)}</strong>
              {sig.direction === 'above' ? ' ≥ ' : ' ≤ '}
              threshold {sig.threshold}
            </span>
            <span className="det-signal__time">
              at +{sig.hours_ahead}h (step {sig.step_index})
            </span>
            <span className="det-signal__consec">
              for {sig.consecutive_steps} consecutive step(s)
            </span>
          </div>
          <div className="det-signal__caveat">
            Predicted signal only — requires clinical assessment
          </div>
        </div>
      ))}
    </div>
  );
}
