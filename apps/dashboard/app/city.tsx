"use client";

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import type { CSSProperties } from "react";
import dynamic from "next/dynamic";
import type { Theme } from "./themes";

function UnavailableWorld({ onReady }: { onReady: (value: boolean) => void }) {
  useEffect(() => { onReady(false); }, [onReady]);
  return null;
}

const WorldRenderer = dynamic(
  () => import("./godot-renderer").catch(() => ({ default: UnavailableWorld })),
  { ssr: false },
);

export type Activity = { sequence: number; node: string; recorded_at: string };
type Point = { x: number; y: number };

export const stations = {
  supervisor: { name: "Supervisor", building: "spire", wide: { x: 18, y: 44 }, compact: { x: 24, y: 32 }, color: "#6affed" },
  shopify: { name: "Shopify Agent", building: "market", wide: { x: 43, y: 30 }, compact: { x: 76, y: 32 }, color: "#a5f6a5" },
  backend: { name: "Backend Monitoring", building: "datacenter", wide: { x: 42, y: 73 }, compact: { x: 24, y: 54 }, color: "#a8bdff" },
  order: { name: "Order Management", building: "terminal", wide: { x: 66, y: 50 }, compact: { x: 76, y: 54 }, color: "#ffbf7c" },
  support: { name: "Customer Support", building: "support", wide: { x: 62, y: 76 }, compact: { x: 24, y: 78 }, color: "#72d8ff" },
  web: { name: "Web Application", building: "web", wide: { x: 77, y: 28 }, compact: { x: 50, y: 16 }, color: "#d5a0ff" },
  mobile: { name: "Mobile Application", building: "mobile", wide: { x: 86, y: 47 }, compact: { x: 50, y: 42 }, color: "#75d7ff" },
  operator: { name: "Human Review", building: "hall", wide: { x: 86, y: 72 }, compact: { x: 75, y: 78 }, color: "#ffacdf" },
} as const;

export type Station = keyof typeof stations;
export const agentStations = (Object.keys(stations) as Station[]).filter(id => id !== "operator");
type Route = [Station, Station];
export type Workload = {
  title: string;
  description: string;
  at: string;
  from: Station;
  to: Station;
  source: string;
};

const steps: Record<string, { title: string; description: string; routes: Route[] }> = {
  supervisor: { title: "Evidence request", description: "The Supervisor dispatched requests for order and service evidence.", routes: [["supervisor", "shopify"], ["supervisor", "backend"]] },
  shopify: { title: "Shopify evidence", description: "The Shopify Agent submitted its order finding.", routes: [["shopify", "order"]] },
  backend: { title: "Service evidence", description: "Backend Monitoring submitted its health finding.", routes: [["backend", "order"]] },
  order_management: { title: "Case classification", description: "Order Management classified the case from the available evidence.", routes: [["order", "order"]] },
  approval_requested: { title: "Approval request", description: "Order Management sent the eligible proposal to Human Review.", routes: [["order", "operator"]] },
  review: { title: "Operator decision", description: "The recorded human decision returned to the workflow.", routes: [["operator", "order"]] },
  support_intake: { title: "Customer inquiry", description: "Customer Support classified the inquiry using recorded Shopify evidence.", routes: [["shopify", "support"]] },
  support_draft: { title: "Reply approval request", description: "Customer Support submitted a draft for human approval.", routes: [["support", "operator"]] },
  support_review: { title: "Reply decision", description: "Human Review returned the recorded reply decision.", routes: [["operator", "support"]] },
  support_escalation: { title: "Supervisor escalation", description: "Customer Support referred the inquiry to the Supervisor for manual handling.", routes: [["support", "supervisor"]] },
  ticket: { title: "Ticket receipt", description: "The workflow recorded the approved ticket.", routes: [["order", "operator"]] },
};

