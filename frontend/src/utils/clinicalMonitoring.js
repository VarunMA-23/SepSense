/** Map streaming chartevents to canonical clinical channels (no invented values). */

export const VITAL_CHANNELS = [
  {
    key: 'heart_rate',
    itemIds: new Set([220045]),
    labels: ['heart rate'],
    short: 'HR',
    unit: 'bpm',
  },
  {
    key: 'sbp',
    itemIds: new Set([220179, 220050]),
    labels: ['non invasive blood pressure systolic'],
    short: 'SBP',
    unit: 'mmHg',
  },
  {
    key: 'dbp',
    itemIds: new Set([220180, 220051]),
    labels: ['non invasive blood pressure diastolic'],
    short: 'DBP',
    unit: 'mmHg',
  },
  {
    key: 'map',
    itemIds: new Set([220052]),
    labels: ['arterial blood pressure mean', 'mean arterial pressure'],
    short: 'MAP',
    unit: 'mmHg',
  },
  {
    key: 'spo2',
    itemIds: new Set([220277]),
    labels: ['o2 saturation pulseoxymetry', 'spo2', 'o2 saturation'],
    short: 'SpO₂',
    unit: '%',
  },
  {
    key: 'resp_rate',
    itemIds: new Set([220210]),
    labels: ['respiratory rate'],
    short: 'RR',
    unit: '/min',
  },
  {
    key: 'temperature',
    itemIds: new Set([223761, 223762]),
    labels: ['temperature fahrenheit', 'temperature'],
    short: 'Temp',
    unit: '°F',
  },
  {
    key: 'gcs',
    itemIds: new Set([223901, 220739]),
    labels: ['gcs total'],
    short: 'GCS',
    unit: '',
  },
];

const LOCATION_STAGES = [
  { id: 'er', label: 'Emergency Room' },
  { id: 'assessment', label: 'Assessment' },
  { id: 'observation', label: 'Observation' },
  { id: 'ward', label: 'Ward' },
  { id: 'icu', label: 'ICU' },
  { id: 'discharged', label: 'Discharged' },
];

function normalizeLabel(label) {
  return (label || '').toLowerCase().trim();
}

function resolveChannel(itemid, label) {
  const id = Number(itemid);
  for (const ch of VITAL_CHANNELS) {
    if (ch.itemIds.has(id)) return ch;
    if (ch.labels.includes(normalizeLabel(label))) return ch;
  }
  return null;
}

/** Aggregate chartevents into canonical vital series. */
export function buildVitalSeries(chartevents = {}) {
  const byKey = {};
  for (const ch of VITAL_CHANNELS) {
    byKey[ch.key] = { ...ch, points: [] };
  }

  Object.entries(chartevents).forEach(([itemid, block]) => {
    const channel = resolveChannel(itemid, block.label);
    if (!channel) return;
    (block.values || []).forEach((pt) => {
      if (pt.value_numeric == null) return;
      byKey[channel.key].points.push({
        time: pt.time,
        value: pt.value_numeric,
        unit: block.unit || channel.unit,
      });
    });
  });

  Object.values(byKey).forEach((entry) => {
    entry.points.sort((a, b) => new Date(a.time) - new Date(b.time));
    const deduped = [];
    const seen = new Set();
    entry.points.forEach((p) => {
      const k = `${p.time}|${p.value}`;
      if (seen.has(k)) return;
      seen.add(k);
      deduped.push(p);
    });
    entry.points = deduped;
    const latest = deduped[deduped.length - 1];
    entry.latest = latest
      ? { value: latest.value, unit: latest.unit || entry.unit, time: latest.time }
      : null;
  });

  return byKey;
}

export function latestLabByTest(labs = []) {
  const map = new Map();
  labs.forEach((lab) => {
    const name = lab.lab?.test_name;
    if (!name) return;
    const prev = map.get(name);
    if (!prev || new Date(lab.event_time) > new Date(prev.event_time)) {
      map.set(name, lab);
    }
  });
  return Array.from(map.values()).sort(
    (a, b) => new Date(b.event_time) - new Date(a.event_time)
  );
}

