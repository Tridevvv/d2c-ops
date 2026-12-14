"use client";

import { useEffect, useState } from "react";
import type { CSSProperties } from "react";

export type Activity = { sequence: number; node: keyof typeof events; recorded_at: string };

const stations = {
  supervisor: { name: "Supervisor", short: "Supervisor", x: 12, y: 51, color: "#226853" },
  shopify: { name: "Shopify Agent", short: "Shopify", x: 39, y: 22, color: "#517949" },
  backend: { name: "Backend Monitoring Agent", short: "Monitoring", x: 39, y: 78, color: "#35657d" },
  order: { name: "Order Management Agent", short: "Orders", x: 64, y: 51, color: "#725a90" },
  operator: { name: "Human review", short: "Review", x: 88, y: 51, color: "#926037" },
};
type Station = keyof typeof stations;
type Route = [Station, Station];
const events: Record<string, { label: string; routes: Route[] }> = {
  supervisor: { label: "Supervisor requested order and service evidence.", routes: [["supervisor", "shopify"], ["supervisor", "backend"]] },
  shopify: { label: "Shopify returned order evidence to Order Management.", routes: [["shopify", "order"]] },
  backend: { label: "Backend Monitoring returned its health finding to Order Management.", routes: [["backend", "order"]] },
  order_management: { label: "Order Management classified the case.", routes: [] },
  approval_requested: { label: "Order Management sent the proposal to human review.", routes: [["order", "operator"]] },
  review: { label: "The operator returned a decision to the workflow.", routes: [["operator", "order"]] },
  ticket: { label: "The workflow recorded the approved ticket.", routes: [["order", "operator"]] },
};
const paths: Route[] = [
  ["supervisor", "shopify"], ["supervisor", "backend"], ["shopify", "order"],
  ["backend", "order"], ["order", "operator"],
];

function move([from, to]: Route, positionAtEnd = false) {
  const start = positionAtEnd ? stations[to] : stations[from];
  const end = stations[to];
  return {
    "--from-x": `${start.x}%`, "--from-y": `${start.y}%`,
    "--to-x": `${end.x}%`, "--to-y": `${end.y}%`,
  } as CSSProperties;
}

function Path({ route }: { route: Route }) {
  const [a, b] = route.map((key) => stations[key]);
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  // A viewBox keeps the drawn links aligned with the worker coordinates at every width.
  return <path d={`M ${a.x} ${a.y} L ${a.x + dx} ${a.y + dy}`} />;
}

export default function Factory({ name, activity }: { name?: string; activity: Activity[] }) {
  const [cursor, setCursor] = useState<number | null>(null);
  const [playing, setPlaying] = useState(false);
  const active = cursor === null ? null : activity[cursor];
  const record = active ? events[active.node] : undefined;

  useEffect(() => {
    if (!playing || cursor === null) return;
    const timer = window.setTimeout(() => {
      if (cursor + 1 < activity.length) setCursor(cursor + 1);
      else setPlaying(false);
    }, 950);
    return () => window.clearTimeout(timer);
  }, [activity.length, cursor, playing]);

  function replay() {
    setCursor(0);
    setPlaying(true);
  }

  return <section className="panel factory">
    <div className="panel-heading">
      <div><h2>Agent factory</h2><p>{name ? `Recorded activity for ${name}` : "Select a case to view its handoffs."}</p></div>
      <div className="factory-actions">
        {playing && <button onClick={() => setPlaying(false)}>Pause</button>}
        <button disabled={!activity.length} onClick={replay}>Replay handoffs</button>
      </div>
    </div>
    <div className="factory-map" role="group" aria-label="Workflow stations">
      <svg className="factory-paths" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
        {paths.map(route => <Path key={route.join("-")} route={route} />)}
      </svg>
      {Object.entries(stations).map(([id, station]) => <div
        className="station"
        key={id}
        style={{ left: `${station.x}%`, top: `${station.y}%`, "--station-color": station.color } as CSSProperties}
      >
        <span className="building" aria-hidden="true"><span /><span /><span /></span>
        <span className="station-label" title={station.name}>{station.short}</span>
      </div>)}
      {record?.routes.map(route => <div key={`${active?.sequence}-${route.join("-")}`}
        aria-hidden="true" className={`factory-worker ${playing ? "walking" : ""}`}
        style={move(route, !playing)} />)}
    </div>
    <div className="factory-history">
      {name && !activity.length && <p>Waiting for recorded workflow activity. Cases created before this update have no trace.</p>}
      {record && <p className="factory-current" aria-live="polite">{record.label}</p>}
      {!!activity.length && <ol aria-label="Recorded handoffs">
        {activity.map((event, index) => {
          const action = events[event.node];
          if (!action) return null;
          return <li key={event.sequence}>
            <button aria-pressed={cursor === index} onClick={() => { setPlaying(false); setCursor(index); }}>
              {action.label}
            </button>
          </li>;
        })}
      </ol>}
    </div>
  </section>;
}