const roads: Route[] = [
  ["supervisor", "web"], ["web", "supervisor"],
  ["supervisor", "shopify"], ["supervisor", "backend"], ["shopify", "order"],
  ["backend", "order"], ["order", "operator"], ["shopify", "support"], ["support", "operator"], ["support", "supervisor"],
  ["supervisor", "order"], ["order", "support"], ["supervisor", "mobile"], ["mobile", "supervisor"],
  ["mobile", "backend"], ["backend", "mobile"],
];

const compactQuery = "(max-width: 700px)";
const motionQuery = "(prefers-reduced-motion: reduce)";

export function stationWorkloads(station: Station, activity: Activity[], source: string): Workload[] {
  return activity.flatMap(entry => {
    const step = steps[entry.node];
    if (!step) return [];
    return step.routes.filter(route => route.includes(station)).map(([from, to]) => ({
      ...step, from, to, at: entry.recorded_at, source,
    }));
  });
}
function useMedia(query: string) {
  return useSyncExternalStore(
    (notify) => {
      const media = window.matchMedia(query);
      media.addEventListener("change", notify);
      return () => media.removeEventListener("change", notify);
    },
    () => window.matchMedia(query).matches,
    () => false,
  );
}

function geometry(route: Route, compact: boolean) {
  const [from, to] = route;
  const key = compact ? "compact" : "wide";
  const a = stations[from][key];
  const b = stations[to][key];
  // Shared by the road artwork and courier motion so they align at either viewport size.
  return { a, b, c1: { x: (a.x + b.x) / 2, y: a.y }, c2: { x: (a.x + b.x) / 2, y: b.y } };
}

function coordinates(point: Point) {
  return { left: `${point.x}%`, top: `${point.y}%` };
}

function routeFrames(route: Route, compact: boolean, reduced: boolean) {
  const { a, b, c1, c2 } = geometry(route, compact);
  if (reduced) return [{ ...coordinates(b), offset: 0 }, { ...coordinates(b), offset: 1 }];
  return [
    ...Array.from({ length: 21 }, (_, i) => {
      const t = i / 20;
      const s = 1 - t;
      return {
        ...coordinates({
          x: s ** 3 * a.x + 3 * s ** 2 * t * c1.x + 3 * s * t ** 2 * c2.x + t ** 3 * b.x,
          y: s ** 3 * a.y + 3 * s ** 2 * t * c1.y + 3 * s * t ** 2 * c2.y + t ** 3 * b.y,
        }),
        offset: t * .82,
      };
    }),
    { ...coordinates(b), offset: 1 },
  ];
}

function StreetNetwork({ compact, active }: { compact: boolean; active: Route[] }) {
  return <svg className="city-roads" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
    {roads.map((route) => {
      const { a, b, c1, c2 } = geometry(route, compact);
      const d = `M ${a.x} ${a.y} C ${c1.x} ${c1.y}, ${c2.x} ${c2.y}, ${b.x} ${b.y}`;
      const activeRoad = active.some(([from, to]) => route.includes(from) && route.includes(to) && from !== to);
      return <g key={route.join("-")} className={activeRoad ? "road-active" : undefined}>
        <path d={d} className="road-glow" />
        <path d={d} className="road-edge" />
        <path d={d} className="road-surface" />
        <path d={d} className="road-dash" />
      </g>;
    })}
  </svg>;
}

