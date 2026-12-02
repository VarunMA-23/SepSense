/**
 * useWorldModel - React hook for Clinical World Model interactions
 *
 * Manages:
 *  - World Model status polling for a patient
 *  - Triggering counterfactual simulations
 *  - Storing and exposing simulation results
 *  - Live SSE updates from the streaming pipeline
 *  - Loading / error states
 */

import { useState, useCallback, useRef, useEffect } from 'react';
import { getApiUrl } from '../config/api';

const API = getApiUrl();
const SIMULATE_TIMEOUT_MS = 120_000;
/** SepDreamer first run loads wm_*.pt inside the same request (can exceed 2 min on Mac). */
const ENCODER_SIMULATE_TIMEOUT_MS = 360_000;

function formatApiError(data, fallback) {
  const detail = data?.detail;
  if (!detail) return fallback;
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) {
    return detail
      .map((d) => d?.msg || JSON.stringify(d))
      .join(' ');
  }
  return fallback;
}

export const useWorldModel = (patientId, engine = 'world-model') => {
  const patientKey = patientId != null && patientId !== '' ? String(patientId) : null;
  const routePrefix = engine === 'encoder-simulator' ? 'encoder-simulator' : 'world-model';
  const [status, setStatus]           = useState(null);
  const [simulation, setSimulation]   = useState(null);
  const [loading, setLoading]         = useState(false);
  const [error, setError]             = useState(null);
  const abortRef = useRef(null);

  useEffect(() => {
    if (!patientKey) return undefined;
    setSimulation(null);
    setError(null);
    return undefined;
  }, [patientKey, routePrefix]);

  useEffect(() => () => {
    if (abortRef.current) {
      abortRef.current.abort();
    }
  }, []);

  // -------------------------------------------------------------------------
  // Fetch model status for this patient
  // -------------------------------------------------------------------------
  const fetchStatus = useCallback(async () => {
    if (!patientKey) return;
    try {
      const res = await fetch(`${API}/api/patients/${patientKey}/${routePrefix}/status`);
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(formatApiError(data, `Status ${res.status}`));
      }
      const data = await res.json();
      setStatus(data);
      setError(null);
    } catch (err) {
      setError(err.message);
    }
  }, [patientKey, routePrefix]);

  // -------------------------------------------------------------------------
  // Run counterfactual simulation
  //
  // Parameters:
  //   observationHistory  : array of ClinicalObservation objects
  //   staticFeatures      : { age, gender, charlson_comorbidity_index }
  //   scenarios           : array of { name, vasopressor_level, iv_fluid_level }
  //   horizonSteps        : integer 1-12
  // -------------------------------------------------------------------------
  const runSimulation = useCallback(async ({
    observationHistory,
    staticFeatures,
    scenarios,
    horizonSteps = 6,
  }) => {
    if (!patientKey) return;

    // Cancel any previous in-flight request
    if (abortRef.current) {
      abortRef.current.abort();
    }
    const controller = new AbortController();
    abortRef.current = controller;
    const timeoutMs =
      routePrefix === 'encoder-simulator' ? ENCODER_SIMULATE_TIMEOUT_MS : SIMULATE_TIMEOUT_MS;
    const timeoutId = setTimeout(() => controller.abort(), timeoutMs);

    setLoading(true);
    setError(null);

    try {
      const body = {
        patient_id:          patientKey,
        static_features:     staticFeatures || {},
        observation_history: observationHistory || [],
        scenarios: scenarios || [
          { name: 'baseline',           vasopressor_level: 0, iv_fluid_level: 0 },
          { name: 'fluids_only',        vasopressor_level: 0, iv_fluid_level: 2,
            description: 'Hypothetical IV fluid intervention' },
          { name: 'vasopressors_only',  vasopressor_level: 2, iv_fluid_level: 0,
            description: 'Hypothetical vasopressor intervention' },
          { name: 'combined',           vasopressor_level: 2, iv_fluid_level: 2,
            description: 'Hypothetical combined intervention' },
        ],
        horizon_steps: horizonSteps,
      };

      const res = await fetch(
        `${API}/api/patients/${patientKey}/${routePrefix}/simulate`,
        {
          method:  'POST',
          headers: { 'Content-Type': 'application/json' },
          body:    JSON.stringify(body),
          signal:  controller.signal,
        }
      );

      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(formatApiError(data, `Simulation failed (${res.status})`));
      }

      const data = await res.json();
      setSimulation(data);
      setError(null);
      return data;

    } catch (err) {
      if (err.name === 'AbortError') {
        setError(
          routePrefix === 'encoder-simulator'
            ? 'Encoder simulation timed out (first run loads SepDreamer weights on the server — can take several minutes). '
              + 'Wait until the backend log shows "Encoder Simulator loaded", then click Run again.'
            : 'Simulation timed out or was cancelled. Live vitals may be contending with the '
              + 'World Model worker — retry in a few seconds, or restart the backend after updating.',
        );
      } else {
        setError(err.message);
      }
    } finally {
      clearTimeout(timeoutId);
      setLoading(false);
    }
  }, [patientKey, routePrefix]);

  // -------------------------------------------------------------------------
  // Retrieve a cached simulation by ID
  // -------------------------------------------------------------------------
  const fetchSimulation = useCallback(async (simulationId) => {
    if (!patientKey || !simulationId) return;
    setLoading(true);
    try {
      const res = await fetch(
        `${API}/api/patients/${patientKey}/${routePrefix}/simulations/${simulationId}`
      );
      if (!res.ok) throw new Error(`Not found (${res.status})`);
      const data = await res.json();
      setSimulation(data);
      return data;
    } catch (err) {
      setError(err.message);
    } finally {
      setLoading(false);
    }
  }, [patientKey, routePrefix]);

  return {
    status,
    simulation,
    liveUpdate: null,
    loading,
    error,
    fetchStatus,
    runSimulation,
    fetchSimulation,
  };
};
