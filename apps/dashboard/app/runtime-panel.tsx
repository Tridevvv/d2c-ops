import { agentStations, stations, type Station, type Workload } from "./city";

type WorkerStatus = "working" | "idle" | "offline" | "unavailable";
type TaskStatus = "queued" | "running" | "succeeded" | "failed";
export type Worker = {
  id: Station;
  name: string;
  responsibility: string;
  status: WorkerStatus;
  task: string | null;
  queued: number;
  heartbeat: number | null;
  last_result: { summary: string; completed_at: number } | null;
};

type RuntimeEvent = {
  id: number;
  task_id: string;
  agent: Station;
  parent_agent: Station | null;
  kind: string;
  status: TaskStatus | "retry_scheduled";
  recorded_at: number;
};

export type WebSnapshot = {
  configured: number;
  journey_configured?: boolean;
  shopify_journey_configured?: boolean;
  checks: { target: string; kind: string; result: string; http_status: number | null; latency_ms: number; checked_at: number }[];
  incidents: { id: string; target: string; kind: string; result: string; opened_at: number; recovered_at: number | null; acknowledged_at: number | null }[];
};

export type MobileSnapshot = {
  pending_count?: number;
  configured: boolean;
  source: string;
  checks: {
    app: string; platform: "android" | "ios"; version: string; source: string; result: string;
    crash_count: number | null; api_failures: number | null; p95_latency_ms: number | null;
    availability_percent: number | null; observed_at: number; checked_at: number;
  }[];
  incidents: {
    id: string; app: string; platform: "android" | "ios"; version: string; result: string;
    opened_at: number; recovered_at: number | null; acknowledged_at: number | null; acknowledged_by: string | null;
  }[];
};

export type RuntimeSnapshot = {
  web?: WebSnapshot;
  mobile?: MobileSnapshot;
  enabled: boolean;
  workers: Worker[];
  counts: Partial<Record<TaskStatus, number>>;
  observed_orders: number;
  approvals: number;
  escalations: number;
  tasks: {
    id: string;
    agent: Station;
    kind: string;
    status: TaskStatus;
    attempts: number;
    created_at: number;
    summary: string | null;
    case_id: string | null;
  }[];
  events: RuntimeEvent[];
};

const taskNames: Record<string, string> = {
  web_scan: "Check storefront endpoints",
  web_incident_review: "Escalate storefront incident",
  mobile_scan: "Check Android and iOS health",
  mobile_incident_review: "Review mobile incident",
  mobile_evidence_review: "Review mobile evidence",
  supervisor_scan: "Review pending work",
  shopify_scan: "Read recent Shopify orders",
  backend_scan: "Check local case storage",
  advance_case: "Advance fulfillment workflow",
  inspect_discovered_order: "Triage discovered order",
  draft_support: "Prepare support reply",
};
const statusNames = {
  working: "Working", idle: "Online · idle", offline: "Offline", unavailable: "Unavailable",
  queued: "Queued", running: "Running", succeeded: "Completed", failed: "Failed", retry_scheduled: "Retry scheduled",
};
export const taskName = (kind: string) => taskNames[kind] ?? kind.replaceAll("_", " ");

const clock = (seconds: number) => new Date(seconds * 1000).toLocaleTimeString();

export function workerSummary(worker: Worker) {
  return `${statusNames[worker.status]}${worker.task ? ` · ${taskName(worker.task)}` : ""}`;
}

export function liveHandoff(event: RuntimeEvent): { id: number; work: Workload } | undefined {
  if (event.status !== "queued" || !event.parent_agent || event.parent_agent === event.agent) return;
  return {
    id: event.id,
    work: {
      title: taskName(event.kind),
      description: "A persistent background task was dispatched between agents.",
      at: clock(event.recorded_at), from: event.parent_agent, to: event.agent, source: "Live runtime",
    },
  };
}