export function getLatestRisk(sepsisAlerts = []) {
  if (!sepsisAlerts.length) return null;
  const sorted = [...sepsisAlerts].sort(
    (a, b) => new Date(b.event_time) - new Date(a.event_time)
  );
  const top = sorted[0];
  return {
    probability: top.prediction?.sepsis_probability,
    riskLevel: top.prediction?.risk_level,
    sofa: top.prediction?.sofa_score,
    time: top.event_time,
  };
}

export function isElevatedRisk(alert) {
  if (!alert?.riskLevel) return false;
  return ['MEDIUM', 'HIGH', 'CRITICAL'].includes(alert.riskLevel);
}

/**
 * Infer care location from admission / ICU / discharge events only.
 */
export function resolvePatientLocation(patient) {
  const admissions = [...(patient.admissions || [])].sort(
    (a, b) => new Date(b.event_time) - new Date(a.event_time)
  );
  const icuStays = [...(patient.icuStays || [])].sort(
    (a, b) => new Date(b.intime || 0) - new Date(a.intime || 0)
  );

  const latestAdm = admissions[0];
  const latestIcu = icuStays[0];

  if (latestAdm?.discharge?.time) {
    return { stageId: 'discharged', label: 'Discharged', source: 'discharge', at: latestAdm.discharge.time };
  }

  if (latestIcu && (!latestIcu.outtime || latestIcu.status === 'ACTIVE')) {
    const unit = latestIcu.careunit || latestIcu.first_careunit || 'ICU';
    return { stageId: 'icu', label: unit.includes('ICU') ? 'ICU' : `ICU · ${unit}`, source: 'icu_admission', at: latestIcu.intime };
  }

  if (!latestAdm) {
    return { stageId: null, label: 'Location unavailable', source: null, at: null };
  }

  const loc = (latestAdm.admission?.location || '').toUpperCase();
  const type = (latestAdm.admission?.type || '').toUpperCase();

  if (loc.includes('EMERGENCY') || type === 'EMERGENCY') {
    return { stageId: 'er', label: 'Emergency Room', source: 'admission', at: latestAdm.event_time };
  }
  if (loc.includes('OBSERV')) {
    return { stageId: 'observation', label: 'Observation', source: 'admission', at: latestAdm.event_time };
  }
  if (loc.includes('WARD') || loc.includes('MEDICAL')) {
    return { stageId: 'ward', label: 'Ward', source: 'admission', at: latestAdm.event_time };
  }
  if (latestAdm.admission?.location) {
    return { stageId: 'assessment', label: latestAdm.admission.location, source: 'admission', at: latestAdm.event_time };
  }

  return { stageId: 'assessment', label: 'Assessment', source: 'admission', at: latestAdm.event_time };
}

export { LOCATION_STAGES };

export function provenanceLabel(dataClass) {
  if (!dataClass) return 'UNKNOWN';
  return dataClass.toUpperCase();
}

export function formatClinicalTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    month: 'short',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  });
}

export function patientLastEventTime(patient) {
  const times = [];
  patient.admissions?.forEach((e) => times.push(e.event_time));
  patient.labs?.forEach((e) => times.push(e.event_time));
  patient.sepsisAlerts?.forEach((e) => times.push(e.event_time));
  patient.icuStays?.forEach((s) => {
    if (s.intime) times.push(s.intime);
  });
  Object.values(patient.chartevents || {}).forEach((block) => {
    block.values?.forEach((v) => times.push(v.time));
  });
  if (!times.length) return null;
  return times.reduce((max, t) => (new Date(t) > new Date(max) ? t : max));
}

export function filterPointsInWindow(points, windowMs, endTime) {
  if (!points?.length) return [];
  const end = endTime ? new Date(endTime).getTime() : Date.now();
  const start = end - windowMs;
  return points.filter((p) => {
    const t = new Date(p.time).getTime();
    return t >= start && t <= end;
  });
}