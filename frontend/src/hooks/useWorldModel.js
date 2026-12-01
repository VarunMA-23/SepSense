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

export const useWorldModel = (patientId) => {
  const [status, setStatus]           = useState(null);
  const [simulation, setSimulation]   = useState(null);
  const [loading, setLoading]         = useState(false);
  const [error, setError]             = useState(null);
  const [liveUpdate, setLiveUpdate]   = useState(null); // last SSE push
  const abortRef = useRef(null);
  const esRef    = useRef(null);

  // -------------------------------------------------------------------------
  // Live SSE subscription — receives background simulation results
  // -------------------------------------------------------------------------
  useEffect(() => {
    if (!patientId) return;

    const es = new EventSource(`${API}/stream/world-model`);
    esRef.current = es;

    es.addEventListener('world-model-update', (e) => {
      try {
        const payload = JSON.parse(e.data);
        // Only update state for the currently viewed patient
        if (payload.patient_id === String(patientId)) {
          setLiveUpdate(payload);
          // If the user has not yet run a manual simulation, show the live one
          setSimulation((prev) => prev ?? payload.simulation);
        }
      } catch (_) { /* ignore parse errors */ }
    });

    es.onerror = () => {
      // EventSource reconnects automatically — no action needed
    };

    return () => {
      es.close();
      esRef.current = null;
    };
  }, [patientId]);

  // -------------------------------------------------------------------------
  // Fetch model status for this patient
  // -------------------------------------------------------------------------
  const fetchStatus = useCallback(async () => {
    if (!patientId) return;
    try {
      const res = await fetch(`${API}/api/patients/${patientId}/world-model/status`);
      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(data.detail || `Status ${res.status}`);
      }
      const data = await res.json();
      setStatus(data);
      setError(null);
    } catch (err) {
      setError(err.message);
    }
  }, [patientId]);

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
    if (!patientId) return;

    // Cancel any previous in-flight request
    if (abortRef.current) {
      abortRef.current.abort();
    }
    abortRef.current = new AbortController();

    setLoading(true);
    setError(null);

    try {
      const body = {
        patient_id:          patientId,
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
        `${API}/api/patients/${patientId}/world-model/simulate`,
        {
          method:  'POST',
          headers: { 'Content-Type': 'application/json' },
          body:    JSON.stringify(body),
          signal:  abortRef.current.signal,
        }
      );

      if (!res.ok) {
        const data = await res.json().catch(() => ({}));
        throw new Error(data.detail || `Simulation failed (${res.status})`);
      }

      const data = await res.json();
      setSimulation(data);
      return data;

    } catch (err) {
      if (err.name !== 'AbortError') {
        setError(err.message);
      }
    } finally {
      setLoading(false);
    }
  }, [patientId]);

  // -------------------------------------------------------------------------
  // Retrieve a cached simulation by ID
  // -------------------------------------------------------------------------
  const fetchSimulation = useCallback(async (simulationId) => {
    if (!patientId || !simulationId) return;
    setLoading(true);
    try {
      const res = await fetch(
        `${API}/api/patients/${patientId}/world-model/simulations/${simulationId}`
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
  }, [patientId]);

  return {
    status,
    simulation,
    liveUpdate,
    loading,
    error,
    fetchStatus,
    runSimulation,
    fetchSimulation,
  };
};
