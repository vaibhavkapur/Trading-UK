import { useId, useState } from 'react';
import type { PointerEvent as ReactPointerEvent } from 'react';

export interface BarDatum {
  key: string;
  label: string;
  /** geometry only; the printed figure is `display` and comes straight from the formatter */
  value: number;
  display: string;
  note?: string;
}

export interface BarListProps {
  title: string;
  /** what the bar length encodes, with its unit, e.g. "% of NAV" */
  measure: string;
  data: BarDatum[];
  /** fixed scale maximum (same unit as `value`); default = max |value| (and the marker) */
  max?: number;
  /** a reference line such as a limit */
  marker?: { value: number; label: string };
  /** bars grow left (negative) and right (positive) from a zero line */
  diverging?: boolean;
  /** flag rows that exceed the marker with text, not just position */
  flagOverMarker?: string;
}

/**
 * Horizontal bar list. One measure, one hue (two for a signed measure), every bar directly
 * labelled with the formatted API value, so the chart is readable without colour or hover.
 */
export function BarList({ title, measure, data, max, marker, diverging, flagOverMarker }: BarListProps) {
  const captionId = useId();
  const peak = Math.max(max ?? 0, marker?.value ?? 0, ...data.map((d) => Math.abs(d.value)), 0);
  const scale = peak > 0 ? peak * (max ? 1 : 1.08) : 1;
  const pct = (v: number) => `${Math.min(Math.abs(v) / scale, 1) * (diverging ? 50 : 100)}%`;
  return (
    <figure className="chart" aria-labelledby={captionId}>
      <figcaption id={captionId}>
        <span className="chart-title">{title}</span> <span className="muted">— bar length: {measure}</span>
      </figcaption>
      <ul className={`bars${diverging ? ' bars-diverging' : ''}`}>
        {data.map((d) => {
          const over = marker !== undefined && Math.abs(d.value) > marker.value;
          return (
            <li key={d.key} title={`${d.label}: ${d.display}${d.note ? ` — ${d.note}` : ''}`}>
              <span className="bar-label">{d.label}</span>
              <span className="bar-track" aria-hidden="true">
                {diverging ? <span className="bar-zero" /> : null}
                <span
                  className={`bar-fill${d.value < 0 ? ' bar-neg' : ''}`}
                  style={diverging
                    ? (d.value < 0 ? { right: '50%', width: pct(d.value) } : { left: '50%', width: pct(d.value) })
                    : { left: 0, width: pct(d.value) }}
                />
                {marker ? <span className="bar-marker" style={{ left: `${Math.min(marker.value / scale, 1) * 100}%` }} /> : null}
              </span>
              <span className="bar-value num">
                {d.display}
                {over && flagOverMarker ? <strong className="bar-flag"> <span aria-hidden="true">✕</span> {flagOverMarker}</strong> : null}
              </span>
            </li>
          );
        })}
      </ul>
      {marker ? (
        <p className="chart-legend"><span className="bar-marker-key" aria-hidden="true" /> {marker.label}</p>
      ) : null}
      {diverging ? (
        <p className="chart-legend">
          <span className="swatch swatch-neg" aria-hidden="true" /> negative (left of zero){' '}
          <span className="swatch swatch-pos" aria-hidden="true" /> positive (right of zero)
        </p>
      ) : null}
    </figure>
  );
}

export interface LinePoint {
  label: string;
  value: number;
  display: string;
}

/** Single-series line with a hover / focus readout. The series is named by the title; no legend needed. */
export function LineChart({ title, measure, points }: { title: string; measure: string; points: LinePoint[] }) {
  const captionId = useId();
  const [active, setActive] = useState<number | null>(null);
  if (points.length < 2) return null;
  const width = 640;
  const height = 160;
  const pad = { l: 8, r: 8, t: 10, b: 10 };
  const values = points.map((p) => p.value);
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const span = hi - lo || 1;
  const x = (i: number) => pad.l + (i / (points.length - 1)) * (width - pad.l - pad.r);
  const y = (v: number) => pad.t + (1 - (v - lo) / span) * (height - pad.t - pad.b);
  const path = points.map((p, i) => `${i === 0 ? 'M' : 'L'}${x(i).toFixed(1)},${y(p.value).toFixed(1)}`).join(' ');
  const first = points[0]!;
  const last = points[points.length - 1]!;
  const loPoint = points[values.indexOf(lo)]!;
  const hiPoint = points[values.indexOf(hi)]!;
  const shown = active !== null ? points[active] : undefined;

  function onMove(event: ReactPointerEvent<SVGSVGElement>) {
    const rect = event.currentTarget.getBoundingClientRect();
    if (rect.width === 0) return;
    const ratio = (event.clientX - rect.left) / rect.width;
    const index = Math.round(ratio * (points.length - 1));
    setActive(Math.min(Math.max(index, 0), points.length - 1));
  }

  return (
    <figure className="chart" aria-labelledby={captionId}>
      <figcaption id={captionId}>
        <span className="chart-title">{title}</span> <span className="muted">— {measure}</span>
      </figcaption>
      <svg
        className="line-chart"
        viewBox={`0 0 ${width} ${height}`}
        preserveAspectRatio="none"
        role="img"
        aria-label={`${title}: ${points.length} points from ${first.label} (${first.display}) to ${last.label} (${last.display}); low ${loPoint.display}, high ${hiPoint.display}.`}
        onPointerMove={onMove}
        onPointerLeave={() => setActive(null)}
      >
        <line className="line-grid" x1={pad.l} x2={width - pad.r} y1={y(first.value)} y2={y(first.value)} />
        <path className="line-series" d={path} />
        {shown && active !== null ? (
          <>
            <line className="line-cross" x1={x(active)} x2={x(active)} y1={pad.t} y2={height - pad.b} />
            <circle className="line-dot" cx={x(active)} cy={y(shown.value)} r={4} />
          </>
        ) : null}
      </svg>
      <p className="chart-legend num" aria-hidden={shown ? undefined : true}>
        {shown ? <>{shown.label}: <strong>{shown.display}</strong></> : <>Hover the line to read a point.</>}
      </p>
      <dl className="chart-summary">
        <div><dt>Start ({first.label})</dt><dd className="num">{first.display}</dd></div>
        <div><dt>End ({last.label})</dt><dd className="num">{last.display}</dd></div>
        <div><dt>Low ({loPoint.label})</dt><dd className="num">{loPoint.display}</dd></div>
        <div><dt>High ({hiPoint.label})</dt><dd className="num">{hiPoint.display}</dd></div>
      </dl>
    </figure>
  );
}
