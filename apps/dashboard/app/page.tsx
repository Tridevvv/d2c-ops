"use client";

import { useEffect, useRef, useState, type CSSProperties } from "react";
import Image from "next/image";
import City, { stations, stationWorkloads, type Activity, type Station, type Workload } from "./city";
import { themes, type ThemeName } from "./themes";
import RuntimePanel, { liveHandoff, taskName, workerSummary, type RuntimeSnapshot } from "./runtime-panel";

const tenants = {
  northstar: { name: "Northstar Supply", key: "northstar-operator-demo" },
  daymark: { name: "Daymark Goods", key: "daymark-operator-demo" },
  "shopify-dev": { name: "Shopify dev store", key: "shopify-dev-operator-demo" },
};
type Tenant = keyof typeof tenants;
const scenarios = {
  outage: "Service outage",
  order_issue: "Order-specific failure",
  missing_signal: "Missing health signal",
  fulfilled: "Already fulfilled",
};
type Scenario = keyof typeof scenarios;
const statuses = {
  processing: "Processing",
  awaiting_approval: "Needs approval",
  manual_review: "Manual review",
  no_action: "No action",
  ticket_created: "Ticket created",
  rejected: "Rejected",
};
type Status = keyof typeof statuses;
type CaseRow = {
  id: string;
  order_ref: string;
  status: Status;
  scenario: Scenario;
  created_at: string;
  incident_ref: string | null;
  affected_order_count: number;
  shopify_order_id: string | null;
};
type Detail = CaseRow & {
  activity: Activity[];
  source: { shop: string; via: "admin_graphql" | "signed_webhook"; status: string } | null;
  affected_orders: string[];
  findings: { agent: string; code: string; summary: string }[];
  proposal: { digest: string; category: string } | null;
  review: { reviewer: string; decision: string; reason: string; decided_at: string } | null;
  ticket: { id: string } | null;
  support_inquiry: { category: keyof typeof supportCategories } | null;
  support_reply: {
    reply: string; generator: "template" | "model"; digest: string;
    reviewer: string | null; decision: "approve" | "reject" | null; decided_at: string | null;
  } | null;
};

const supportCategories = {
  order_status: "Order status",
  refund_return: "Refund or return",
  cancellation: "Cancellation",
  delivery_problem: "Delivery problem",
  other: "Other inquiry",
} as const;

class ApiError extends Error {}