function Courier({ work, compact, reduced, running, idle, onFinish, onInspect, onHold }: {
  work: Workload;
  compact: boolean;
  reduced: boolean;
  running: boolean;
  idle: boolean;
  onFinish?: () => void;
  onInspect: (value: Workload) => void;
  onHold: (value: boolean) => void;
}) {
  const target = useRef<HTMLButtonElement>(null);
  const animation = useRef<Animation | null>(null);
  const finish = useRef(onFinish);
  const hovered = useRef(false);
  const focused = useRef(false);
  const { from, to } = work;
  const { a, b } = geometry([from, to], compact);
  const side = Math.max(a.x, b.x) > 70 ? "right" : Math.min(a.x, b.x) < 29 ? "left" : "center";

  useEffect(() => { finish.current = onFinish; }, [onFinish]);
  useEffect(() => {
    if (!target.current || idle) return;
    const motion = target.current.animate(routeFrames([from, to], compact, reduced), {
      duration: reduced ? 1400 : 2350, fill: "both", easing: "linear",
    });
    motion.onfinish = () => finish.current?.();
    animation.current = motion;
    return () => { motion.cancel(); animation.current = null; };
  }, [compact, reduced, idle, from, to]);
  useEffect(() => {
    const motion = animation.current;
    if (!motion || motion.playState === "finished") return;
    if (running) motion.play();
    else motion.pause();
  }, [running, compact, reduced, idle]);

  return <button type="button" ref={target} className="city-courier city-interactive"
    aria-label={`Inspect ${work.title}: ${stations[from].name} to ${stations[to].name}`}
    data-side={side} data-moving={running && !idle} data-route-from={from} data-route-to={to}
    style={{ ...coordinates(idle ? b : a), "--facing": a.x <= b.x ? 1 : -1 } as CSSProperties}
    onPointerEnter={event => {
      if (event.pointerType === "mouse") { hovered.current = true; onHold(true); }
    }}
    onPointerLeave={() => { hovered.current = false; onHold(focused.current); }}
    onFocus={event => { focused.current = event.currentTarget.matches(":focus-visible"); onHold(focused.current || hovered.current); }}
    onBlur={() => { focused.current = false; onHold(hovered.current); }}
    onClick={() => onInspect(work)}>
    <span className="city-courier-art city-sprite sprite-courier" aria-hidden="true" />
    <span className="parcel-beacon" aria-hidden="true" />
    <span className="city-tooltip" aria-hidden="true"><strong>{work.title}</strong>
      <span>{stations[from].name} → {stations[to].name}</span><span>{work.source}</span>
    </span>
  </button>;
}

type CityProps = {
  activity: Activity[];
  caseId?: string;
  autoPlay: boolean;
  pausedByInspector: boolean;
  caseName?: string;
  observations: Partial<Record<Station, string>>;
  workerStates: Partial<Record<Station, string>>;
  liveHandoff?: { id: number; work: Workload };
  onLiveHandoff: () => void;
  palette: Theme;
  onStation: (station: Station) => void;
  onWorkload: (work: Workload) => void;
};

