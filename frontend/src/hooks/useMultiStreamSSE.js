/**
 * useMultiStreamSSE - React hook for coordinating multiple SSE streams
 *
 * Manages connections to admission, lab, ICU, and vitals event streams,
 * groups events by patient_id, and maintains FIFO eviction.
 */

import { useState, useEffect, useRef } from 'react';
import { getApiUrl } from '../config/api';
import { createDemoPatients, demoMode } from '../data/demoData';

const provenanceClass = (event) => event?.provenance?.data_class ?? null;

const MAX_CLINICAL_FEED = 400;
const MAX_VITAL_POINTS = 240;

let feedSeq = 0;

function makeFeedEntry(type, payload) {
  feedSeq += 1;
  const patientId = payload.patient?.subject_id || payload.patient;
  return {
    id: `${type}-${patientId}-${feedSeq}`,
    type,
    patientId,
    eventTime: payload.event_time || payload.intime || null,
    simulationTime: payload.provenance?.simulation_time || null,
    dataClass: payload.provenance?.data_class || null,
    pluginId: payload.provenance?.plugin_id || null,
    summary: payload._feedSummary || type,
    raw: payload,
    receivedAt: Date.now(),
  };
}

function prependFeed(setter, entry) {
  setter((prev) => [entry, ...prev].slice(0, MAX_CLINICAL_FEED));
}

/** Stable Map keys across admissions / vitals / alerts (string vs number). */
function patientKey(subjectId) {
  if (subjectId == null || subjectId === '') return '';
  return String(subjectId);
}

/** Dedupe key for chart points (synthetic: simulation_time + itemid; replay: event_time + value). */
function chartPointId(charteventData) {
  const ce = charteventData.chartevent;
  const prov = charteventData.provenance;
  if (!ce) return '';
  if (prov?.plugin_id != null && prov?.simulation_time != null && ce.itemid != null) {
    return `${prov.plugin_id}:${prov.simulation_time}:${ce.itemid}`;
  }
  return `${ce.itemid}:${charteventData.event_time}:${ce.value_numeric}`;
}

function mergeCharteventIntoMap(newPatients, charteventData, maxPatients) {
  const patientId = patientKey(charteventData.patient?.subject_id);
  if (!patientId || !charteventData.chartevent) return;

    const itemid = String(charteventData.chartevent.itemid);

    if (newPatients.has(patientId)) {
      const patientData = newPatients.get(patientId);
      const chartevents = { ...patientData.chartevents };

      if (!chartevents[itemid]) {
      chartevents[itemid] = {
        label: charteventData.chartevent.label,
        category: charteventData.chartevent.category,
        param_type: charteventData.chartevent.param_type,
        unit: charteventData.chartevent.unit,
        values: [],
      };
    }

    const pointId = chartPointId(charteventData);
    const newPoint = {
      id: pointId,
      time: charteventData.event_time,
      value_numeric: charteventData.chartevent.value_numeric,
      value_text: charteventData.chartevent.value_text,
      dataClass: provenanceClass(charteventData),
    };
    const dup = pointId && chartevents[itemid].values.some((v) => v.id === pointId);
    const values = dup
      ? chartevents[itemid].values
      : [...chartevents[itemid].values, newPoint].sort(
          (a, b) => new Date(a.time) - new Date(b.time),
        );

    while (values.length > MAX_VITAL_POINTS) {
      values.shift();
    }

    chartevents[itemid].values = values;

    newPatients.set(patientId, {
      ...patientData,
      chartevents,
      dataClass: provenanceClass(charteventData) || patientData.dataClass,
    });
    return;
  }

  const newEntry = {
    patient: charteventData.patient,
    admissions: [],
    labs: [],
    icuStays: [],
    chartevents: {
      [itemid]: {
        label: charteventData.chartevent.label,
        category: charteventData.chartevent.category,
        param_type: charteventData.chartevent.param_type,
        unit: charteventData.chartevent.unit,
        values: [{
          id: chartPointId(charteventData),
          time: charteventData.event_time,
          value_numeric: charteventData.chartevent.value_numeric,
          value_text: charteventData.chartevent.value_text,
          dataClass: provenanceClass(charteventData),
        }],
      },
    },
    sepsisAlerts: [],
    firstSeen: new Date(charteventData.event_time),
    dataClass: provenanceClass(charteventData),
  };

  if (newPatients.size >= maxPatients) {
    let oldestKey = null;
    let oldestTime = new Date();

    for (const [key, value] of newPatients.entries()) {
      if (value.firstSeen < oldestTime) {
        oldestTime = value.firstSeen;
        oldestKey = key;
      }
    }

    if (oldestKey) {
      newPatients.delete(oldestKey);
    }
  }

  newPatients.set(patientId, newEntry);
}

