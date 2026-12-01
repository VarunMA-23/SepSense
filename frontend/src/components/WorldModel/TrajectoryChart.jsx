/**
 * TrajectoryChart
 *
 * Renders a time-series chart showing:
 *   - Historical observations (solid line, filled circles)
 *   - Predicted future states (dashed line, open circles)
 *
 * Uses SVG directly (no chart library dependency).
 * Historical and predicted observations are visually distinct.
 * Predicted values are never presented as clinical measurements.
 */

import { useMemo } from 'react';
import './TrajectoryChart.css';

// Features to display (must exist as keys in PredictedStep)
const FEATURES = [
  { key: 'meanbp',      label: 'MAP',        unit: 'mmHg', color: '#3b82f6' },
  { key: 'heart_rate',  label: 'HR',          unit: 'bpm',  color: '#ef4444' },
  { key: 'lactate',     label: 'Lactate',     unit: 'mmol/L', color: '#f59e0b' },
  { key: 'spo2',        label: 'SpO₂',        unit: '%',    color: '#10b981' },
  { key: 'creatinine',  label: 'Creatinine',  unit: 'mg/dL',color: '#8b5cf6' },
];

const W = 480;
const H = 140;
const PAD = { top: 10, right: 20, bottom: 28, left: 44 };

function scaleLinear(domain, range) {
  const [d0, d1] = domain;
  const [r0, r1] = range;
  return (v) => r0 + ((v - d0) / (d1 - d0)) * (r1 - r0);
}

export function TrajectoryChart({ trajectory }) {
  if (!trajectory) return null;

  const historical = trajectory.historical_observations || [];
  const predicted  = trajectory.predicted_steps        || [];

  return (
    <div className="traj-chart-wrap">
      {FEATURES.map((feat) => (
        <FeatureChart
          key={feat.key}
          feat={feat}
          historical={historical}
          predicted={predicted}
        />
      ))}

      <div className="traj-chart-legend">
        <span className="traj-legend-hist">— Historical</span>
        <span className="traj-legend-pred">- - Predicted</span>
        <span className="traj-chart-sim-note">SIMULATION ONLY</span>
      </div>
    </div>
  );
}

function FeatureChart({ feat, historical, predicted }) {
  const { key, label, unit, color } = feat;

  const histPoints = useMemo(() =>
    historical
      .map((obs, i) => ({ x: i, y: obs[key] }))
      .filter((p) => p.y != null),
    [historical, key]
  );

  const predPoints = useMemo(() =>
    predicted
      .map((step) => ({ x: historical.length + step.step_index - 1, y: step[key] }))
      .filter((p) => p.y != null),
    [predicted, historical.length, key]
  );

  const allPoints = [...histPoints, ...predPoints];
  if (allPoints.length === 0) return null;

  const ys = allPoints.map((p) => p.y);
  const minY = Math.min(...ys);
  const maxY = Math.max(...ys);
  const yPad = (maxY - minY) * 0.15 || 1;

  const totalX = historical.length + predicted.length;
  const xScale = scaleLinear([0, Math.max(totalX - 1, 1)], [PAD.left, W - PAD.right]);
  const yScale = scaleLinear([minY - yPad, maxY + yPad], [H - PAD.bottom, PAD.top]);

  const toPath = (pts) =>
    pts.map((p, i) =>
      `${i === 0 ? 'M' : 'L'} ${xScale(p.x).toFixed(1)},${yScale(p.y).toFixed(1)}`
    ).join(' ');

  // Y axis ticks
  const yTicks = [minY, (minY + maxY) / 2, maxY].map((v) => ({
    y: yScale(v),
    label: v.toFixed(1),
  }));

  // X axis ticks (every 2 steps)
  const xTicks = [];
  for (let i = 0; i < totalX; i += 2) {
    xTicks.push({ x: xScale(i), label: `+${i * 4}h` });
  }

  return (
    <div className="traj-feature-chart">
      <div className="traj-feature-label">{label} <span className="traj-unit">({unit})</span></div>
      <svg viewBox={`0 0 ${W} ${H}`} className="traj-svg" aria-label={`${label} trajectory chart`}>
        {/* Y gridlines */}
        {yTicks.map((t, i) => (
          <line key={i} x1={PAD.left} x2={W - PAD.right} y1={t.y} y2={t.y}
            stroke="#e5e7eb" strokeWidth="1" />
        ))}

        {/* Vertical divider: historical / predicted boundary */}
        {historical.length > 0 && (
          <line
            x1={xScale(historical.length - 1)}
            x2={xScale(historical.length - 1)}
            y1={PAD.top} y2={H - PAD.bottom}
            stroke="#94a3b8" strokeWidth="1" strokeDasharray="3,3"
          />
        )}

        {/* Historical path */}
        {histPoints.length > 1 && (
          <path d={toPath(histPoints)} fill="none" stroke={color} strokeWidth="2" />
        )}

        {/* Predicted path (dashed) */}
        {predPoints.length > 1 && (
          <path d={toPath(predPoints)} fill="none" stroke={color}
            strokeWidth="2" strokeDasharray="5,4" opacity="0.75" />
        )}

        {/* Historical dots */}
        {histPoints.map((p, i) => (
          <circle key={`h${i}`} cx={xScale(p.x)} cy={yScale(p.y)} r="3"
            fill={color} />
        ))}

        {/* Predicted dots (open) */}
        {predPoints.map((p, i) => (
          <circle key={`p${i}`} cx={xScale(p.x)} cy={yScale(p.y)} r="3.5"
            fill="white" stroke={color} strokeWidth="1.5" />
        ))}

        {/* Y axis labels */}
        {yTicks.map((t, i) => (
          <text key={i} x={PAD.left - 4} y={t.y + 4} textAnchor="end"
            fontSize="9" fill="#6b7280">{t.label}</text>
        ))}

        {/* X axis labels */}
        {xTicks.map((t, i) => (
          <text key={i} x={t.x} y={H - 6} textAnchor="middle"
            fontSize="9" fill="#6b7280">{t.label}</text>
        ))}
      </svg>
    </div>
  );
}