export default function City(props: CityProps) {
  const { activity, caseId, autoPlay, pausedByInspector, caseName, observations, onStation, onWorkload, palette } = props;
  const map = useRef<HTMLElement>(null);
  const [worldState, setWorldState] = useState<"loading" | "ready" | "fallback">("loading");
  const onWorldReady = useCallback((ready: boolean) => setWorldState(ready ? "ready" : "fallback"), []);
  const compact = useMedia(compactQuery);
  const reduced = useMedia(motionQuery);
  const [cursor, setCursor] = useState(autoPlay && activity.length ? 0 : -1);
  const [mode, setMode] = useState<"idle" | "playing" | "paused">(autoPlay && activity.length ? "playing" : "idle");
  const session = `${caseId ?? ""}/${autoPlay && activity.length > 0}`;
  const [playbackSession, setPlaybackSession] = useState(session);
  const [playthrough, setPlaythrough] = useState(0);
  const [heldRoute, setHeldRoute] = useState<number | null>(null);
  const [finishedLive, setFinishedLive] = useState<number>();
  if (playbackSession !== session) {
    setPlaybackSession(session);
    setCursor(autoPlay && activity.length ? 0 : -1);
    setMode(autoPlay && activity.length ? "playing" : "idle");
    setHeldRoute(null);
    setPlaythrough(value => value + 1);
  }
  const indexInRun = cursor < 0 ? activity.length - 1 : cursor;
  const entry = activity[indexInRun];
  const step = entry && steps[entry.node];
  const hasActive = mode === "playing" || mode === "paused";
  const live = !hasActive && props.liveHandoff?.id !== finishedLive ? props.liveHandoff : undefined;
  const routes: Route[] = live ? [[live.work.from, live.work.to]] : step ? step.routes : [];

  function replay() {
    setPlaythrough(value => value + 1);
    setCursor(0);
    setHeldRoute(null);
    setMode("playing");
  }

  function completeStep() {
    if (cursor + 1 < activity.length) setCursor(cursor + 1);
    else setMode("idle");
    setHeldRoute(null);
  }

  return <>
    <section ref={map} className={`city-map ${worldState === "ready" ? "world-ready" : ""}`}
      data-world-state={worldState} aria-label="Interactive agent city">
      <WorldRenderer map={map} palette={palette} reduced={reduced} onDistrict={onStation} onReady={onWorldReady} />
      {worldState === "loading" && <div className="world-loading" role="status">
        <span aria-hidden="true" />Loading Godot city…
      </div>}
      <div className="city-atmosphere" aria-hidden="true" />
      <StreetNetwork compact={compact} active={hasActive || live ? routes : []} />
      {Object.entries(stations).map(([id, station]) => {
        const key = id as Station;
        const spot = compact ? station.compact : station.wide;
        return <button type="button" key={id} className="city-building city-interactive"
          aria-label={`Inspect ${station.name}`} data-district={key}
          data-side={spot.x < 30 ? "left" : spot.x > 70 ? "right" : "center"}
          data-active={((hasActive || !!live) && routes.some(route => route.includes(key))) || props.workerStates[key] === "working"}
          data-worker-state={props.workerStates[key]}
          style={{ ...coordinates(spot), "--station-color": station.color, "--fallback-left": `${spot.x}%`, "--fallback-top": `${spot.y}%` } as CSSProperties}
          onClick={() => onStation(key)}>
          <span className={`building-art city-sprite sprite-${station.building}`} aria-hidden="true" />
          <span className="building-sign"><i aria-hidden="true" />{station.name}</span>
          <span className="city-tooltip" aria-hidden="true"><strong>{station.name}</strong>
            <span>{observations[key] ?? "Waiting for case evidence."}</span>
          </span>
        </button>;
      })}
      {live ? <Courier key={`live-${live.id}`} work={live.work}
        compact={compact} reduced={reduced} idle={false} running={!pausedByInspector}
        onFinish={() => setFinishedLive(live.id)} onHold={() => {}}
        onInspect={props.onLiveHandoff} /> : step && routes.map(([from, to], index) => <Courier
        key={`${playthrough}-${entry.sequence}-${index}`}
        work={{ ...step, from, to, at: entry.recorded_at, source: caseName ?? "Selected case" }}
        compact={compact} reduced={reduced} idle={!hasActive}
        running={mode === "playing" && !pausedByInspector && heldRoute === null}
        onFinish={index === 0 ? completeStep : undefined}
        onHold={held => setHeldRoute(current => held ? index : current === index ? null : current)}
        onInspect={work => { if (hasActive) setMode("paused"); onWorkload(work); }}
      />)}
    </section>
    <div className="city-playback">
      {live ? <span className="playback-name" aria-live="polite">Live · {live.work.title}</span> : step && <span className="playback-name" aria-live="polite">Case replay · {step.title}<small>{indexInRun + 1} / {activity.length}</small></span>}
      {hasActive && <button className="hud-button" type="button"
        onClick={() => setMode(mode === "playing" ? "paused" : "playing")}>
        {mode === "playing" ? "Pause" : "Resume"}
      </button>}
      <button className="hud-button hud-highlight" type="button"
        disabled={worldState === "loading" || !activity.length} onClick={replay}>Replay handoffs</button>
    </div>
  </>;
}