async function backfillRecent(endpoint, applyOne, setPatients, maxPatients) {
  const api = getApiUrl();
  try {
    const res = await fetch(`${api}${endpoint}`);
    if (!res.ok) return;
    const rows = await res.json();
    if (!Array.isArray(rows) || !rows.length) return;
    setPatients((prev) => {
      const newPatients = new Map(prev);
      rows.forEach((row) => applyOne(newPatients, row, maxPatients));
      return newPatients;
    });
  } catch (err) {
    console.warn(`Backfill ${endpoint} failed:`, err);
  }
}

export const useMultiStreamSSE = (admissionsUrl, labsUrl, icuUrl, vitalsUrl, sepsisAlertsUrl, maxPatients = 20) => {
  const [patients, setPatients] = useState(() => demoMode ? createDemoPatients() : new Map());
  const [connectionStatus, setConnectionStatus] = useState(() => demoMode
    ? {
        admissions: 'connected',
        labs: 'connected',
        icu: 'connected',
        vitals: 'connected',
        sepsisAlerts: 'connected'
      }
    : {
        admissions: 'connecting',
        labs: 'connecting',
        icu: 'connecting',
        vitals: 'connecting',
        sepsisAlerts: 'connecting'
      });

  const admissionSourceRef = useRef(null);
  const labSourceRef = useRef(null);
  const icuSourceRef = useRef(null);
  const vitalsSourceRef = useRef(null);
  const sepsisAlertsSourceRef = useRef(null);
  const reconnectTimeoutsRef = useRef({ admissions: null, labs: null, icu: null, vitals: null, sepsisAlerts: null });
  const reconnectAttemptsRef = useRef({ admissions: 0, labs: 0, icu: 0, vitals: 0, sepsisAlerts: 0 });
  const [clinicalEventFeed, setClinicalEventFeed] = useState([]);

  useEffect(() => {
    if (demoMode) return undefined;

    const reconnectTimeouts = reconnectTimeoutsRef.current;

    // Connect to admissions stream
    const connectAdmissions = () => {
      setConnectionStatus(prev => ({ ...prev, admissions: 'connecting' }));

      const eventSource = new EventSource(admissionsUrl);
      admissionSourceRef.current = eventSource;

      eventSource.addEventListener('connected', () => {
        setConnectionStatus(prev => ({ ...prev, admissions: 'connected' }));
        reconnectAttemptsRef.current.admissions = 0;
      });

      eventSource.addEventListener('admission', (event) => {
        try {
          const admission = JSON.parse(event.data);
          admission._feedSummary = `Admission · ${admission.admission?.type || '—'} · ${admission.admission?.location || '—'}`;
          prependFeed(setClinicalEventFeed, makeFeedEntry('admission', admission));

          setPatients((prevPatients) => {
            const newPatients = new Map(prevPatients);
            const patientId = patientKey(admission.patient.subject_id);

            if (newPatients.has(patientId)) {
              // Add admission to existing patient
              const patientData = newPatients.get(patientId);
              newPatients.set(patientId, {
                ...patientData,
                admissions: [...patientData.admissions, admission].sort(
                  (a, b) => new Date(a.event_time) - new Date(b.event_time)
                ),
                dataClass: provenanceClass(admission) || patientData.dataClass,
                sourcePluginId: admission.provenance?.plugin_id || patientData.sourcePluginId,
              });
            } else {
              // Create new patient entry
              const newEntry = {
                patient: admission.patient,
                admissions: [admission],
                labs: [],
                icuStays: [],
                chartevents: {},
                sepsisAlerts: [],
                firstSeen: new Date(admission.event_time),
                dataClass: provenanceClass(admission),
                sourcePluginId: admission.provenance?.plugin_id ?? null,
              };

              // FIFO eviction if exceeding max patients
              if (newPatients.size >= maxPatients) {
                // Find oldest patient by firstSeen timestamp
                let oldestKey = null;
                let oldestTime = new Date();

                for (const [key, value] of newPatients.entries()) {
                  if (value.firstSeen < oldestTime) {
                    oldestTime = value.firstSeen;
                    oldestKey = key;
                  }
                }

                if (oldestKey) {
                  newPatients.delete(oldestKey);
                }
              }

              newPatients.set(patientId, newEntry);
            }

            return newPatients;
          });
        } catch (err) {
          console.error('Failed to parse admission event:', err);
        }
      });

      eventSource.onerror = (err) => {
        console.error('Admission stream error:', err);
        setConnectionStatus(prev => ({ ...prev, admissions: 'disconnected' }));
        eventSource.close();

        const delay = Math.min(
          1000 * Math.pow(2, reconnectAttemptsRef.current.admissions),
          30000
        );
        reconnectAttemptsRef.current.admissions += 1;
        reconnectTimeoutsRef.current.admissions = setTimeout(connectAdmissions, delay);
      };
    };

    // Connect to labs stream
    const connectLabs = () => {
      setConnectionStatus(prev => ({ ...prev, labs: 'connecting' }));

      const eventSource = new EventSource(labsUrl);
      labSourceRef.current = eventSource;

      eventSource.addEventListener('connected', () => {
        setConnectionStatus(prev => ({ ...prev, labs: 'connected' }));
        reconnectAttemptsRef.current.labs = 0;
      });

      eventSource.addEventListener('lab', (event) => {
        try {
          const lab = JSON.parse(event.data);
          lab._feedSummary = `Lab · ${lab.lab?.test_name || '—'} = ${lab.lab?.value_numeric ?? '—'} ${lab.lab?.unit || ''}`.trim();
          prependFeed(setClinicalEventFeed, makeFeedEntry('lab', lab));

          setPatients((prevPatients) => {
            const newPatients = new Map(prevPatients);
            const patientId = patientKey(lab.patient.subject_id);

            if (newPatients.has(patientId)) {
              // Add lab to existing patient
              const patientData = newPatients.get(patientId);
              const labId = lab.lab?.labevent_id;
              const already = labId
                && patientData.labs.some((l) => l.lab?.labevent_id === labId);
              const nextLabs = already
                ? patientData.labs
                : [...patientData.labs, lab].sort(
                  (a, b) => new Date(a.event_time) - new Date(b.event_time)
                );
              newPatients.set(patientId, {
                ...patientData,
                labs: nextLabs,
              });
            } else {
              // Handle late-arriving labs (before admission event)
              const newEntry = {
                patient: lab.patient,
                admissions: [],
                labs: [lab],
                icuStays: [],
                chartevents: {},
                sepsisAlerts: [],
                firstSeen: new Date(lab.event_time)
              };

              // FIFO eviction if exceeding max patients
              if (newPatients.size >= maxPatients) {
                let oldestKey = null;
                let oldestTime = new Date();

                for (const [key, value] of newPatients.entries()) {
                  if (value.firstSeen < oldestTime) {
                    oldestTime = value.firstSeen;
                    oldestKey = key;
                  }
                }

                if (oldestKey) {
                  newPatients.delete(oldestKey);
                }
              }

              newPatients.set(patientId, newEntry);
            }

            return newPatients;
          });
        } catch (err) {
          console.error('Failed to parse lab event:', err);
        }
      });

      eventSource.onerror = (err) => {
        console.error('Lab stream error:', err);
        setConnectionStatus(prev => ({ ...prev, labs: 'disconnected' }));
        eventSource.close();

        const delay = Math.min(
          1000 * Math.pow(2, reconnectAttemptsRef.current.labs),
          30000
        );
        reconnectAttemptsRef.current.labs += 1;
        reconnectTimeoutsRef.current.labs = setTimeout(connectLabs, delay);
      };
    };

    // Connect to ICU stream
    const connectICU = () => {
      setConnectionStatus(prev => ({ ...prev, icu: 'connecting' }));

      const eventSource = new EventSource(icuUrl);
      icuSourceRef.current = eventSource;

      eventSource.addEventListener('connected', () => {
        setConnectionStatus(prev => ({ ...prev, icu: 'connected' }));
        reconnectAttemptsRef.current.icu = 0;
      });

      eventSource.addEventListener('icu', (event) => {
        try {
          const icuAdmission = JSON.parse(event.data);
          icuAdmission._feedSummary = `ICU admission · ${icuAdmission.icu_stay?.first_careunit || 'ICU'}`;
          prependFeed(setClinicalEventFeed, makeFeedEntry('icu', icuAdmission));

          setPatients((prevPatients) => {
            const newPatients = new Map(prevPatients);
            const patientId = patientKey(icuAdmission.patient.subject_id);

            if (newPatients.has(patientId)) {
              // Add ICU stay to existing patient
              const patientData = newPatients.get(patientId);
              const existingStay = patientData.icuStays.find(
                stay => stay.stay_id === icuAdmission.icu_stay.stay_id
              );

              if (!existingStay) {
                newPatients.set(patientId, {
                  ...patientData,
                  icuStays: [...patientData.icuStays, {
                    stay_id: icuAdmission.icu_stay.stay_id,
                    intime: icuAdmission.icu_stay.intime,
                    outtime: icuAdmission.icu_stay.outtime,
                    careunit: icuAdmission.icu_stay.first_careunit || icuAdmission.icu_stay.last_careunit,
                    first_careunit: icuAdmission.icu_stay.first_careunit,
                    last_careunit: icuAdmission.icu_stay.last_careunit,
                    los_days: icuAdmission.icu_stay.los_days,
                    status: icuAdmission.icu_stay.status
                  }]
                });
              }
            } else {
              // Create new patient entry for ICU admission
              const newEntry = {
                patient: icuAdmission.patient,
                admissions: [],
                labs: [],
                icuStays: [{
                  stay_id: icuAdmission.icu_stay.stay_id,
                  intime: icuAdmission.icu_stay.intime,
                  outtime: icuAdmission.icu_stay.outtime,
                  careunit: icuAdmission.icu_stay.first_careunit || icuAdmission.icu_stay.last_careunit,
                  first_careunit: icuAdmission.icu_stay.first_careunit,
                  last_careunit: icuAdmission.icu_stay.last_careunit,
                  los_days: icuAdmission.icu_stay.los_days,
                  status: icuAdmission.icu_stay.status
                }],
                chartevents: {},
                sepsisAlerts: [],
                firstSeen: new Date(icuAdmission.event_time)
              };

              // FIFO eviction if exceeding max patients
              if (newPatients.size >= maxPatients) {
                let oldestKey = null;
                let oldestTime = new Date();

                for (const [key, value] of newPatients.entries()) {
                  if (value.firstSeen < oldestTime) {
                    oldestTime = value.firstSeen;
                    oldestKey = key;
                  }
                }

                if (oldestKey) {
                  newPatients.delete(oldestKey);
                }
              }

              newPatients.set(patientId, newEntry);
            }

            return newPatients;
          });
        } catch (err) {
          console.error('Failed to parse ICU event:', err);
        }
      });

      eventSource.onerror = (err) => {
        console.error('ICU stream error:', err);
        setConnectionStatus(prev => ({ ...prev, icu: 'disconnected' }));
        eventSource.close();

        const delay = Math.min(
          1000 * Math.pow(2, reconnectAttemptsRef.current.icu),
          30000
        );
        reconnectAttemptsRef.current.icu += 1;
        reconnectTimeoutsRef.current.icu = setTimeout(connectICU, delay);
      };
    };

    // Connect to vitals stream
    const connectVitals = () => {
      setConnectionStatus(prev => ({ ...prev, vitals: 'connecting' }));

      const eventSource = new EventSource(vitalsUrl);
      vitalsSourceRef.current = eventSource;

      eventSource.addEventListener('connected', () => {
        setConnectionStatus(prev => ({ ...prev, vitals: 'connected' }));
        reconnectAttemptsRef.current.vitals = 0;
        backfillRecent('/api/vitals', mergeCharteventIntoMap, setPatients, maxPatients);
      });

      eventSource.addEventListener('chartevent', (event) => {
        try {
          const charteventData = JSON.parse(event.data);
          const ce = charteventData.chartevent;
          charteventData._feedSummary = `Vitals · ${ce?.label || '—'} = ${ce?.value_numeric ?? '—'} ${ce?.unit || ''}`.trim();
          prependFeed(setClinicalEventFeed, makeFeedEntry('vitals', charteventData));

          setPatients((prevPatients) => {
            const newPatients = new Map(prevPatients);
            mergeCharteventIntoMap(newPatients, charteventData, maxPatients);
            return newPatients;
          });
        } catch (err) {
          console.error('Failed to parse chartevent:', err);
        }
      });

      eventSource.onerror = (err) => {
        console.error('Vitals stream error:', err);
        setConnectionStatus(prev => ({ ...prev, vitals: 'disconnected' }));
        eventSource.close();

        const delay = Math.min(
          1000 * Math.pow(2, reconnectAttemptsRef.current.vitals),
          30000
        );
        reconnectAttemptsRef.current.vitals += 1;
        reconnectTimeoutsRef.current.vitals = setTimeout(connectVitals, delay);
      };
    };

    // Connect to sepsis alerts stream
    const connectSepsisAlerts = () => {
      setConnectionStatus(prev => ({ ...prev, sepsisAlerts: 'connecting' }));

      const eventSource = new EventSource(sepsisAlertsUrl);
      sepsisAlertsSourceRef.current = eventSource;

      eventSource.addEventListener('connected', () => {
        setConnectionStatus(prev => ({ ...prev, sepsisAlerts: 'connected' }));
        reconnectAttemptsRef.current.sepsisAlerts = 0;
      });

      eventSource.addEventListener('sepsis-alert', (event) => {
        try {
          const alert = JSON.parse(event.data);
          const pct = alert.prediction?.sepsis_probability;
          alert._feedSummary = `Sepsis alert · ${pct != null ? `${(pct * 100).toFixed(1)}%` : '—'} · ${alert.prediction?.risk_level || '—'}`;
          prependFeed(setClinicalEventFeed, makeFeedEntry('sepsis_alert', alert));

          setPatients((prevPatients) => {
            const newPatients = new Map(prevPatients);
            const patientId = patientKey(alert.patient.subject_id);

            if (newPatients.has(patientId)) {
              const patientData = newPatients.get(patientId);
              const alertKey = `${alert.event_time}|${alert.admission?.hadm_id || ''}`;
              const exists = patientData.sepsisAlerts.some(
                (a) => `${a.event_time}|${a.admission?.hadm_id || ''}` === alertKey
              );
              const nextAlerts = exists
                ? patientData.sepsisAlerts
                : [...patientData.sepsisAlerts, alert].sort(
                  (a, b) => new Date(a.event_time) - new Date(b.event_time)
                );
              newPatients.set(patientId, {
                ...patientData,
                sepsisAlerts: nextAlerts,
                dataClass: provenanceClass(alert) || patientData.dataClass,
              });
            } else {
              // Create new patient entry for sepsis alert
              const newEntry = {
                patient: alert.patient,
                admissions: [],
                labs: [],
                icuStays: [],
                chartevents: {},
                sepsisAlerts: [alert],
                firstSeen: new Date(alert.event_time)
              };

              // FIFO eviction if exceeding max patients
              if (newPatients.size >= maxPatients) {
                let oldestKey = null;
                let oldestTime = new Date();

                for (const [key, value] of newPatients.entries()) {
                  if (value.firstSeen < oldestTime) {
                    oldestTime = value.firstSeen;
                    oldestKey = key;
                  }
                }

                if (oldestKey) {
                  newPatients.delete(oldestKey);
                }
              }

              newPatients.set(patientId, newEntry);
            }

            return newPatients;
          });
        } catch (err) {
          console.error('Failed to parse sepsis alert event:', err);
        }
      });

      eventSource.onerror = (err) => {
        console.error('Sepsis alerts stream error:', err);
        setConnectionStatus(prev => ({ ...prev, sepsisAlerts: 'disconnected' }));
        eventSource.close();

        const delay = Math.min(
          1000 * Math.pow(2, reconnectAttemptsRef.current.sepsisAlerts),
          30000
        );
        reconnectAttemptsRef.current.sepsisAlerts += 1;
        reconnectTimeoutsRef.current.sepsisAlerts = setTimeout(connectSepsisAlerts, delay);
      };
    };

    // Initial connections
    connectAdmissions();
    connectLabs();
    connectICU();
    connectVitals();
    connectSepsisAlerts();

    const vitalsPoll = setInterval(() => {
      backfillRecent('/api/vitals', mergeCharteventIntoMap, setPatients, maxPatients);
    }, 3000);

    // Cleanup on unmount
    return () => {
      clearInterval(vitalsPoll);
      if (admissionSourceRef.current) {
        admissionSourceRef.current.close();
      }
      if (labSourceRef.current) {
        labSourceRef.current.close();
      }
      if (icuSourceRef.current) {
        icuSourceRef.current.close();
      }
      if (vitalsSourceRef.current) {
        vitalsSourceRef.current.close();
      }
      if (sepsisAlertsSourceRef.current) {
        sepsisAlertsSourceRef.current.close();
      }
      if (reconnectTimeouts.admissions) {
        clearTimeout(reconnectTimeouts.admissions);
      }
      if (reconnectTimeouts.labs) {
        clearTimeout(reconnectTimeouts.labs);
      }
      if (reconnectTimeouts.icu) {
        clearTimeout(reconnectTimeouts.icu);
      }
      if (reconnectTimeouts.vitals) {
        clearTimeout(reconnectTimeouts.vitals);
      }
      if (reconnectTimeouts.sepsisAlerts) {
        clearTimeout(reconnectTimeouts.sepsisAlerts);
      }
    };
  }, [admissionsUrl, labsUrl, icuUrl, vitalsUrl, sepsisAlertsUrl, maxPatients]);

  // Function to clear all patient data
  const clearPatients = () => {
    setPatients(demoMode ? createDemoPatients() : new Map());
    setClinicalEventFeed([]);
  };

  // Convert Map to Array for rendering
  const patientArray = Array.from(patients.values())
    .filter((p) => patientKey(p?.patient?.subject_id))
    .sort((a, b) => b.firstSeen - a.firstSeen);

  return {
    patients: patientArray,
    patientMap: patients,
    connectionStatus,
    clinicalEventFeed,
    clearPatients,
  };
};
