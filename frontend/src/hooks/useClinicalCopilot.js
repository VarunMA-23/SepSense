import { useCallback, useEffect, useRef, useState } from 'react';
import { apiUrl } from '../config/api';

/**
 * React hook for the patient-aware Clinical RAG Copilot.
 * Isolates all state (context, assessments, chat history) by patientId.
 */
export function useClinicalCopilot(patientId) {
  const [status, setStatus] = useState(null);
  const [context, setContext] = useState(null);
  const [assessment, setAssessment] = useState(null);
  const [assessments, setAssessments] = useState([]);
  const [messages, setMessages] = useState([]);
  const [suggestedQuestions, setSuggestedQuestions] = useState([]);
  const [loadingContext, setLoadingContext] = useState(false);
  const [assessing, setAssessing] = useState(false);
  const [chatLoading, setChatLoading] = useState(false);
  const [error, setError] = useState(null);

  const activePatientRef = useRef(patientId);
  activePatientRef.current = patientId;

  const refreshAll = useCallback(async () => {
    if (!patientId) return;
    const pid = String(patientId);
    setLoadingContext(true);
    setError(null);

    try {
      const [statusRes, ctxRes, recRes, histRes, suggRes, chatHistRes] = await Promise.all([
        fetch(apiUrl(`/api/patients/${encodeURIComponent(pid)}/copilot/status`)),
        fetch(apiUrl(`/api/patients/${encodeURIComponent(pid)}/clinical-context`)),
        fetch(apiUrl(`/api/patients/${encodeURIComponent(pid)}/recommendations`)),
        fetch(apiUrl(`/api/patients/${encodeURIComponent(pid)}/assessments`)),
        fetch(apiUrl(`/api/patients/${encodeURIComponent(pid)}/copilot/suggested-questions`)),
        fetch(apiUrl(`/api/patients/${encodeURIComponent(pid)}/copilot/chat/history`)),
      ]);

      if (activePatientRef.current !== patientId) return;

      if (statusRes.ok) setStatus(await statusRes.json());
      if (ctxRes.ok) {
        setContext(await ctxRes.json());
      } else if (ctxRes.status === 404) {
        setContext(null);
      }
      if (recRes.ok) {
        const recData = await recRes.json();
        setAssessment(recData || null);
      }
      if (histRes.ok) setAssessments(await histRes.json());
      if (suggRes.ok) setSuggestedQuestions(await suggRes.json());
      if (chatHistRes.ok) setMessages(await chatHistRes.json());
    } catch (err) {
      if (activePatientRef.current === patientId) {
        setError(err.message || 'Failed to load Clinical Copilot data');
      }
    } finally {
      if (activePatientRef.current === patientId) {
        setLoadingContext(false);
      }
    }
  }, [patientId]);

  // Reset and load when selected patient changes
  useEffect(() => {
    setStatus(null);
    setContext(null);
    setAssessment(null);
    setAssessments([]);
    setMessages([]);
    setSuggestedQuestions([]);
    setError(null);
    if (patientId) {
      refreshAll();
    }
  }, [patientId, refreshAll]);

  // Live assessment SSE is optional: with 5 dashboard streams already open, a 6th exhausts
  // the browser's ~6 HTTP/1.1 connections per host and chat POST never starts (stuck UI).
  const copilotSseEnabled =
    import.meta.env.VITE_COPILOT_SSE === 'true' ||
    (!import.meta.env.DEV && import.meta.env.VITE_COPILOT_SSE !== 'false');

  // Subscribe to live Clinical Copilot SSE updates
  useEffect(() => {
    if (!patientId || !copilotSseEnabled) return undefined;
    const pid = String(patientId);
    const es = new EventSource(apiUrl('/stream/clinical-copilot'));

    const onAssessment = (evt) => {
      try {
        const data = JSON.parse(evt.data);
        if (String(data.patient_id) !== pid) return;
        setAssessment((prev) => {
          if (prev && prev.context_version > data.context_version) {
            return prev;
          }
          return data;
        });
        setAssessments((prev) => [data, ...prev.filter((a) => a.assessment_id !== data.assessment_id)].slice(0, 30));
        refreshAll();
      } catch {
        // Ignore malformed SSE payload
      }
    };

    es.addEventListener('copilot-assessment', onAssessment);
    return () => {
      es.removeEventListener('copilot-assessment', onAssessment);
      es.close();
    };
  }, [patientId, refreshAll, copilotSseEnabled]);

  const triggerAssessment = useCallback(
    async (force = true) => {
      if (!patientId) return null;
      const pid = String(patientId);
      setAssessing(true);
      setError(null);
      try {
        const res = await fetch(
          apiUrl(`/api/patients/${encodeURIComponent(pid)}/clinical-assessment?force=${force}`),
          { method: 'POST' }
        );
        if (!res.ok) {
          const detail = await res.json().catch(() => ({}));
          throw new Error(detail.detail || `Assessment failed (HTTP ${res.status})`);
        }
        const data = await res.json();
        if (activePatientRef.current === patientId) {
          setAssessment(data);
          setAssessments((prev) => [data, ...prev.filter((a) => a.assessment_id !== data.assessment_id)].slice(0, 30));
          refreshAll();
        }
        return data;
      } catch (err) {
        if (activePatientRef.current === patientId) {
          setError(err.message || 'Failed to run clinical assessment');
        }
        return null;
      } finally {
        if (activePatientRef.current === patientId) {
          setAssessing(false);
        }
      }
    },
    [patientId, refreshAll]
  );

  const sendMessage = useCallback(
    async (question) => {
      const trimmed = (question || '').trim();
      if (!patientId || !trimmed) return null;
      const pid = String(patientId);

      const optimisticUser = {
        role: 'user',
        content: trimmed,
        timestamp: new Date().toISOString(),
        citations: [],
      };
      setMessages((prev) => [...prev, optimisticUser]);
      setChatLoading(true);
      setError(null);

      try {
        const controller = new AbortController();
        const abortTimer = setTimeout(() => controller.abort(), 120_000);
        const res = await fetch(
          apiUrl(`/api/patients/${encodeURIComponent(pid)}/copilot/chat`),
          {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ question: trimmed }),
            signal: controller.signal,
          }
        );
        clearTimeout(abortTimer);
        if (!res.ok) {
          const detail = await res.json().catch(() => ({}));
          throw new Error(detail.detail || `Chat failed (HTTP ${res.status})`);
        }
        const data = await res.json();
        if (activePatientRef.current !== patientId) return null;

        const assistantMsg = {
          role: 'assistant',
          content: data.answer,
          timestamp: new Date().toISOString(),
          context_version: data.context_version,
          citations: data.citations || [],
          status: data.status,
        };
        setMessages((prev) => [...prev, assistantMsg]);
        if (data.suggested_questions?.length) {
          setSuggestedQuestions(data.suggested_questions);
        }
        return data;
      } catch (err) {
        const msg =
          err.name === 'AbortError'
            ? 'Clinical Copilot timed out (120s). If chat never starts, keep VITE_API_URL empty for Vite proxy and leave VITE_COPILOT_SSE off in dev.'
            : err.message || 'Unable to reach Clinical Copilot';
        if (activePatientRef.current === patientId) {
          setMessages((prev) => [
            ...prev,
            {
              role: 'assistant',
              content: `Error: ${msg}`,
              timestamp: new Date().toISOString(),
              citations: [],
              status: 'error',
            },
          ]);
        }
        return null;
      } finally {
        if (activePatientRef.current === patientId) {
          setChatLoading(false);
        }
      }
    },
    [patientId]
  );

  return {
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
  };
}
