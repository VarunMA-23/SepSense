import { useEffect, useRef, useState } from 'react';
import * as d3 from 'd3';
import {
  filterPointsInWindow,
  formatClinicalTime,
  parseClinicalTime,
} from '../../utils/clinicalMonitoring';

const MARGIN = { top: 8, right: 12, bottom: 22, left: 36 };

export function VitalTrendChart({
  title,
  unit,
  points = [],
  windowMinutes = 120,
  endTime = null,
  height = 120,
  color = 'var(--mon-accent)',
}) {
  const svgRef = useRef(null);
  const wrapRef = useRef(null);
  const hasAnimatedRef = useRef(false);
  const [width, setWidth] = useState(280);
  const [tooltip, setTooltip] = useState(null);

  useEffect(() => {
    if (!wrapRef.current) return undefined;
    const ro = new ResizeObserver(([entry]) => {
      setWidth(Math.max(160, entry.contentRect.width));
    });
    ro.observe(wrapRef.current);
    return () => ro.disconnect();
  }, []);

  useEffect(() => {
    const svg = d3.select(svgRef.current);
    svg.selectAll('*').remove();
    const innerW = width - MARGIN.left - MARGIN.right;
    const innerH = height - MARGIN.top - MARGIN.bottom;
    if (innerW <= 0) return;

    const g = svg
      .attr('width', width)
      .attr('height', height)
      .append('g')
      .attr('transform', `translate(${MARGIN.left},${MARGIN.top})`);

    const windowed = filterPointsInWindow(points, windowMinutes * 60 * 1000, endTime);

    if (!windowed.length) {
      g.append('text')
        .attr('x', innerW / 2)
        .attr('y', innerH / 2)
        .attr('text-anchor', 'middle')
        .attr('fill', 'var(--mon-muted)')
        .attr('font-size', 11)
        .text('No data in range');
      return;
    }

    const x = d3
      .scaleTime()
      .domain(
        d3.extent(windowed, (d) => {
          const t = parseClinicalTime(d.time);
          return Number.isNaN(t) ? new Date(0) : new Date(t);
        })
      )
      .range([0, innerW]);

    const yExtent = d3.extent(windowed, (d) => d.value);
    const pad = (yExtent[1] - yExtent[0]) * 0.1 || 1;
    const y = d3
      .scaleLinear()
      .domain([yExtent[0] - pad, yExtent[1] + pad])
      .nice()
      .range([innerH, 0]);

    g.append('g')
      .attr('transform', `translate(0,${innerH})`)
      .call(
        d3.axisBottom(x).ticks(4).tickFormat(d3.timeFormat('%H:%M'))
      )
      .call((sel) => sel.selectAll('text').attr('fill', 'var(--mon-muted)'))
      .call((sel) => sel.selectAll('line, path').attr('stroke', 'var(--mon-grid)'));

    g.append('g')
      .call(d3.axisLeft(y).ticks(4))
      .call((sel) => sel.selectAll('text').attr('fill', 'var(--mon-muted)'))
      .call((sel) => sel.selectAll('line, path').attr('stroke', 'var(--mon-grid)'));

    const line = d3
      .line()
      .x((d) => {
        const t = parseClinicalTime(d.time);
        return Number.isNaN(t) ? 0 : x(new Date(t));
      })
      .y((d) => y(d.value))
      .defined((d) => d.value != null && !Number.isNaN(parseClinicalTime(d.time)));

    const path = g
      .append('path')
      .datum(windowed)
      .attr('fill', 'none')
      .attr('stroke', color)
      .attr('stroke-width', 1.75)
      .attr('d', line);

    if (hasAnimatedRef.current) {
      path.attr('stroke-dasharray', 'none').attr('stroke-dashoffset', 0);
    } else {
      const totalLength = path.node()?.getTotalLength?.() || 0;
      path
        .attr('stroke-dasharray', `${totalLength} ${totalLength}`)
        .attr('stroke-dashoffset', totalLength)
        .transition()
        .duration(320)
        .ease(d3.easeCubicOut)
        .attr('stroke-dashoffset', 0)
        .on('end', () => {
          hasAnimatedRef.current = true;
        });
    }

    g.selectAll('circle.pt')
      .data(windowed)
      .join('circle')
      .attr('class', 'pt')
      .attr('cx', (d) => {
        const t = parseClinicalTime(d.time);
        return Number.isNaN(t) ? 0 : x(new Date(t));
      })
      .attr('cy', (d) => y(d.value))
      .attr('r', 3)
      .attr('fill', color)
      .attr('stroke', 'var(--mon-surface)')
      .attr('stroke-width', 1)
      .style('cursor', 'crosshair')
      .on('mouseenter', (_, d) => {
        const t = parseClinicalTime(d.time);
        setTooltip({
          x: (Number.isNaN(t) ? 0 : x(new Date(t))) + MARGIN.left,
          y: y(d.value) + MARGIN.top,
          label: `${d.value}${unit ? ` ${unit}` : ''}`,
          time: formatClinicalTime(d.time),
        });
      })
      .on('mouseleave', () => setTooltip(null));
  }, [points, windowMinutes, endTime, width, height, color, unit]);

  return (
    <div className="vital-trend-chart" ref={wrapRef}>
      <div className="vital-trend-head">
        <span className="vital-trend-title">{title}</span>
        {unit ? <span className="vital-trend-unit">{unit}</span> : null}
      </div>
      <svg ref={svgRef} className="vital-trend-svg" role="img" aria-label={`${title} trend`} />
      {tooltip ? (
        <div
          className="vital-trend-tooltip"
          style={{ left: tooltip.x, top: Math.max(0, tooltip.y - 36) }}
        >
          <strong>{tooltip.label}</strong>
          <span>{tooltip.time}</span>
        </div>
      ) : null}
    </div>
  );
}