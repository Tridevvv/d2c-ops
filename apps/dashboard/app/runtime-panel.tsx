import type { Station, Workload } from "./city";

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

export type RuntimeSnapshot = {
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
  const online = snapshot.workers.filter(worker => worker.status === "working" || worker.status === "idle").length;
  const names = Object.fromEntries(snapshot.workers.map(worker => [worker.id, worker.name]));
  return <div className="runtime-panel">
    <p className="runtime-connection" role="status">
      {connected ? snapshot.enabled ? "● Runtime connected" : "Runtime paused" : "Connection lost · last recorded state"}
    </p>
    <div className="runtime-metrics">
      <div><strong>{online}/{snapshot.workers.length}</strong><span>Online workers</span></div>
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
      <ul className="runtime-list">{snapshot.workers.map(worker => <li key={worker.id}>
        <div className="runtime-row"><strong>{worker.name}</strong>
          <span className="runtime-state" data-state={worker.status}>{statusNames[worker.status]}</span></div>
        <p>{worker.responsibility}</p>
        {worker.task && <p>{taskName(worker.task)}</p>}
        {worker.last_result && <small>{worker.last_result.summary}</small>}
        <small>{worker.queued} queued {worker.heartbeat ? ` · heartbeat ${clock(worker.heartbeat)}` : ""}</small>
      </li>)}</ul>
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
