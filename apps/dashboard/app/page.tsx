"use client";

import { useEffect, useRef, useState } from "react";
import Factory, { type Activity } from "./factory";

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
};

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

export default function Dashboard() {
  const [tenant, setTenant] = useState<Tenant>("northstar");
  return (
    <>
      <header className="topbar"><div className="top-inner">
        <span className="brand"><span className="brand-mark" aria-hidden="true">D</span>D2C Ops</span>
        <div className="workspace">
          <span className="environment"><span aria-hidden="true" />{tenant === "shopify-dev" ? "Read-only" : "Simulator"}</span>
          <label htmlFor="store-selector">Store</label><select id="store-selector" value={tenant} onChange={(event) => setTenant(event.target.value as Tenant)}>
            {Object.entries(tenants).map(([id, store]) => <option key={id} value={id}>{store.name}</option>)}
          </select>
        </div>
      </div></header>
      <Workbench key={tenant} tenant={tenant} />
    </>
  );
}

function Workbench({ tenant }: { tenant: Tenant }) {
  const [cases, setCases] = useState<CaseRow[]>([]);
  const [selection, setSelection] = useState<string>();
  const [detail, setDetail] = useState<Detail>();
  const [reason, setReason] = useState("");
  const [scenario, setScenario] = useState<Scenario>("outage");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [listRevision, reloadList] = useState(0);
  const [factoryOpen, setFactoryOpen] = useState(false);
  const [shopifyOrder, setShopifyOrder] = useState("");
  const simulation = useRef<{ id: string; scenario: Scenario } | null>(null);
  const isShopify = tenant === "shopify-dev";

  useEffect(() => {
    let ignore = false;
    async function refresh(reportError: boolean) {
      try {
        const rows = await api<CaseRow[]>(tenant, "/cases");
        if (!ignore) {
          setCases(rows);
          const processing = rows.find(row => row.status === "processing");
          if (busy && processing) setSelection(current => current ?? processing.id);
        }
      } catch (failure) {
        if (!ignore && reportError && failure instanceof Error) setError(failure.message);
      } finally {
        if (!ignore) setLoading(false);
      }
    }
    void refresh(true);
    const timer = factoryOpen || isShopify ? window.setInterval(() => void refresh(false), 1800) : undefined;
    return () => { ignore = true; window.clearInterval(timer); };
  }, [tenant, listRevision, factoryOpen, isShopify, busy]);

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
    const timer = factoryOpen ? window.setInterval(() => void refresh(false), 900) : undefined;
    return () => { ignore = true; window.clearInterval(timer); };
  }, [tenant, selection, listRevision, factoryOpen]);

  async function submit(action: (value: Tenant) => Promise<Detail>) {
    setBusy(true);
    setError("");
    try {
      const result = await action(tenant);
      setSelection(result.id);
      setDetail(result);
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
    });
  }

  function decide(decision: "approve" | "reject") {
    if (!detail?.proposal) return;
    const { id, proposal } = detail;
    return submit((store) => api(store, `/cases/${id}/decision`, {
      decision, digest: proposal.digest, reason,
    }));
  }

  const selected = detail?.id === selection ? detail : undefined;
  return <main>
    <section className="heading">
      <div><h1>Fulfillment exceptions</h1><p>Review agent findings and decide which cases need a ticket.</p></div>
      <div className="simulation">
        {isShopify ? <form className="shopify-form" onSubmit={(event) => {
          event.preventDefault();
          if (/^[1-9][0-9]{0,19}$/.test(shopifyOrder)) {
            void submit((store) => api(store, `/shopify/orders/${shopifyOrder}/inspect`, {}));
          }
        }}>
          <div className="simulation-field">
            <label htmlFor="shopify-order">Numeric Shopify order ID</label>
            <input id="shopify-order" value={shopifyOrder} inputMode="numeric" pattern="[1-9][0-9]{0,19}"
              required disabled={busy} onChange={(event) => setShopifyOrder(event.target.value)} />
          </div>
          <button className="primary" disabled={busy}>Inspect order</button>
        </form> : <>
        <div className="simulation-field"><label htmlFor="scenario-selector">Scenario</label><select id="scenario-selector" value={scenario} disabled={busy} onChange={(event) => setScenario(event.target.value as Scenario)}>
          {Object.entries(scenarios).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select></div>
        <button className="primary" disabled={busy} onClick={simulate}>Run simulation</button>
        </>}
        <button aria-expanded={factoryOpen} onClick={() => setFactoryOpen(!factoryOpen)}>
          {factoryOpen ? "Hide agent factory" : "Show agent factory"}
        </button>
      </div>
    </section>
    {error && <div className="error" role="alert">{error} <button onClick={() => {
      setError(""); reloadList((revision) => revision + 1);
    }}>Refresh</button></div>}
    {factoryOpen && <Factory key={selection ?? "empty"} name={selected && caseName(selected)}
      activity={selected?.activity ?? []} />}
    <div className="panels">
      <section className="panel queue">
        <div className="panel-heading"><h2>Case queue</h2><span>{cases.length} {cases.length === 1 ? "case" : "cases"}</span></div>
        {loading && <p className="empty">Loading cases…</p>}
        {!loading && !cases.length && <p className="empty">
          {isShopify ? "Inspect a development-store order to start triage." : "Run a simulation to start triage."}
        </p>}
        <ul>
          {cases.map((row) => <li key={row.id}><button
            className="case-button" aria-pressed={row.id === selection} disabled={busy}
            onClick={() => { setError(""); setReason(""); setSelection(row.id); }}>
            <span><strong>{caseName(row)}</strong>
              <small>{row.shopify_order_id ? "Shopify evidence" : row.incident_ref
                ? `Service outage · ${row.affected_order_count} affected` : scenarios[row.scenario]}</small>
            </span>
            <Badge status={row.status} />
          </button></li>)}
        </ul>
      </section>
      <section className="panel detail" aria-live="polite">
        {!selection && <p className="empty">Select a case to review its evidence.</p>}
        {selection && (!detail || detail.id !== selection) && !error && <p className="empty">Loading case…</p>}
        {detail && detail.id === selection && <>
          <div className="panel-heading"><h2>{caseName(detail)}</h2><Badge status={detail.status} /></div>
          <div className="detail-body">
            {detail.source && <p className="source-note">
              {detail.source.via === "admin_graphql" ? "Shopify Admin GraphQL" : "Signed Shopify webhook"}
              {" · "}{detail.source.shop}
            </p>}
            {detail.incident_ref && <section className="affected">
              <h3>Affected orders ({detail.affected_order_count})</h3>
              <ul>{detail.affected_orders.map((order) => <li key={order}>{order}</li>)}</ul>
            </section>}
            <h3>Agent findings</h3>
            <ol className="timeline">{detail.findings.map((finding) => <li key={finding.agent}>
              <strong>{finding.agent}</strong><p>{finding.summary}</p>
            </li>)}</ol>
            {detail.status === "awaiting_approval" && <section className="review">
              <h3>Proposed action</h3>
              <p>{detail.incident_ref
                ? "Create one simulated operations ticket for this service incident."
                : "Create a simulated operations ticket for this order."}</p>
              <label>Decision note <textarea value={reason} maxLength={500} rows={2} onChange={(event) => setReason(event.target.value)} /></label>
              <div className="review-actions">
                <button disabled={busy} onClick={() => decide("reject")}>Reject</button>
                <button className="primary" disabled={busy} onClick={() => decide("approve")}>Approve ticket</button>
              </div>
            </section>}
            {detail.review && <section className="review"><h3>Review record</h3>
              <p>{detail.review.decision === "approve" ? "Approved" : "Rejected"} by {detail.review.reviewer}.</p>
              {detail.review.reason && <p>{detail.review.reason}</p>}
              {detail.ticket && <p className="ticket">{detail.ticket.id}</p>}
            </section>}
          </div>
        </>}
      </section>
    </div>
  </main>;
}
