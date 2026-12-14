# D2C Ops

Local fulfillment exception triage for two simulated stores. A LangGraph Supervisor routes work to Shopify and Backend Monitoring in parallel, then Order Management proposes a simulated ticket or refers the case for manual review. An operator can approve or reject from the dashboard. SQLite persists case evidence, reviews, simulated tickets and paused LangGraph runs across restarts.

## Run locally

Use Python 3.12, Node.js 22 or later, and two terminals. Start in the extracted `d2c-ops` directory.

**Terminal 1**

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.lock
python -m uvicorn --app-dir services/ops d2c_ops.api:app --host 127.0.0.1 --port 8000
```

In PowerShell, activate with `.venv\Scripts\Activate.ps1` and use the same remaining commands. If needed, use `py -3.12 -m venv .venv` to create the environment.

**Terminal 2**

```bash
cd apps/dashboard
npm ci
npm run dev
```

Open [localhost:3000](http://localhost:3000). Choose **Service outage**, click **Run simulation**, and approve or reject the proposed ticket. Switch stores to view a separate queue. Try **Missing health signal** for a case that requires manual investigation. [API documentation](http://127.0.0.1:8000/docs) is available while FastAPI is running.

## Verify

With the Python environment activated, from the repository root:

```bash
PYTHONPATH=services/ops python -m unittest discover -s tests -v
```

In PowerShell, first set `$env:PYTHONPATH = "services/ops"`, then run `python -m unittest discover -s tests -v`. The dashboard supports `npm run typecheck` and `npm run build`.

## Current scope

Run the simulator on loopback with one FastAPI process. It uses synthetic events, public demo credentials, synchronous graph dispatch, deterministic rules and local SQLite persistence under `.runtime/`. Use `D2C_DATA_DIR` to choose a separate data directory. The per-process lock serializes dispatch and review; the simulated ticket and its case status commit together. The tests cover approval retries, duplicate events, tenant and role isolation, and recovery around a checkpoint and ticket commit.

The production architecture calls for PostgreSQL, managed authentication, a separate worker, and Shopify development-store integration. The current demo uses no paid model, real orders, external writes or cloud services.
