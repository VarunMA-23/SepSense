/**
 * n8n-style simulation pipeline visualization (decorative; mirrors backend flow).
 */

import { useEffect, useState } from 'react';

const LINEAR_STEPS = [
  { id: 'ingest', label: 'Vitals & labs stream', detail: 'Kafka → unified consumer' },
  { id: 'state', label: 'Patient state store', detail: '12-step observation buffer' },
  { id: 'adapter', label: 'Feature adapter', detail: 'Scaler · mask · static feats' },
  { id: 'gru', label: 'GRU World Model', detail: 'Isolated inference worker' },
];

const SCENARIO_STEPS = [
  { id: 'baseline', label: 'baseline' },
  { id: 'fluids_only', label: 'fluids_only' },
  { id: 'vasopressors_only', label: 'vasopressors_only' },
  { id: 'combined', label: 'combined' },
];

const TAIL_STEPS = [
  { id: 'outcome', label: 'Outcome head', detail: '90-day mortality per path' },
  { id: 'merge', label: 'Compare & package', detail: 'Deltas vs baseline' },
  { id: 'response', label: 'Response', detail: 'Probabilities → UI' },
];

const TOTAL_STEPS =
  LINEAR_STEPS.length + SCENARIO_STEPS.length + TAIL_STEPS.length;

function stepPhase(globalIndex, activeIndex) {
  if (activeIndex < 0) return 'pending';
  if (globalIndex < activeIndex) return 'done';
  if (globalIndex === activeIndex) return 'active';
  return 'pending';
}

function Connector({ flow }) {
  return (
    <div
      className={`wm-orch-connector ${flow ? 'wm-orch-connector--flow' : ''}`}
      aria-hidden
    >
      <span className="wm-orch-pulse" />
    </div>
  );
}

function Node({ label, detail, phase }) {
  return (
    <div className={`wm-orch-node wm-orch-node--${phase}`}>
      <div className="wm-orch-node__icon">
        {phase === 'done' ? '✓' : phase === 'active' ? '●' : '○'}
      </div>
      <div className="wm-orch-node__body">
        <span className="wm-orch-node__label">{label}</span>
        {detail ? <span className="wm-orch-node__detail">{detail}</span> : null}
      </div>
    </div>
  );
}

export function SimulationOrchestrator({ running, apiComplete, onFinished, engine }) {
  const [activeIndex, setActiveIndex] = useState(-1);

  useEffect(() => {
    if (!running) {
      setActiveIndex(-1);
      return undefined;
    }
    setActiveIndex(0);
    return undefined;
  }, [running]);

  useEffect(() => {
    if (!running || activeIndex < 0) return undefined;

    if (activeIndex >= TOTAL_STEPS - 1) {
      if (!apiComplete) return undefined;
      const t = setTimeout(() => onFinished?.(), 1100);
      return () => clearTimeout(t);
    }

    const delay = apiComplete ? 420 : 780;
    const t = setTimeout(() => setActiveIndex((i) => i + 1), delay);
    return () => clearTimeout(t);
  }, [running, activeIndex, apiComplete, onFinished]);

  if (!running) return null;

  const workerLabel = engine === 'encoder-simulator'
    ? 'SepDreamer RSSM'
    : 'GRU World Model';

  const scenariosStart = LINEAR_STEPS.length;
  const tailStart = scenariosStart + SCENARIO_STEPS.length;

  return (
    <section className="wm-orchestrator" aria-live="polite" aria-label="Simulation pipeline">
      <div className="wm-orch-header">
        <span className="wm-orch-header__title">Pipeline orchestrator</span>
        <span className="wm-orch-header__badge">data flow</span>
      </div>

      <div className="wm-orch-tree">
        {LINEAR_STEPS.map((step, i) => {
          const g = i;
          const phase = stepPhase(g, activeIndex);
          const label = step.id === 'gru' ? workerLabel : step.label;
          const flowDown = activeIndex > g;
          return (
            <div key={step.id} className="wm-orch-seq">
              <Node label={label} detail={step.detail} phase={phase} />
              {i < LINEAR_STEPS.length - 1 ? <Connector flow={flowDown} /> : null}
            </div>
          );
        })}

        <Connector flow={activeIndex >= scenariosStart - 1} />

        <div className="wm-orch-fan">
          <p className="wm-orch-fan__title">Counterfactual scenarios</p>
          <div className="wm-orch-fan__row">
            {SCENARIO_STEPS.map((step, i) => {
              const g = scenariosStart + i;
              const phase = stepPhase(g, activeIndex);
              return (
                <div key={step.id} className="wm-orch-scenario-col">
                  <Node label={step.label} detail="rollout" phase={phase} />
                </div>
              );
            })}
          </div>
        </div>

        <Connector flow={activeIndex >= tailStart - 1} />

        {TAIL_STEPS.map((step, i) => {
          const g = tailStart + i;
          const phase = stepPhase(g, activeIndex);
          const flowDown = activeIndex > g;
          return (
            <div key={step.id} className="wm-orch-seq">
              <Node label={step.label} detail={step.detail} phase={phase} />
              {i < TAIL_STEPS.length - 1 ? <Connector flow={flowDown} /> : null}
            </div>
          );
        })}
      </div>
    </section>
  );
}
