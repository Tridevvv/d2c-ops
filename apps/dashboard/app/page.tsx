"use client";

import { useEffect, useRef, useState, type CSSProperties, type FormEvent } from "react";
import Image from "next/image";
import City, { agentStations, stations, stationWorkloads, type Activity, type Station, type Workload } from "./city";
import { themes, type ThemeName } from "./themes";
import RuntimePanel, { MobileMonitorPanel, WebMonitorPanel, liveHandoff, taskName, workerSummary, type RuntimeSnapshot } from "./runtime-panel";

const tenants = {
  northstar: { name: "Northstar Supply" },
  daymark: { name: "Daymark Goods" },
  "shopify-dev": { name: "Shopify dev store" },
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
  support_reply_pending?: number;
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

type Session = {
  mode: "demo" | "secure";
  authenticated: boolean;
  username: string | null;
  stores: Partial<Record<Tenant, "operator" | "viewer">>;
  csrf: string | null;
};
type AuditEvent = { recorded_at: number; username: string | null; tenant: string | null; action: string; status: number };

class ApiError extends Error {
  constructor(message: string, readonly status: number) { super(message); }
}

async function requestJson<T>(path: string, body?: object, tenant?: Tenant, csrf?: string | null): Promise<T> {
  const response = await fetch(`/ops${path}`, {
    credentials: "same-origin",
    headers: {
      ...(tenant ? { "X-D2C-Tenant": tenant } : {}),
      ...(body ? { "Content-Type": "application/json" } : {}),
      ...(body && csrf ? { "X-D2C-CSRF": csrf } : {}),
    },
    ...(body ? { method: "POST", body: JSON.stringify(body) } : {}),
    cache: "no-store",
  });
  const result = await response.json().catch(() => null);
  if (!response.ok) {
    throw new ApiError(typeof result?.detail === "string" ? result.detail : "The backend did not respond. Check that FastAPI is running.", response.status);
  }
  return result;
}

function SignIn({ session, error, onRefresh, onLogin }: {
  session?: Session; error: string; onRefresh: () => void; onLogin: (session: Session) => void;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [loginError, setLoginError] = useState("");
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setLoginError("");
    try {
      const result = await requestJson<Session>("/auth/login", { username, password });
      setPassword("");
      onLogin(result);
    } catch (failure) {
      setPassword("");
      setLoginError(failure instanceof Error ? failure.message : "Sign-in failed.");
    } finally {
      setBusy(false);
    }
  }
  return <main className="sign-in-page">
    <section className="sign-in-card" aria-labelledby="sign-in-title">
      <Image src="/brand/d2c-mark.png" alt="" width={66} height={66} unoptimized />
      <h1 id="sign-in-title">D2C Ops</h1>
      {!session ? <>
        <p>{error || "Checking the secure connection…"}</p>
        {error && <button className="hud-button hud-highlight" onClick={onRefresh}>Reconnect</button>}
      </> : <>
        <p>Sign in to your operations workspace.</p>
        <form className="sign-in-form" onSubmit={submit}>
          <label>Username<input autoComplete="username" required minLength={3} maxLength={80}
            value={username} onChange={event => setUsername(event.target.value)} /></label>
          <label>Password<input type="password" autoComplete="current-password" required maxLength={256}
            value={password} onChange={event => setPassword(event.target.value)} /></label>
          {loginError && <p role="alert" className="sign-in-error">{loginError}</p>}
          <button className="hud-button hud-highlight" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
        </form>
      </>}
    </section>
  </main>;
}

function Badge({ status }: { status: Status }) {
  return <span className={`badge ${status}`}>{statuses[status]}</span>;
}

function caseName(row: CaseRow) {
  return row.incident_ref ?? (row.shopify_order_id ? `Order ${row.shopify_order_id}` : row.order_ref);
}

type Panel =
  | { type: "queue" | "operations" | "case" | "runtime" | "security" | "help" }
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
  const [session, setSession] = useState<Session>();
  const [sessionError, setSessionError] = useState("");
  const [connectionRevision, reconnect] = useState(0);
  function acceptSession(value: Session) {
    setSession(value);
    setTenant(current => value.stores[current] ? current : (Object.keys(value.stores)[0] as Tenant ?? "northstar"));
  }
  useEffect(() => {
    let ignore = false;
    void requestJson<Session>("/auth/session").then(value => {
      if (!ignore) { acceptSession(value); setSessionError(""); }
    }).catch(failure => {
      if (!ignore) setSessionError(failure instanceof Error ? failure.message : "Could not connect to FastAPI.");
    });
    return () => { ignore = true; };
  }, [connectionRevision]);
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
  if (!session?.authenticated) return <SignIn session={session} error={sessionError}
    onRefresh={() => { setSessionError(""); reconnect(value => value + 1); }} onLogin={acceptSession} />;
  function expire() {
    setSession(current => current?.csrf === session?.csrf
      ? { mode: "secure", authenticated: false, username: null, stores: {}, csrf: null }
      : current);
  }
  async function logout() {
    try {
      await requestJson("/auth/logout", {}, undefined, session?.csrf);
      expire();
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 401) expire();
      else throw failure;
    }
  }
  return <Workbench key={`${session.username}/${tenant}`} tenant={tenant} onTenant={setTenant}
    theme={theme} onTheme={chooseTheme} session={session} onExpired={expire} onLogout={logout} />;
}