export default function RuntimePanel({ snapshot, connected, onCase, onRetry, retrying }: {
  snapshot?: RuntimeSnapshot;
  connected: boolean;
  onCase: (id: string) => void;
  onRetry: (id: string) => void;
  retrying: boolean;
}) {
  if (!snapshot) return <p>{connected ? "Loading worker status…" : "Waiting for the runtime connection…"}</p>;
  const running = snapshot.workers.filter(worker => worker.status === "working").length;
  const online = connected ? snapshot.workers.filter(worker => worker.status === "working" || worker.status === "idle").length : 0;
  const names = Object.fromEntries(snapshot.workers.map(worker => [worker.id, worker.name]));
  return <div className="runtime-panel">
    <p className="runtime-connection" role="status">
      {connected ? snapshot.enabled ? "● Runtime connected" : "Runtime paused" : "Connection lost · last recorded state"}
    </p>
    <div className="runtime-metrics">
      <div><strong>{online}/{agentStations.length}</strong><span>Online workers</span></div>
      <div><strong>{running}</strong><span>Working now</span></div>
      <div><strong>{snapshot.counts.queued ?? 0}</strong><span>Queued tasks</span></div>
      <div><strong>{snapshot.counts.succeeded ?? 0}</strong><span>Completed tasks</span></div>
      <div><strong>{snapshot.approvals}</strong><span>Reply approvals</span></div>
      <div><strong>{snapshot.counts.failed ?? 0}</strong><span>Failed tasks</span></div>
      <div><strong>{snapshot.observed_orders}</strong><span>Observed orders</span></div>
      <div><strong>{snapshot.escalations}</strong><span>Escalated inquiries</span></div>
    </div>
    <section>
      <h3>Agent workers</h3>
      <ul className="runtime-list">{agentStations.map(id => {
        const worker = snapshot.workers.find(worker => worker.id === id);
        if (!worker) return <li key={id}>
          <div className="runtime-row"><strong>{stations[id].name}</strong><span className="runtime-state" data-state="offline">Offline</span></div>
          <p>{connected ? "Backend update or restart required." : "Runtime connection lost."}</p>
        </li>;
        return <li key={worker.id}>
        <div className="runtime-row"><strong>{worker.name}</strong>
          <span className="runtime-state" data-state={worker.status}>{statusNames[worker.status]}</span></div>
        <p>{worker.responsibility}</p>
        {worker.task && <p>{taskName(worker.task)}</p>}
        {worker.last_result && <small>{worker.last_result.summary}</small>}
        <small>{worker.queued} queued {worker.heartbeat ? ` · heartbeat ${clock(worker.heartbeat)}` : ""}</small>
      </li>; })}</ul>
    </section>
    <section>
      <h3>Task queue and history</h3>
      {!snapshot.tasks.length && <p>No background tasks recorded for this store.</p>}
      <ul className="runtime-list">{snapshot.tasks.map(task => <li key={task.id}>
        <div className="runtime-row"><strong>{taskName(task.kind)}</strong>
          <span className="runtime-state" data-state={task.status}>{statusNames[task.status]}</span></div>
        <small>{names[task.agent]} · {clock(task.created_at)} · {task.attempts} attempts · {task.id.slice(0, 8)}</small>
        {task.summary && <p>{task.summary}</p>}
        {task.case_id && <button type="button" className="hud-button" onClick={() => onCase(task.case_id!)}>Open case</button>}
        {task.status === "failed" && <button type="button" className="hud-button"
          disabled={!connected || !snapshot.enabled || retrying} onClick={() => onRetry(task.id)}>Retry task</button>}
      </li>)}</ul>
    </section>
    <section>
      <h3>Recent runtime events</h3>
      <ul className="runtime-list">{snapshot.events.map(event => <li key={event.id}>
        <div className="runtime-row"><strong>{taskName(event.kind)}</strong><span>{statusNames[event.status]}</span></div>
        <small>{event.parent_agent ? `${names[event.parent_agent]} → ` : ""}{names[event.agent]} · {clock(event.recorded_at)} · {event.task_id.slice(0, 8)}</small>
      </li>)}</ul>
    </section>
  </div>;
}

