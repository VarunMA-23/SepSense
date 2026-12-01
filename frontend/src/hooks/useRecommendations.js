import { useCallback, useEffect, useState } from 'react';
import { apiUrl } from '../config/api';
import { createDemoRecommendations, demoMode } from '../data/demoData';

export const useRecommendations = () => {
  const [recommendations, setRecommendations] = useState(() => demoMode ? createDemoRecommendations() : []);
  const [isConnected, setIsConnected] = useState(demoMode);
  const [error, setError] = useState(null);

  useEffect(() => {
    if (demoMode) return undefined;

    let active = true;

    const refresh = () => {
      fetch(apiUrl('/api/clinical-recommendations'))
        .then((response) => {
          if (!response.ok) throw new Error(`HTTP ${response.status}`);
          return response.json();
        })
        .then((data) => {
          if (!active) return;
          setRecommendations(data);
          setIsConnected(true);
          setError(null);
        })
        .catch((err) => {
          if (!active) return;
          setIsConnected(false);
          setError(err);
        });
    };

    refresh();
    const interval = setInterval(refresh, 10_000);

    return () => {
      active = false;
      clearInterval(interval);
    };
  }, []);

  const getRecommendationForAlert = useCallback(
    (subjectId, alertTime) =>
      recommendations.find(
        (recommendation) =>
          recommendation.sepsis_alert?.subject_id === subjectId &&
          Math.abs(new Date(recommendation.sepsis_alert.alert_time) - new Date(alertTime)) < 60000
      ),
    [recommendations]
  );

  return { recommendations, isConnected, error, getRecommendationForAlert };
};
