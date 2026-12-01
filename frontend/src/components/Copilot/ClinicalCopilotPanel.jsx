import { useState } from 'react';
import { useClinicalCopilot } from '../../hooks/useClinicalCopilot';
import { formatClinicalTime } from '../../utils/clinicalMonitoring';
import './ClinicalCopilot.css';

function trendArrow(trend) {
  if (trend === 'increasing') return '↑';
  if (trend === 'decreasing') return '↓';
  if (trend === 'stable') return '→';
  return '·';
}

function ParameterRow({ obs }) {
  return (
    <div className={`copilot-param-row ${obs.is_abnormal ? 'abnormal' : ''}`}>
      <div>
        <strong>{obs.label}</strong>
        {obs.is_persistent_abnormality && (
          <span className="copilot-trend"> · persistent</span>
        )}
        {obs.is_outdated && <span className="copilot-trend"> · outdated</span>}
      </div>
      <div className="copilot-param-val">
        <span>
          {obs.value != null ? obs.value : '—'} {obs.unit || ''}
        </span>
        <span className={`copilot-trend ${obs.trend}`} title={`Previous: ${obs.previous_value ?? 'none'}`}>
          {trendArrow(obs.trend)}
          {obs.previous_value != null ? ` (${obs.previous_value})` : ''}
        </span>
      </div>
    </div>
  );
}

