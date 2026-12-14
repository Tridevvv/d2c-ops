"use client";

import { useEffect, useRef, useState } from "react";

const tenants = {
  northstar: { name: "Northstar Supply", key: "northstar-operator-demo" },
  daymark: { name: "Daymark Goods", key: "daymark-operator-demo" },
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
};
type Detail = CaseRow & {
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

export default function Dashboard() {
  const [tenant, setTenant] = useState<Tenant>("northstar");
  return (
    <>
      <header className="topbar"><div className="top-inner">
        <span className="brand"><span className="brand-mark" aria-hidden="true">D</span>D2C Ops</span>
        <div className="workspace">
          <span className="environment"><span aria-hidden="true" />Simulator</span>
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
  const simulation = useRef<{ id: string; scenario: Scenario } | null>(null);

  useEffect(() => {
    let ignore = false;
    void api<CaseRow[]>(tenant, "/cases").then((rows) => {
      if (!ignore) setCases(rows);
    }).catch((failure: Error) => {
      if (!ignore) setError(failure.message);
    }).finally(() => {
      if (!ignore) setLoading(false);
    });
    return () => { ignore = true; };
  }, [tenant, listRevision]);

  useEffect(() => {
    if (!selection) return;
    let ignore = false;
    void api<Detail>(tenant, `/cases/${selection}`).then((selected) => {
      if (!ignore) setDetail(selected);
    }).catch((failure: Error) => {
      if (!ignore) setError(failure.message);
    });
    return () => { ignore = true; };
  }, [tenant, selection, listRevision]);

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

  return <main>
    <section className="heading">
      <div><h1>Fulfillment exceptions</h1><p>Review agent findings and decide which cases need a ticket.</p></div>
      <div className="simulation">
        <div className="simulation-field"><label htmlFor="scenario-selector">Scenario</label><select id="scenario-selector" value={scenario} disabled={busy} onChange={(event) => setScenario(event.target.value as Scenario)}>
          {Object.entries(scenarios).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select></div>
        <button className="primary" disabled={busy} onClick={simulate}>Run simulation</button>
      </div>
    </section>
    {error && <div className="error" role="alert">{error} <button onClick={() => {
      setError(""); reloadList((revision) => revision + 1);
    }}>Refresh</button></div>}
    <div className="panels">
      <section className="panel queue">
        <div className="panel-heading"><h2>Case queue</h2><span>{cases.length} {cases.length === 1 ? "case" : "cases"}</span></div>
        {loading && <p className="empty">Loading cases…</p>}
        {!loading && !cases.length && <p className="empty">Run a simulation to start triage.</p>}
        <ul>
          {cases.map((row) => <li key={row.id}><button
            className="case-button" aria-pressed={row.id === selection} disabled={busy}
            onClick={() => { setError(""); setReason(""); setSelection(row.id); }}>
            <span><strong>{row.incident_ref ?? row.order_ref}</strong>
              <small>{row.incident_ref ? `Service outage · ${row.affected_order_count} affected` : scenarios[row.scenario]}</small>
            </span>
            <Badge status={row.status} />
          </button></li>)}
        </ul>
      </section>
      <section className="panel detail" aria-live="polite">
        {!selection && <p className="empty">Select a case to review its evidence.</p>}
        {selection && (!detail || detail.id !== selection) && !error && <p className="empty">Loading case…</p>}
        {detail && detail.id === selection && <>
          <div className="panel-heading"><h2>{detail.incident_ref ?? detail.order_ref}</h2><Badge status={detail.status} /></div>
          <div className="detail-body">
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