async function api<T>(tenant: Tenant, path: string, body?: object): Promise<T> {
  const response = await fetch(`/ops${path}`, {
    headers: {
      Authorization: `Bearer ${tenants[tenant].key}`,
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    ...(body ? { method: "POST", body: JSON.stringify(body) } : {}),
    cache: "no-store",
  });
  const result = await response.json().catch(() => null);
  if (!response.ok) {
    throw new ApiError(typeof result?.detail === "string" ? result.detail : "The simulator API did not respond. Check that FastAPI is running.");
  }
  return result;
}

function Badge({ status }: { status: Status }) {
  return <span className={`badge ${status}`}>{statuses[status]}</span>;
}

function caseName(row: CaseRow) {
  return row.incident_ref ?? (row.shopify_order_id ? `Order ${row.shopify_order_id}` : row.order_ref);
}

type Panel =
  | { type: "queue" | "operations" | "case" | "runtime" }
  | { type: "station"; id: Station }
  | { type: "workload"; work: Workload };

const findingsByStation: Partial<Record<Station, string>> = {
  supervisor: "Supervisor",
  shopify: "Shopify",
  backend: "Backend Monitoring",
  order: "Order Management",
};

export default function Dashboard() {
  const [tenant, setTenant] = useState<Tenant>("northstar");
  const [theme, setTheme] = useState<ThemeName>("harbor");
  useEffect(() => {
    try {
      const saved = window.localStorage.getItem("d2c-city-theme");
      if (saved && Object.hasOwn(themes, saved)) setTheme(saved as ThemeName);
    } catch { /* A blocked browser store should not prevent use of the dashboard. */ }
  }, []);
  function chooseTheme(value: ThemeName) {
    setTheme(value);
    try { window.localStorage.setItem("d2c-city-theme", value); } catch { /* Optional preference. */ }
  }
  return <Workbench key={tenant} tenant={tenant} onTenant={setTenant} theme={theme} onTheme={chooseTheme} />;
}

function Workbench({ tenant, onTenant, theme, onTheme }: {
  tenant: Tenant; onTenant: (tenant: Tenant) => void; theme: ThemeName; onTheme: (theme: ThemeName) => void;
}) {
  const [cases, setCases] = useState<CaseRow[]>([]);
  const [runtime, setRuntime] = useState<RuntimeSnapshot>();
  const [runtimeConnected, setRuntimeConnected] = useState(false);
  const [handoff, setHandoff] = useState<ReturnType<typeof liveHandoff>>();
  const latestRuntimeEvent = useRef<number | null>(null);
  const [selection, setSelection] = useState<string>();
  const [detail, setDetail] = useState<Detail>();
  const [reason, setReason] = useState("");
  const [inquiry, setInquiry] = useState({ caseId: "", message: "" });
  const [scenario, setScenario] = useState<Scenario>("outage");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [listRevision, reloadList] = useState(0);
  const [panel, setPanel] = useState<Panel | null>(null);
  const [themesOpen, setThemesOpen] = useState(false);
  const [overviewOpen, setOverviewOpen] = useState(true);
  const themeControl = useRef<HTMLDivElement>(null);
  const themeTrigger = useRef<HTMLButtonElement>(null);
  const [autoReplay, setAutoReplay] = useState<string>();
  const [shopifyOrder, setShopifyOrder] = useState("");
  const simulation = useRef<{ id: string; scenario: Scenario } | null>(null);
  const opener = useRef<HTMLElement | null>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const isShopify = tenant === "shopify-dev";
  const selected = selection !== undefined && detail?.id === selection ? detail : undefined;
  const drawerOpen = panel !== null;

  function openPanel(next: Panel) {
    if (!panel && document.activeElement instanceof HTMLElement) opener.current = document.activeElement;
    setPanel(next);
  }

  useEffect(() => {
    if (!drawerOpen) return;
    closeButton.current?.focus();
    function escape(event: KeyboardEvent) {
      if (event.key === "Escape") setPanel(null);
    }
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("keydown", escape);
      opener.current?.focus();
    };
  }, [drawerOpen]);

  useEffect(() => {
    if (!themesOpen) return;
    function closeOutside(event: PointerEvent) {
      if (event.target instanceof Node && !themeControl.current?.contains(event.target)) setThemesOpen(false);
    }
    document.addEventListener("pointerdown", closeOutside);
    return () => document.removeEventListener("pointerdown", closeOutside);
  }, [themesOpen]);

  useEffect(() => {
    let ignore = false;
    async function refresh(reportError: boolean) {
      try {
        const rows = await api<CaseRow[]>(tenant, "/cases");
        if (!ignore) {
          setCases(rows);
          setSelection(current => current ?? rows[0]?.id);
        }
      } catch (failure) {
        if (!ignore && reportError && failure instanceof Error) setError(failure.message);
      } finally {
        if (!ignore) setLoading(false);
      }
    }
    void refresh(true);
    const timer = window.setInterval(() => { if (!document.hidden) void refresh(false); }, 2200);
    return () => { ignore = true; window.clearInterval(timer); };
  }, [tenant, listRevision]);

  useEffect(() => {
    if (!selection) return;
    let ignore = false;
    const endpoint = `/cases/${selection}`;
    async function refresh(reportError: boolean) {
      try {
        const selected = await api<Detail>(tenant, endpoint);
        if (!ignore) setDetail(selected);
      } catch (failure) {
        if (!ignore && reportError && failure instanceof Error) setError(failure.message);
      }
    }
    void refresh(true);
    const timer = window.setInterval(() => { if (!document.hidden) void refresh(false); }, 1250);
    return () => { ignore = true; window.clearInterval(timer); };
  }, [tenant, selection, listRevision]);

  useEffect(() => {
    let ignore = false;
    let pending = false;
    async function refreshRuntime() {
      if (pending) return;
      pending = true;
      try {
        const snapshot = await api<RuntimeSnapshot>(tenant, "/runtime");
        if (ignore) return;
        setRuntime(snapshot);
        setRuntimeConnected(true);
        const newest = snapshot.events[0]?.id ?? 0;
        const lastEvent = latestRuntimeEvent.current;
        const event = snapshot.events.find(event => event.status === "queued" && event.parent_agent
          && (lastEvent === null ? Date.now() / 1000 - event.recorded_at < 8 : event.id > lastEvent));
        if (event) setHandoff(liveHandoff(event));
        latestRuntimeEvent.current = newest;
      } catch {
        if (!ignore) setRuntimeConnected(false);
      } finally {
        pending = false;
      }
    }
    void refreshRuntime();
    const timer = window.setInterval(() => { if (!document.hidden) void refreshRuntime(); }, 1200);
    return () => { ignore = true; window.clearInterval(timer); };
  }, [tenant]);

  async function retryRuntimeTask(id: string) {
    setBusy(true);
    setError("");
    try {
      setRuntime(await api<RuntimeSnapshot>(tenant, `/runtime/tasks/${id}/retry`, {}));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Task retry failed.");
    } finally {
      setBusy(false);
    }
  }

  async function submit(action: (value: Tenant) => Promise<Detail>, showRoute = false) {
    setBusy(true);
    setError("");
    try {
      const result = await action(tenant);
      setSelection(result.id);
      setDetail(result);
      if (showRoute) { setAutoReplay(result.id); setPanel(null); }
      setReason("");
      reloadList((revision) => revision + 1);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "The action failed.");
    } finally {
      setBusy(false);
    }
  }

  function simulate() {
    const run = simulation.current?.scenario === scenario
      ? simulation.current
      : { id: window.crypto.randomUUID(), scenario };
    simulation.current = run;
    const group = run.scenario === "outage";
    const code = run.id.replaceAll("-", "").slice(0, 12).toUpperCase();
    return submit(async (store) => {
      const send = (sequence: number) => api<Detail>(store, "/events", {
        delivery_id: `${run.id}-${sequence}`,
        order_ref: `ORD-${code}-${sequence}`,
        scenario: run.scenario,
        ...(group ? { incident_ref: `INC-${code}` } : {}),
      });
      let result = await send(1);
      if (group) {
        await send(2);
        result = await send(3);
      }
      simulation.current = null;
      return result;
    }, true);
  }

  function decide(decision: "approve" | "reject") {
    if (!selected?.proposal) return;
    const { id, proposal } = selected;
    return submit((store) => api(store, `/cases/${id}/decision`, {
      decision, digest: proposal.digest, reason,
    }));
  }

  const observations: Partial<Record<Station, string>> = {};
  for (const [station, agent] of Object.entries(findingsByStation)) {
    observations[station as Station] = selected?.findings.find(finding => finding.agent === agent)?.summary;
  }
  if (selected) {
    observations.operator = selected.ticket ? `Ticket ${selected.ticket.id} recorded.` : statuses[selected.status];
    if (selected.support_inquiry) {
      const category = supportCategories[selected.support_inquiry.category];
      observations.support = selected.support_inquiry.category !== "order_status"
        ? `${category} escalated to Supervisor.`
        : selected.support_reply?.decision
          ? `${category} reply ${selected.support_reply.decision === "approve" ? "approved" : "rejected"}.`
          : selected.support_reply ? `${category} reply awaiting approval.` : `${category} inquiry classified.`;
      if (selected.support_inquiry.category !== "order_status") {
        observations.supervisor = `${observations.supervisor ?? ""} Customer Support escalated a ${category.toLowerCase()} inquiry for manual handling.`;
      }
      if (selected.support_reply) observations.operator = observations.support;
    }
  }

  const workerStates: Partial<Record<Station, string>> = {};
  for (const worker of runtime?.workers ?? []) {
    workerStates[worker.id] = runtimeConnected ? worker.status : "offline";
    observations[worker.id] = [runtimeConnected ? workerSummary(worker) : "Runtime connection lost", observations[worker.id]]
      .filter(Boolean).join(" · ");
  }
  const caseLabel = selected ? caseName(selected) : undefined;
  const panelTitle = panel?.type === "station" ? stations[panel.id].name
    : panel?.type === "workload" ? panel.work.title
    : panel?.type === "runtime" ? "Live agent operations"
    : panel?.type === "queue" ? "Case queue"
    : panel?.type === "operations" ? isShopify ? "Inspect Shopify order" : "Dispatch simulation"
    : caseLabel ?? "Case details";
  const showCase = panel?.type === "case" || (panel?.type === "station" && (panel.id === "operator" || panel.id === "support"));
  const stationHistory = panel?.type === "station" && selected
    ? stationWorkloads(panel.id, selected.activity, caseName(selected)) : [];

  const onlineCount = runtimeConnected ? runtime?.workers.filter(worker => worker.status === "working" || worker.status === "idle").length ?? 0 : 0;
  const workingCount = runtimeConnected ? runtime?.workers.filter(worker => worker.status === "working").length ?? 0 : 0;
  const runtimeStatus = !runtimeConnected ? "Disconnected" : !runtime?.enabled ? "Paused" : "Connected";
  const workerNames = Object.fromEntries(runtime?.workers.map(worker => [worker.id, worker.name]) ?? []);

  return <main className="city-dashboard" data-theme={theme} data-overview-open={overviewOpen}>
    <City caseId={selection}
      activity={selected?.activity ?? []} caseName={caseLabel} autoPlay={autoReplay === selection}
      pausedByInspector={drawerOpen} observations={observations} palette={themes[theme]}
      workerStates={workerStates} liveHandoff={runtimeConnected ? handoff : undefined}
      onLiveHandoff={() => openPanel({ type: "runtime" })}
      onStation={id => openPanel({ type: "station", id })}
      onWorkload={work => openPanel({ type: "workload", work })} />

    <header className="city-header">
      <div className="city-brand">
        <Image className="city-logo" src="/brand/d2c-mark.png" alt="" width={48} height={48} priority unoptimized />
        <div><h1>D2C<span> Ops</span></h1><span>Agent City</span></div>
      </div>
      <div className="runtime-header-status" role="status">
        <span className="runtime-dot" data-connected={runtimeConnected && runtime?.enabled === true} />
        <span>{runtimeStatus}</span>
        <span className="header-divider" />
        <strong>{onlineCount}/{runtime?.workers.length ?? 5}</strong><span>workers online</span>
      </div>
      <div className="city-controls">
        <button type="button" className="hud-button overview-toggle" aria-expanded={overviewOpen}
          aria-controls="city-overview" onClick={() => setOverviewOpen(value => !value)}>
          {overviewOpen ? "Hide overview" : "Show overview"}
        </button>
        <label className="city-store"><span>Store</span>
          <select aria-label="Store" value={tenant} onChange={event => onTenant(event.target.value as Tenant)}>
            {Object.entries(tenants).map(([id, store]) => <option key={id} value={id}>{store.name}</option>)}
          </select>
        </label>
        <div className="theme-control" ref={themeControl} onKeyDown={event => {
          if (event.key === "Escape" && themesOpen) { setThemesOpen(false); themeTrigger.current?.focus(); }
        }}>
          <button type="button" className="hud-button theme-trigger" ref={themeTrigger} aria-expanded={themesOpen}
            aria-controls="theme-options" aria-label="Visual theme" onClick={() => setThemesOpen(!themesOpen)}>
            <span className="theme-icon" aria-hidden="true" /> <span className="theme-text">Theme</span>
          </button>
          {themesOpen && <div className="theme-popover" id="theme-options">
            <h2>Visual theme</h2>
            {(Object.entries(themes) as [ThemeName, (typeof themes)[ThemeName]][]).map(([key, option]) =>
              <button type="button" key={key} aria-pressed={theme === key}
                onClick={() => { onTheme(key); setThemesOpen(false); themeTrigger.current?.focus(); }}>
                <span className="theme-swatches" aria-hidden="true">{option.colors.map(color =>
                  <i key={color} style={{ background: color }} />)}</span>
                {option.name}
              </button>)}
          </div>}
        </div>
        <button type="button" className="hud-button hud-highlight" onClick={() => openPanel({ type: "operations" })}>
          {isShopify ? "Inspect order" : "Run simulation"}
        </button>
      </div>
    </header>

    {overviewOpen && <aside className="city-overview" id="city-overview" aria-label="Live operations overview">
      <div className="overview-top">
        <div><span className="overview-caption">Live operations</span><h2>Command center</h2></div>
        <button type="button" className="overview-collapse" aria-label="Hide operations overview" onClick={() => setOverviewOpen(false)}>−</button>
      </div>
      <div className="overview-metrics">
        <button type="button" onClick={() => openPanel({ type: "runtime" })}><span>Working</span><strong>{workingCount}</strong></button>
        <button type="button" onClick={() => openPanel({ type: "runtime" })}><span>Queued</span><strong>{runtime?.counts.queued ?? 0}</strong></button>
        <button type="button" onClick={() => openPanel({ type: "runtime" })}><span>Completed</span><strong>{runtime?.counts.succeeded ?? 0}</strong></button>
        <button type="button" onClick={() => openPanel({ type: "runtime" })}><span>Approvals</span><strong>{runtime?.approvals ?? 0}</strong></button>
      </div>
      <div className="overview-section-heading"><h3>Agent roster</h3><span>{onlineCount} online</span></div>
      <div className="overview-agents">
        {runtime?.workers.map(worker => <button type="button" key={worker.id}
          className="overview-agent" data-state={workerStates[worker.id]}
          onClick={() => openPanel({ type: "station", id: worker.id })}>
          <span className="agent-indicator" style={{ "--agent-color": stations[worker.id].color } as CSSProperties} />
          <span><strong>{worker.name}</strong><small>{runtimeConnected ? workerSummary(worker) : "Offline"}</small></span>
          <span className="agent-queued" title="Queued tasks">{worker.queued || ""}</span>
        </button>)}
        {!runtime && <p className="overview-empty">Waiting for runtime…</p>}
      </div>
      <div className="overview-section-heading"><h3>Recent activity</h3><button type="button" onClick={() => openPanel({ type: "runtime" })}>View all</button></div>
      <ul className="overview-events">
        {runtime?.events.slice(0, 3).map(event => <li key={event.id}>
          <span className="event-marker" data-state={event.status} />
          <span><strong>{taskName(event.kind)}</strong><small>{workerNames[event.agent] ?? event.agent} · {event.status.replaceAll("_", " ")}</small></span>
        </li>)}
        {!runtime?.events.length && <li className="overview-empty">No activity recorded yet.</li>}
      </ul>
      <button type="button" className="hud-button overview-open-runtime" onClick={() => openPanel({ type: "runtime" })}>Open live operations <span aria-hidden="true">›</span></button>
    </aside>}

    <div className="city-context">
      <button type="button" className="hud-button runtime-trigger" onClick={() => openPanel({ type: "runtime" })}>
        <span className="runtime-dot" data-connected={runtimeConnected && runtime?.enabled === true} />
        Live agents <strong>{runtimeConnected ? runtime?.workers.filter(worker => worker.status === "working" || worker.status === "idle").length ?? 0 : "—"}</strong>
        <small>{runtimeConnected ? "online" : "offline"}</small>
      </button>
      <button type="button" className="hud-button" onClick={() => openPanel({ type: "queue" })}>
        Case queue <span className="hud-count">{cases.length}</span>
      </button>
      {selected && <button type="button" className="hud-button selected-case"
        onClick={() => openPanel({ type: "case" })}><strong>{caseLabel}</strong><Badge status={selected.status} /></button>}
    </div>

    {error && <div className="city-error" role="alert"><span>{error}</span>
      <button type="button" className="hud-button" onClick={() => {
        setError(""); reloadList(revision => revision + 1);
      }}>Dismiss</button>
    </div>}

    {panel && <aside className="city-drawer" aria-labelledby="inspector-title">
      <div className="drawer-header">
        <h2 id="inspector-title">{panelTitle}</h2>
        <button className="hud-button" type="button" ref={closeButton} aria-label="Close inspector"
          onClick={() => setPanel(null)}>Close</button>
      </div>
      <div className="drawer-body">
        {panel.type === "runtime" && <RuntimePanel snapshot={runtime} connected={runtimeConnected}
          onCase={id => { setSelection(id); setAutoReplay(undefined); setPanel({ type: "case" }); }}
          retrying={busy} onRetry={id => void retryRuntimeTask(id)} />}

        {panel.type === "operations" && (isShopify
          ? <form className="drawer-form" onSubmit={(event) => {
            event.preventDefault();
            if (/^[1-9][0-9]{0,19}$/.test(shopifyOrder)) {
              void submit(store => api(store, "/shopify/orders/inspect", { order_id: shopifyOrder }), true);
            }
          }}>
            <label>Numeric Shopify order ID
              <input value={shopifyOrder} inputMode="numeric" pattern="[1-9][0-9]{0,19}"
                required disabled={busy} onChange={event => setShopifyOrder(event.target.value)} />
            </label>
            <button className="hud-button hud-highlight" disabled={busy}>Inspect order</button>
          </form>
          : <form className="drawer-form" onSubmit={event => { event.preventDefault(); void simulate(); }}>
            <label>Scenario <select value={scenario} disabled={busy} onChange={event => setScenario(event.target.value as Scenario)}>
              {Object.entries(scenarios).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
            </select></label>
            <button className="hud-button hud-highlight" disabled={busy}>{busy ? "Dispatching…" : "Dispatch case"}</button>
          </form>)}

        {panel.type === "queue" && <div className="queue">
          {loading && <p>Loading cases…</p>}
          {!loading && !cases.length && <p>No cases to review.</p>}
          <ul>{cases.map(row => <li key={row.id}><button type="button" aria-pressed={row.id === selection}
            onClick={() => { setReason(""); setAutoReplay(undefined); setSelection(row.id); setPanel(null); }}>
            <span><strong>{caseName(row)}</strong><small>{row.shopify_order_id ? "Shopify evidence"
              : row.incident_ref ? `${row.affected_order_count} affected orders` : scenarios[row.scenario]}</small></span>
            <Badge status={row.status} />
          </button></li>)}</ul>
        </div>}

        {panel.type === "station" && !showCase && <div className="inspector-content">
          <p>{observations[panel.id] ?? "No finding is recorded for this station."}</p>
          {!!stationHistory.length && <section className="station-history">
            <h3>Recorded handoffs</h3>
            {stationHistory.map(work => <button type="button" className="hud-button"
              key={`${work.title}-${work.from}-${work.to}`} onClick={() => setPanel({ type: "workload", work })}>
              {work.title} · {stations[work.from === panel.id ? work.to : work.from].name}
            </button>)}
          </section>}
          {selected && <button type="button" className="hud-button" onClick={() => setPanel({ type: "case" })}>View full case</button>}
        </div>}

        {panel.type === "workload" && <div className="inspector-content">
          <p>{panel.work.description}</p>
          <dl className="workload-data">
            <dt>From</dt><dd>{stations[panel.work.from].name}</dd>
            <dt>To</dt><dd>{stations[panel.work.to].name}</dd>
            <dt>Case</dt><dd>{panel.work.source}</dd>
            <dt>Recorded</dt><dd>{panel.work.at}</dd>
          </dl>
          {observations[panel.work.from] && <p className="workload-evidence">{observations[panel.work.from]}</p>}
          {selected && <button type="button" className="hud-button" onClick={() => setPanel({ type: "case" })}>View full case</button>}
        </div>}

        {showCase && (!selected ? <p>{selection ? "Loading case…" : "Select a case from the queue."}</p> : <div className="inspector-content">
          <div className="case-summary"><strong>{caseLabel}</strong><Badge status={selected.status} /></div>
          {selected.source && <section>
            <h3>Shopify evidence</h3>
            <dl className="workload-data">
              <dt>{selected.source.via === "admin_graphql" ? "Order fulfillment status" : "Fulfillment event status"}</dt>
              <dd>{selected.source.status}</dd>
              <dt>Source</dt>
              <dd>{selected.source.via === "admin_graphql" ? "Shopify Admin GraphQL" : "Signed Shopify webhook"}</dd>
              <dt>Store</dt><dd>{selected.source.shop}</dd>
            </dl>
          </section>}
          {panel.type === "station" && panel.id === "support" && !selected.source && <p>Select a Shopify case to process customer inquiries.</p>}
          {selected.source && <section className="review">
            <h3>Customer Support Agent</h3>
            {selected.support_inquiry && <p>Inquiry: {supportCategories[selected.support_inquiry.category]}</p>}
            {selected.support_inquiry && selected.support_inquiry.category !== "order_status" ? <p>
              Escalated to Supervisor for manual handling.
            </p> : selected.support_reply ? <>
              <p>{selected.support_reply.generator === "model" ? "AI-generated draft" : "Evidence-based draft"}</p>
              <p style={{ whiteSpace: "pre-wrap" }}>{selected.support_reply.reply}</p>
              {selected.support_reply.decision ? <p>
                Reply {selected.support_reply.decision === "approve" ? "approved" : "rejected"} by {selected.support_reply.reviewer}.
              </p> : <div className="review-actions">
                {(["reject", "approve"] as const).map(decision => <button type="button" key={decision}
                  className={decision === "approve" ? "hud-button hud-highlight" : "hud-button"} disabled={busy}
                  onClick={() => void submit(store => api(store, `/cases/${selected.id}/support/decision`, {
                    decision, digest: selected.support_reply?.digest,
                  }))}>{decision === "approve" ? "Approve reply" : "Reject reply"}</button>)}
              </div>}
              <p>Approval records your review. Sending is manual.</p>
            </> : <>
              {!selected.support_inquiry && <label>Customer inquiry (optional)
                <textarea rows={3} maxLength={1000}
                  placeholder="Where is my order?"
                  value={inquiry.caseId === selected.id ? inquiry.message : ""}
                  onChange={event => setInquiry({ caseId: selected.id, message: event.target.value })} />
              </label>}
              <button type="button" className="hud-button hud-highlight" disabled={busy || selected.status === "processing"}
                onClick={() => void submit(store => api(store, `/cases/${selected.id}/support/draft`, {
                  message: inquiry.caseId === selected.id ? inquiry.message : "",
                }))}>
                {busy ? "Working…" : "Process customer inquiry"}
              </button>
            </>}
            {panel.type === "station" && panel.id === "support" && !!stationHistory.length && <div className="station-history">
              <h3>Recorded handoffs</h3>
              {stationHistory.map(work => <button type="button" className="hud-button"
                key={`${work.title}-${work.from}-${work.to}`} onClick={() => setPanel({ type: "workload", work })}>
                {work.title} · {stations[work.from === "support" ? work.to : work.from].name}
              </button>)}
            </div>}
          </section>}
          {selected.incident_ref && <section>
            <h3>Affected orders ({selected.affected_order_count})</h3>
            <ul className="affected-orders">{selected.affected_orders.map(order => <li key={order}>{order}</li>)}</ul>
          </section>}
          {panel.type === "case" && <section>
            <h3>Agent findings</h3>
            <ul className="drawer-findings">{selected.findings.map(finding => <li key={finding.agent}>
              <strong>{finding.agent}</strong><p>{finding.summary}</p>
            </li>)}</ul>
          </section>}
          {selected.status === "awaiting_approval" && <section className="review">
            <h3>Proposed action</h3>
            <p>{selected.incident_ref ? "Create one simulated ticket for the incident." : "Create a simulated ticket for this order."}</p>
            <label>Decision note <textarea value={reason} maxLength={500} rows={2} onChange={event => setReason(event.target.value)} /></label>
            <div className="review-actions">
              <button type="button" className="hud-button" disabled={busy} onClick={() => decide("reject")}>Reject</button>
              <button type="button" className="hud-button hud-highlight" disabled={busy} onClick={() => decide("approve")}>Approve ticket</button>
            </div>
          </section>}
          {selected.review && <section className="review">
            <h3>Review record</h3>
            <p>{selected.review.decision === "approve" ? "Approved" : "Rejected"} by {selected.review.reviewer}.</p>
            {selected.review.reason && <p>{selected.review.reason}</p>}
            {selected.ticket && <p className="ticket">{selected.ticket.id}</p>}
          </section>}
        </div>)}
      </div>
    </aside>}
  </main>;
}