function RecommendationCard({ rec, onSelectEvidence }) {
  const [expanded, setExpanded] = useState(rec.priority === 1);

  return (
    <article className="copilot-rec-card">
      <button
        type="button"
        className="copilot-rec-summary"
        onClick={() => setExpanded((prev) => !prev)}
        aria-expanded={expanded}
      >
        <div>
          <div className="copilot-rec-title">
            <span className="copilot-badge risk-HIGH">Priority {rec.priority}</span>{' '}
            {rec.title}
          </div>
          <div className="copilot-rec-concern">{rec.clinical_concern}</div>
        </div>
        <span>{expanded ? '▾' : '▸'}</span>
      </button>

      {expanded && (
        <div className="copilot-rec-body">
          <div>
            <strong>Why this matters:</strong> {rec.reasoning}
          </div>

          {rec.supporting_observations?.length > 0 && (
            <div>
              <strong>Supporting observations:</strong>
              <ul>
                {rec.supporting_observations.map((obs, idx) => (
                  <li key={`${obs.parameter}-${idx}`}>
                    <strong>{obs.parameter}:</strong> {obs.value} ({obs.trend},{' '}
                    <em>{obs.source_type}</em>)
                  </li>
                ))}
              </ul>
            </div>
          )}

          {rec.clinical_considerations?.length > 0 && (
            <div>
              <strong>Clinical considerations (for clinician review):</strong>
              <ul>
                {rec.clinical_considerations.map((c, idx) => (
                  <li key={idx}>{c}</li>
                ))}
              </ul>
            </div>
          )}

          {rec.alternatives?.length > 0 && (
            <div>
              <strong>Alternatives:</strong>
              <ul>
                {rec.alternatives.map((a, idx) => (
                  <li key={idx}>{a}</li>
                ))}
              </ul>
            </div>
          )}

          {rec.precautions?.length > 0 && (
            <div>
              <strong>Precautions / contraindications to check:</strong>
              <ul>
                {rec.precautions.map((p, idx) => (
                  <li key={idx}>{p}</li>
                ))}
              </ul>
            </div>
          )}

          {rec.missing_information?.length > 0 && (
            <div>
              <strong>Missing information:</strong>
              <ul>
                {rec.missing_information.map((m, idx) => (
                  <li key={idx}>{m}</li>
                ))}
              </ul>
            </div>
          )}

          <div>
            <strong>Evidence strength:</strong> {rec.evidence_strength}
          </div>

          {rec.guideline_evidence?.length > 0 && (
            <div>
              <strong>Guideline evidence (click to inspect):</strong>
              <div className="copilot-citation-row">
                {rec.guideline_evidence.map((ev, idx) => (
                  <button
                    key={`${ev.chunk_id || idx}`}
                    type="button"
                    className="copilot-citation-chip"
                    onClick={() => onSelectEvidence(ev)}
                  >
                    {ev.document} {ev.page != null ? `p.${ev.page}` : ''}
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </article>
  );
}

export function ClinicalCopilotPanel({ patient }) {
  const patientId = patient?.patient?.subject_id;
  const {
    status,
    context,
    assessment,
    assessments,
    messages,
    suggestedQuestions,
    loadingContext,
    assessing,
    chatLoading,
    error,
    refreshAll,
    triggerAssessment,
    sendMessage,
  } = useClinicalCopilot(patientId);

  const [questionInput, setQuestionInput] = useState('');
  const [activeEvidence, setActiveEvidence] = useState(null);

  if (!patientId) return null;

  const risk = context?.risk_trajectory;
  const riskLevel = risk?.current_risk_level || 'UNKNOWN';
  const vitalsList = Object.values(context?.vitals || {});
  const labsList = Object.values(context?.labs || {});

  const handleChatSubmit = async (e) => {
    e.preventDefault();
    const q = questionInput.trim();
    if (!q || chatLoading) return;
    setQuestionInput('');
    await sendMessage(q);
  };

  return (
    <div className="copilot-shell">
      {/* Header status bar */}
      <div className="copilot-header-bar">
        <div className="copilot-header-meta">
          <strong>Clinical RAG Copilot · Patient {patientId}</strong>
          <span className={`copilot-badge risk-${riskLevel}`}>
            Risk: {risk?.current_probability != null ? `${(risk.current_probability * 100).toFixed(1)}% ` : ''}
            ({riskLevel})
          </span>
          {context?.data_source && (
            <span className={`copilot-badge source-${context.data_source}`}>
              {context.data_source}
            </span>
          )}
          {context && (
            <span className="copilot-badge">
              Context v{context.context_version}
            </span>
          )}
          {assessment?.assessment_timestamp && (
            <span className="copilot-trend">
              Assessed: {formatClinicalTime(assessment.assessment_timestamp)}
            </span>
          )}
        </div>

        <div className="copilot-actions">
          <button
            type="button"
            className="copilot-btn"
            onClick={refreshAll}
            disabled={loadingContext}
          >
            Refresh
          </button>
          <button
            type="button"
            className="copilot-btn primary"
            onClick={() => triggerAssessment(true)}
            disabled={assessing || !context}
          >
            {assessing ? 'Assessing...' : 'Reassess Now'}
          </button>
        </div>
      </div>

      {error && <div className="copilot-banner error">{error}</div>}

      {!context && !loadingContext && (
        <div className="copilot-banner warning">
          Waiting for backend patient events for Patient {patientId}. Start the simulation or
          stream events to populate clinical context.
        </div>
      )}

      <div className="copilot-grid">
        {/* A. Patient Context Panel */}
        <aside className="copilot-card" aria-label="Patient Clinical Context">
          <h3>Patient Context</h3>
          {context ? (
            <>
              <div className="copilot-trend">
                Sim time: {formatClinicalTime(context.simulation_timestamp)} · Status:{' '}
                {context.simulation_status}
              </div>

              {risk?.history?.length > 0 && (
                <>
                  <div className="copilot-section-label">Risk Trajectory (XGBoost)</div>
                  <div className="copilot-param-row">
                    <span>
                      Latest: {risk.current_probability != null ? `${(risk.current_probability * 100).toFixed(1)}%` : '—'}
                    </span>
                    <span className={`copilot-trend ${risk.trend}`}>
                      {trendArrow(risk.trend)}{' '}
                      {risk.previous_probability != null
                        ? `prev ${(risk.previous_probability * 100).toFixed(1)}%`
                        : risk.trend}
                    </span>
                  </div>
                </>
              )}

              <div className="copilot-section-label">Observed Vitals</div>
              {vitalsList.length > 0 ? (
                <div className="copilot-param-list">
                  {vitalsList.map((obs) => (
                    <ParameterRow key={obs.parameter} obs={obs} />
                  ))}
                </div>
              ) : (
                <p className="copilot-trend">No vitals observed yet.</p>
              )}

              <div className="copilot-section-label">Observed Labs</div>
              {labsList.length > 0 ? (
                <div className="copilot-param-list">
                  {labsList.map((obs) => (
                    <ParameterRow key={obs.parameter} obs={obs} />
                  ))}
                </div>
              ) : (
                <p className="copilot-trend">No labs observed yet.</p>
              )}

              {context.world_model?.available && (
                <>
                  <div className="copilot-section-label">World Model (Simulated)</div>
                  <div className="copilot-param-row">
                    <span className="copilot-badge simulated">Simulated Prediction</span>
                    <span className="copilot-trend">
                      {context.world_model.comparison_to_observed || 'Ready'}
                    </span>
                  </div>
                </>
              )}

              {context.recent_events?.length > 0 && (
                <>
                  <div className="copilot-section-label">Recent Events</div>
                  <div className="copilot-param-list">
                    {context.recent_events.slice(0, 5).map((ev, idx) => (
                      <div key={idx} className="copilot-param-row">
                        <span>{ev.summary}</span>
                      </div>
                    ))}
                  </div>
                </>
              )}
            </>
          ) : (
            <p className="copilot-trend">
              {loadingContext ? 'Loading patient context...' : 'No context yet.'}
            </p>
          )}
        </aside>

        {/* B & C. Recommendations + Conversational Copilot */}
        <div className="copilot-main-col">
          {/* B. Clinical Recommendations Panel */}
          <section className="copilot-card" aria-label="Clinical Recommendations">
            <h3>
              Evidence-Grounded Recommendations{' '}
              {assessments.length > 0 ? `(${assessments.length} assessments)` : ''}
            </h3>

            {assessment?.status === 'llm_unavailable' && (
              <div className="copilot-banner warning">
                <strong>Gemini LLM Unavailable:</strong> {assessment.status_message || assessment.summary}
              </div>
            )}

            {assessment?.status === 'insufficient_evidence' && (
              <div className="copilot-banner warning">
                <strong>Insufficient Guideline Evidence:</strong> {assessment.status_message || assessment.summary}
              </div>
            )}

            {assessment?.status === 'error' && (
              <div className="copilot-banner error">
                <strong>Assessment Error:</strong> {assessment.status_message || assessment.summary}
              </div>
            )}

            {assessment ? (
              <>
                <p>{assessment.summary}</p>
                {assessment.world_model_insights && (
                  <p className="copilot-trend">
                    <strong>World Model (Simulated):</strong> {assessment.world_model_insights}
                  </p>
                )}

                {assessment.changes_since_previous?.length > 0 && (
                  <div className="copilot-banner">
                    <strong>Changes since previous assessment:</strong>{' '}
                    {assessment.changes_since_previous.join(' · ')}
                  </div>
                )}

                <div className="copilot-rec-list" style={{ marginTop: 12 }}>
                  {assessment.recommendations?.map((rec) => (
                    <RecommendationCard
                      key={`${assessment.assessment_id}-${rec.priority}-${rec.title}`}
                      rec={rec}
                      onSelectEvidence={setActiveEvidence}
                    />
                  ))}
                </div>
                <p className="copilot-disclaimer">{assessment.disclaimer}</p>
              </>
            ) : (
              <p className="copilot-trend">
                No clinical assessment generated yet. Click <strong>Reassess Now</strong> or wait
                for automatic simulation-driven assessment.
              </p>
            )}
          </section>

          {/* C. Conversational Copilot */}
          <section className="copilot-card copilot-chat-box" aria-label="Clinical Copilot Chat">
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <h3>Ask Clinical Copilot (Patient {patientId})</h3>
              <span className="copilot-trend">
                {status?.rag_generation_ready ? 'Gemini Ready' : 'Gemini Unavailable'}
              </span>
            </div>

            {suggestedQuestions.length > 0 && (
              <div className="copilot-suggestions">
                {suggestedQuestions.map((q) => (
                  <button
                    key={q}
                    type="button"
                    className="copilot-suggestion-chip"
                    onClick={() => sendMessage(q)}
                    disabled={chatLoading || !context}
                  >
                    {q}
                  </button>
                ))}
              </div>
            )}

            <div className="copilot-chat-messages">
              {messages.length === 0 ? (
                <span className="copilot-trend">
                  Ask a question about Patient {patientId}&apos;s vitals, labs, risk trajectory,
                  World Model predictions, or supporting sepsis guidelines.
                </span>
              ) : (
                messages.map((msg, idx) => (
                  <div key={idx} className={`copilot-msg ${msg.role}`}>
                    <div>{msg.content}</div>
                    {msg.citations?.length > 0 && (
                      <div className="copilot-citation-row">
                        {msg.citations.map((ev, cIdx) => (
                          <button
                            key={cIdx}
                            type="button"
                            className="copilot-citation-chip"
                            onClick={() => setActiveEvidence(ev)}
                          >
                            {ev.document} {ev.page != null ? `p.${ev.page}` : ''}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                ))
              )}
              {chatLoading && <div className="copilot-msg assistant">Analyzing latest patient context...</div>}
            </div>

            <form className="copilot-chat-form" onSubmit={handleChatSubmit}>
              <input
                type="text"
                className="copilot-chat-input"
                value={questionInput}
                onChange={(e) => setQuestionInput(e.target.value)}
                placeholder={`Ask about Patient ${patientId}...`}
                disabled={chatLoading || !context}
              />
              <button
                type="submit"
                className="copilot-btn primary"
                disabled={chatLoading || !questionInput.trim() || !context}
              >
                Send
              </button>
            </form>
          </section>
        </div>
      </div>

      {/* D. Evidence Viewer Modal */}
      {activeEvidence && (
        <div
          className="copilot-evidence-modal-backdrop"
          onClick={() => setActiveEvidence(null)}
          role="presentation"
        >
          <div
            className="copilot-evidence-modal"
            onClick={(e) => e.stopPropagation()}
            role="dialog"
            aria-label="Guideline Evidence Viewer"
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <h3 style={{ margin: 0 }}>Guideline Evidence</h3>
              <button
                type="button"
                className="copilot-btn"
                onClick={() => setActiveEvidence(null)}
              >
                Close
              </button>
            </div>
            <div style={{ marginTop: 10, fontSize: '0.84rem' }}>
              <div><strong>Document:</strong> {activeEvidence.document}</div>
              <div><strong>Section:</strong> {activeEvidence.section}</div>
              <div><strong>Page:</strong> {activeEvidence.page ?? 'N/A'}</div>
              {activeEvidence.relevance_score != null && (
                <div><strong>Relevance Score:</strong> {activeEvidence.relevance_score}</div>
              )}
            </div>
            <div className="copilot-evidence-passage">{activeEvidence.passage}</div>
          </div>
        </div>
      )}
    </div>
  );
}