function Workbench({ tenant, onTenant, theme, onTheme, session, onExpired, onLogout }: {
  tenant: Tenant; onTenant: (tenant: Tenant) => void; theme: ThemeName; onTheme: (theme: ThemeName) => void;
  session: Session; onExpired: () => void; onLogout: () => Promise<void>;
}) {
  const canWrite = session.stores[tenant] === "operator";
  async function api<T>(store: Tenant, path: string, body?: object): Promise<T> {
    try {
      return await requestJson<T>(path, body, store, session.csrf);
    } catch (failure) {
      if (failure instanceof ApiError && failure.status === 401 && session.mode === "secure") onExpired();
      throw failure;
    }
  }
  const [audit, setAudit] = useState<AuditEvent[]>([]);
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
  const [queueFilter, setQueueFilter] = useState<"all" | "attention" | "replies">("all");
  const [guideVisible, setGuideVisible] = useState(false);
  useEffect(() => {
    try { setGuideVisible(window.localStorage.getItem("d2c-guide-seen") !== "yes"); } catch { setGuideVisible(true); }
  }, []);
  function dismissGuide() {
    setGuideVisible(false);
    try { window.localStorage.setItem("d2c-guide-seen", "yes"); } catch { /* Optional preference. */ }
  }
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

  useEffect(() => {
    if (panel?.type !== "security") return;
    let ignore = false;
    async function refreshAudit() {
      try {
        const events = await api<AuditEvent[]>(tenant, "/security/audit");
        if (!ignore) setAudit(events);
      } catch (failure) {
        if (!ignore && failure instanceof Error) setError(failure.message);
      }
    }
    void refreshAudit();
    const timer = window.setInterval(refreshAudit, 5000);
    return () => { ignore = true; window.clearInterval(timer); };
  }, [panel?.type, tenant]);
  async function acknowledgeWebIncident(id: string) {
    setBusy(true);
    setError("");
    try {
      await api(tenant, `/web-monitor/incidents/${id}/acknowledge`, {});
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Incident acknowledgement failed.");
    } finally {
      setBusy(false);
    }
  }

  async function acknowledgeMobileIncident(id: string) {
    setBusy(true);
    setError("");
    try {
      await api(tenant, `/mobile-monitor/incidents/${id}/acknowledge`, {});
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "Mobile incident acknowledgement failed.");
    } finally {
      setBusy(false);
    }
  }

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
  const roster = agentStations.map(id => ({
    id,
    worker: runtime?.workers.find(worker => worker.id === id),
  }));
  for (const { id, worker } of roster) {
    workerStates[id] = runtimeConnected && worker ? worker.status : "offline";
    const summary = !runtimeConnected ? "Runtime connection lost"
      : worker ? workerSummary(worker) : "Backend update or restart required";
    observations[id] = [summary, observations[id]].filter(Boolean).join(" · ");
  }
  const caseLabel = selected ? caseName(selected) : undefined;
  const needsAttention = (row: CaseRow) => row.status === "awaiting_approval" || row.status === "manual_review" || !!row.support_reply_pending;
  const attentionCount = cases.filter(needsAttention).length;
  const replyCount = cases.filter(row => row.support_reply_pending).length;
  const visibleCases = cases.filter(row => queueFilter === "all" ||
    (queueFilter === "replies" ? !!row.support_reply_pending : needsAttention(row)));
  function openQueue(filter: "all" | "attention" | "replies" = "all") {
    setQueueFilter(filter);
    openPanel({ type: "queue" });
  }
  const panelTitle = panel?.type === "help" ? "Getting started" : panel?.type === "station" ? stations[panel.id].name
    : panel?.type === "workload" ? panel.work.title
    : panel?.type === "security" ? "Security audit"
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
        <strong>{onlineCount}/{agentStations.length}</strong><span>workers online</span>
      </div>
      <div className="city-controls">
        <button type="button" className="hud-button" onClick={() => openPanel({ type: "help" })}>Help</button>
        <button type="button" className="hud-button overview-toggle" aria-expanded={overviewOpen}
          aria-controls="city-overview" onClick={() => setOverviewOpen(value => !value)}>
          {overviewOpen ? "Hide overview" : "Show overview"}
        </button>
        <label className="city-store"><span>Store</span>
          <select aria-label="Store" value={tenant} onChange={event => onTenant(event.target.value as Tenant)}>
            {Object.entries(tenants).filter(([id]) => session.stores[id as Tenant]).map(([id, store]) => <option key={id} value={id}>{store.name}</option>)}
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
        {canWrite && <button type="button" className="hud-button hud-highlight" onClick={() => openPanel({ type: "operations" })}>
          {isShopify ? "Inspect order" : "Run simulation"}
        </button>}
        {session.mode === "secure" && <div className="account-controls">
          {canWrite && <button type="button" className="hud-button" onClick={() => openPanel({ type: "security" })}>Security</button>}
          <button type="button" className="hud-button" title={session.username ?? ""} onClick={() => {
            void onLogout().catch(failure => setError(failure instanceof Error ? failure.message : "Sign-out failed."));
          }}>Sign out</button>
        </div>}
      </div>
    </header>

    {overviewOpen && <aside className="city-overview" id="city-overview" aria-label="Live operations overview">
      <div className="overview-top">
        <div><h2>Operations</h2><span className="overview-caption">{isShopify ? "Shopify store" : "Simulation workspace"}</span></div>
        <button type="button" className="overview-collapse" aria-label="Hide operations overview" onClick={() => setOverviewOpen(false)}>−</button>
      </div>
      <button className="attention-button" type="button" onClick={() => openQueue("attention")}>
        <span><strong>{loading ? "—" : attentionCount}</strong> {attentionCount === 1 ? "case needs attention" : "cases need attention"}</span>
        <span aria-hidden="true">›</span>
      </button>
      <div className="overview-metrics">
        <button type="button" onClick={() => openPanel({ type: "runtime" })}><span>Working</span><strong>{workingCount}</strong></button>
        <button type="button" onClick={() => openPanel({ type: "runtime" })}><span>Queued</span><strong>{runtime ? runtime.counts.queued ?? 0 : "—"}</strong></button>
        <button type="button" onClick={() => openPanel({ type: "runtime" })}><span>Completed</span><strong>{runtime ? runtime.counts.succeeded ?? 0 : "—"}</strong></button>
        <button type="button" onClick={() => openQueue("replies")}><span>Reply approvals</span><strong>{runtime ? runtime.approvals : "—"}</strong></button>
      </div>
      <button type="button" className="hud-button" onClick={() => openPanel({ type: "station", id: "web" })}>Open storefront incidents ({runtime?.web?.incidents.filter(incident => !incident.recovered_at && !incident.acknowledged_at).length ?? 0})</button>
      <button type="button" className="hud-button" onClick={() => openPanel({ type: "station", id: "mobile" })}>Mobile incidents awaiting review ({runtime?.mobile?.pending_count ?? runtime?.mobile?.incidents.filter(incident => !incident.recovered_at && !incident.acknowledged_at).length ?? 0})</button>
      <div className="overview-section-heading"><h3>Agent roster</h3><span>{onlineCount} online</span></div>
      <div className="overview-agents">
        {roster.map(({ id, worker }) => <button type="button" key={id}
          className="overview-agent" data-state={workerStates[id]}
          onClick={() => openPanel({ type: "station", id })}>
          <span className="agent-indicator" style={{ "--agent-color": stations[id].color } as CSSProperties} />
          <span><strong>{worker?.name ?? stations[id].name}</strong><small>{!runtimeConnected ? "Offline" : worker ? workerSummary(worker) : "Backend update required"}</small></span>
          <span className="agent-queued" title="Queued tasks">{worker?.queued || ""}</span>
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

    {guideVisible && !drawerOpen && <section className="first-visit" aria-label="Welcome to D2C Ops">
      <button className="guide-dismiss" type="button" aria-label="Dismiss welcome" onClick={dismissGuide}>×</button>
      <h2>Your store, in one place.</h2>
      <p>Agents inspect orders and prepare actions. Pick an agent to see its work, or open cases that need your review.</p>
      <div className="guide-actions">
        <button className="hud-button hud-highlight" type="button" onClick={() => { dismissGuide(); openPanel({ type: "help" }); }}>Get started</button>
        <button className="hud-button" type="button" onClick={dismissGuide}>Explore city</button>
      </div>
    </section>}
    <div className="city-context">
      <button type="button" className="hud-button runtime-trigger" onClick={() => openPanel({ type: "runtime" })}>
        <span className="runtime-dot" data-connected={runtimeConnected && runtime?.enabled === true} />
        Live agents <strong>{runtimeConnected ? runtime?.workers.filter(worker => worker.status === "working" || worker.status === "idle").length ?? 0 : "—"}</strong>
        <small>{runtimeConnected ? "online" : "offline"}</small>
      </button>
      <button type="button" className="hud-button" onClick={() => openQueue()}>
        Cases <span className="hud-count">{cases.length}</span>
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
        {panel.type === "help" && <div className="help-content">
          <p>D2C Ops brings order monitoring, issue triage and customer support into one workspace. Choose a store first.</p>
          <section><h3>1. See what agents are doing</h3><p>Open live operations to check worker health, responsibilities, task history and failures. Idle means the worker is available for new work.</p>
            <button className="hud-button" onClick={() => setPanel({ type: "runtime" })}>View live operations</button></section>
          <section><h3>2. Inspect orders</h3><p>{isShopify ? "Inspect an order by its numeric Shopify ID. The read-only Shopify agent checks recorded fulfillment evidence." : "Run a synthetic order scenario to see how agents collaborate. This store uses simulated order data."}</p>
            {canWrite && <button className="hud-button" onClick={() => setPanel({ type: "operations" })}>{isShopify ? "Inspect order" : "Try a simulation"}</button>}</section>
          <section><h3>3. Review actions</h3><p>Open cases to see agent findings, proposed tickets and customer reply drafts. Operators can approve or reject them. Reply delivery is manual.</p>
            <button className="hud-button" onClick={() => openQueue("attention")}>Find cases needing attention</button></section>
          <section><h3>Explore Agent City</h3><p>Drag to orbit, use the zoom buttons, or choose a district in the camera controls for a close-up. Select a building to inspect its work. Moving couriers represent recorded handoffs; case replay shows history.</p></section>
        </div>}
        {panel.type === "security" && <div className="runtime-panel">
          <p>Signed in as {session.username} · {session.stores[tenant]}</p>
          <h3>Recent security events</h3>
          {!audit.length && <p>No audit events recorded.</p>}
          <ul className="runtime-list">{audit.map((event, index) => <li key={`${event.recorded_at}-${index}`}>
            <div className="runtime-row"><strong>{event.action}</strong><span>{event.status}</span></div>
            <small>{event.username ?? "Unknown account"} · {new Date(event.recorded_at * 1000).toLocaleString()}</small>
          </li>)}</ul>
        </div>}
        {panel.type === "runtime" && <RuntimePanel snapshot={runtime} connected={runtimeConnected}
          onCase={id => { setSelection(id); setAutoReplay(undefined); setPanel({ type: "case" }); }}
          retrying={busy || !canWrite} onRetry={id => void retryRuntimeTask(id)} />}

        {panel.type === "operations" && (isShopify
          ? <form className="drawer-form" onSubmit={(event) => {
            event.preventDefault();
            if (/^[1-9][0-9]{0,19}$/.test(shopifyOrder)) {
              void submit(store => api(store, "/shopify/orders/inspect", { order_id: shopifyOrder }), true);
            }
          }}>
            <label>Numeric Shopify order ID
              <input value={shopifyOrder} inputMode="numeric" pattern="[1-9][0-9]{0,19}"
                required disabled={busy || !canWrite} onChange={event => setShopifyOrder(event.target.value)} />
            </label>
            <button className="hud-button hud-highlight" disabled={busy || !canWrite}>Inspect order</button>
          </form>
          : <form className="drawer-form" onSubmit={event => { event.preventDefault(); void simulate(); }}>
            <label>Scenario <select value={scenario} disabled={busy || !canWrite} onChange={event => setScenario(event.target.value as Scenario)}>
              {Object.entries(scenarios).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
            </select></label>
            <button className="hud-button hud-highlight" disabled={busy || !canWrite}>{busy ? "Dispatching…" : "Dispatch case"}</button>
          </form>)}

        {panel.type === "queue" && <div className="queue">
          {loading && <p>Loading cases…</p>}
          <div className="queue-filters" aria-label="Case filters">
            <button className="hud-button" aria-pressed={queueFilter === "all"} onClick={() => setQueueFilter("all")}>All cases ({cases.length})</button>
            <button className="hud-button" aria-pressed={queueFilter === "attention"} onClick={() => setQueueFilter("attention")}>Needs attention ({attentionCount})</button>
            <button className="hud-button" aria-pressed={queueFilter === "replies"} onClick={() => setQueueFilter("replies")}>Reply approvals ({replyCount})</button>
          </div>
          {!loading && !visibleCases.length && <p>{queueFilter === "all" ? "No cases recorded yet. Inspect an order or run a simulation to get started." : queueFilter === "replies" ? "No customer replies awaiting approval." : "No cases currently need review."}</p>}
          <ul>{visibleCases.map(row => <li key={row.id}><button type="button" aria-pressed={row.id === selection}
            onClick={() => { setReason(""); setAutoReplay(undefined); setSelection(row.id); setPanel({ type: "case" }); }}>
            <span><strong>{caseName(row)}</strong><small>{row.shopify_order_id ? "Shopify evidence"
              : row.incident_ref ? `${row.affected_order_count} affected orders` : scenarios[row.scenario]}</small></span>
            <span className="queue-badges"><Badge status={row.status} />{row.support_reply_pending ? <span className="badge awaiting_approval">Reply review</span> : null}</span>
          </button></li>)}</ul>
        </div>}

        {panel.type === "station" && panel.id === "operator" && <section className="agent-detail">
          <h3>Human review</h3><p>Review proposed actions and customer replies before they are approved.</p>
          <button className="hud-button" onClick={() => openQueue("attention")}>Cases needing attention ({attentionCount})</button>
          <button className="hud-button" onClick={() => openPanel({ type: "station", id: "web" })}>Review storefront incidents</button>
        </section>}
        {panel.type === "station" && panel.id !== "operator" && <section className="agent-detail">
          <h3>Agent status</h3>
          <p>{runtime?.workers.find(worker => worker.id === panel.id)?.responsibility ?? "Waiting for worker details."}</p>
          {runtime?.workers.filter(worker => worker.id === panel.id).map(worker => <div key={worker.id}>
            <strong>{runtimeConnected ? workerSummary(worker) : "Connection lost"}</strong>
            <p>{worker.queued} queued {worker.last_result ? `· Last result: ${worker.last_result.summary}` : ""}</p>
          </div>)}
          <button className="hud-button" onClick={() => setPanel({ type: "runtime" })}>View task history</button>
        </section>}
        {panel.type === "station" && panel.id === "web" && <WebMonitorPanel snapshot={runtime?.web} canWrite={canWrite && !busy && runtimeConnected} acknowledge={id => void acknowledgeWebIncident(id)} />}
        {panel.type === "station" && panel.id === "mobile" && <MobileMonitorPanel snapshot={runtime?.mobile} canWrite={canWrite && !busy && runtimeConnected} acknowledge={id => void acknowledgeMobileIncident(id)} />}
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
                  className={decision === "approve" ? "hud-button hud-highlight" : "hud-button"} disabled={busy || !canWrite}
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
              <button type="button" className="hud-button hud-highlight" disabled={busy || !canWrite || selected.status === "processing"}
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
              <button type="button" className="hud-button" disabled={busy || !canWrite} onClick={() => decide("reject")}>Reject</button>
              <button type="button" className="hud-button hud-highlight" disabled={busy || !canWrite} onClick={() => decide("approve")}>Approve ticket</button>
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