export function WebMonitorPanel({ snapshot, canWrite, acknowledge }: {
  snapshot?: WebSnapshot; canWrite: boolean; acknowledge: (id: string) => void;
}) {
  if (!snapshot) return <p>Waiting for monitoring history…</p>;
  return <div className="runtime-panel">
    <h3>Storefront monitoring</h3>
    <p>{snapshot.configured || snapshot.journey_configured || snapshot.shopify_journey_configured ? `${snapshot.configured} configured endpoints · checks every two minutes` : "Configure public HTTPS endpoints in the backend to enable monitoring."}</p>
    {snapshot.journey_configured && <p>Staging browser journey enabled · home, product, cart, checkout and links</p>}
    {snapshot.shopify_journey_configured && <p>Shopify QA journey enabled · storefront access, catalog, product, cart, checkout and links</p>}
    <h3>Incidents</h3>
    {!snapshot.incidents.length && <p>No recorded incidents.</p>}
    <ul className="runtime-list">{snapshot.incidents.map(incident => <li key={incident.id}>
      <div className="runtime-row"><strong>{incident.target.replace("shopify-journey:", "Shopify QA · ").replace("journey:", "Journey · ")}</strong><span>{incident.recovered_at ? "Recovered" : "Open"}</span></div>
      <p>{incident.result.replaceAll("_", " ")} · {clock(incident.opened_at)}</p>
      {incident.acknowledged_at ? <small>Operator acknowledged</small> : <button className="hud-button"
        disabled={!canWrite} onClick={() => acknowledge(incident.id)}>Acknowledge incident</button>}
    </li>)}</ul>
    <h3>Recent checks</h3>
    <ul className="runtime-list">{snapshot.checks.map((check, index) => <li key={index}>
      <div className="runtime-row"><strong>{check.target.replace("shopify-journey:", "Shopify QA · ").replace("journey:", "Journey · ")} · {check.kind}</strong><span>{check.result.replaceAll("_", " ")}</span></div>
      <small>{check.http_status ?? "No HTTP response"} · {check.latency_ms} ms · {clock(check.checked_at)}</small>
    </li>)}</ul>
  </div>;
}

export function MobileMonitorPanel({ snapshot, canWrite, acknowledge }: {
  snapshot?: MobileSnapshot; canWrite: boolean; acknowledge: (id: string) => void;
}) {
  if (!snapshot) return <p>Waiting for mobile monitoring history…</p>;
  return <div className="runtime-panel">
    <h3>Android and iOS health</h3>
    <p>{snapshot.configured
      ? `${snapshot.source.replaceAll("_", " ")} · no device identifiers or log payloads are collected.`
      : "No mobile telemetry fixture is configured for this store."}</p>
    <h3>Incidents</h3>
    {!snapshot.incidents.length && <p>No recorded mobile incidents.</p>}
    <ul className="runtime-list">{snapshot.incidents.map(incident => <li key={incident.id}>
      <div className="runtime-row">
        <strong>{incident.app} · {incident.platform === "ios" ? "iOS" : "Android"} · {incident.version}</strong>
        <span>{incident.recovered_at ? "Recovered" : "Open"}</span>
      </div>
      <p>{incident.result.replaceAll("_", " ")} · {clock(incident.opened_at)}</p>
      {incident.acknowledged_at ? <small>Operator acknowledged</small> : <button className="hud-button"
        disabled={!canWrite} onClick={() => acknowledge(incident.id)}>Acknowledge incident</button>}
    </li>)}</ul>
    <h3>Recent aggregate observations</h3>
    {!snapshot.checks.length && <p>No mobile observations recorded.</p>}
    <ul className="runtime-list">{snapshot.checks.map((check, index) => <li key={`${check.app}-${check.platform}-${check.version}-${index}`}>
      <div className="runtime-row">
        <strong>{check.app} · {check.platform === "ios" ? "iOS" : "Android"} · {check.version}</strong>
        <span>{check.result.replaceAll("_", " ")}</span>
      </div>
      {check.result === "unavailable"
        ? <p>Telemetry source unavailable · {clock(check.observed_at)}</p>
        : <p>{check.crash_count} crashes · {check.api_failures} API failures · p95 {check.p95_latency_ms} ms · {check.availability_percent}% availability</p>}
      <small>{check.source.replaceAll("_", " ")} · source observation {clock(check.observed_at)}</small>
    </li>)}</ul>
  </div>;
}
