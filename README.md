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

Install the Godot Web export under `apps/dashboard/public/godot/` using the instructions in **Godot Agent City** below.

```bash
cd apps/dashboard
npm ci
npm run dev
```

Open [localhost:3000](http://localhost:3000). Open **Run simulation**, select **Service outage**, and click **Dispatch case**. The simulator sends three order failures with a shared incident reference. The queue displays one incident with all three orders, four agent findings, and one approval for a simulated ticket. Switch stores to view a separate queue. Try **Order-specific failure** for an individual case or **Missing health signal** for manual investigation. [API documentation](http://127.0.0.1:8000/docs) is available while FastAPI is running.

The simulator groups only outage events with a shared `incident_ref` within the same tenant. A repeated delivery or another delivery for the same order leaves the affected-order count unchanged. A late order with that incident reference joins the existing case and retains its prior review and ticket. A distinct outage needs a distinct reference. Incident references are supplied by the simulator, so this demo does not infer a common root cause from production telemetry. Existing per-order cases remain reviewable after the database upgrade.

## Secure accounts

The default localhost configuration is a development simulator. Before using a
public origin, configure secure authentication and provision individual operator
or viewer accounts. See [SECURITY.md](SECURITY.md) for the setup, enforced
controls, and deployment boundaries.

## Verify

With the Python environment activated, from the repository root:

```bash
PYTHONPATH=services/ops python -m unittest discover -s tests -v
```

In PowerShell, first set `$env:PYTHONPATH = "services/ops"`, then run `python -m unittest discover -s tests -v`. The dashboard supports `npm run typecheck` and `npm run build`.

## Current scope

Run the application on loopback with one FastAPI process. It uses synthetic and development-store events, public demo credentials, LangGraph dispatch, deterministic rules, optional model-generated wording and local SQLite persistence under `.runtime/`. Use `D2C_DATA_DIR` to choose a separate data directory. The per-process lock serializes dispatch and review; the simulated ticket and its case status commit together. The tests cover approval retries, duplicate events, tenant and role isolation, and recovery around a checkpoint and ticket commit.

The production architecture calls for PostgreSQL, managed authentication, independently deployed workers, and a production Shopify implementation. The local runtime uses one process, a read-only development-store integration, and optional external model inference.

## Persistent agent runtime

FastAPI starts the Supervisor and six additional background workers automatically.
The scheduler dispatches jobs without a browser session. Use **Live agents** to inspect
worker availability, heartbeats, current work, queue depth, completed and failed jobs,
observed orders, reply approvals, and recent handoffs. A green building marker indicates
a running task. New dispatch events can animate a live courier. Case handoff replay
remains available separately.

| Worker | Execution |
| --- | --- |
| Supervisor | Reconcile pending workflow work every 30 seconds; schedule other workers |
| Shopify | Read the latest 20 updated orders every 120 seconds when configured |
| Backend Monitoring | Check local case storage every 60 seconds |
| Order Management | Triage discovered orders or advance pending workflows |
| Customer Support | Prepare a reply for eligible, freshly observed unfulfilled cases |
| Web Application | Check configured endpoints and optional staging journeys |
| Mobile Application | Record synthetic aggregate Android and iOS health observations |

The runtime persists tasks, attempts, handoff events and recent Shopify status observations
in SQLite. Workers claim tasks atomically, jobs are deduplicated, and failed tasks retry
up to three attempts with a delay. Restarting the single FastAPI process recovers interrupted
tasks. Operators can retry a terminal failure from the task history. No duplicate reply
or approval is created when a previously completed task is retried.

The Shopify scan is a bounded development-store scan, using only order IDs and fulfillment
statuses. Existing case evidence is retained; a newer differing observation requires manual
review. This pass does not implement full historical pagination or webhook coverage.
Model calls occur only for eligible new support drafts. Messages still require human review
and manual sending. Workers can be online and idle between jobs.

Use the existing Shopify and model configuration in the backend terminal. No new API key or
package is required. Set `D2C_RUNTIME_ENABLED=0` before starting FastAPI to disable background
execution while preserving its queue and history. The runtime stops when FastAPI stops.
For continuous execution while the laptop is off, deploy the service and its database to
an always-on host. The local runtime is intentionally designed for one FastAPI process.

### Mobile Application monitoring

The mobile worker checks aggregate Android and iOS app health every two minutes. It stores
app label, platform, version, crash count, API failures, p95 latency, availability, source
and observation time. Default observations are explicitly labeled synthetic fixtures; no
mobile SDK, device identifier, log payload, credential or outbound telemetry request is
used. Each tenant has separate checks and incidents.

To override fixtures for a local run, set `D2C_MOBILE_FIXTURES` in the backend terminal to
a JSON object keyed by tenant. Each entry must include `app`, `platform` (`android` or `ios`),
`version`, `available`, `crash_count`, `api_failures`, `p95_latency_ms` and
`availability_percent`. Configure at most eight app/platform/version observations per
tenant. Unspecified tenants keep their default synthetic fixture; use an empty list to
disable monitoring for one tenant. Set all four metric fields to `null` when `available`
is false. For example:

```powershell
$env:D2C_MOBILE_FIXTURES = '{"northstar":[{"app":"d2c-storefront","platform":"android","version":"1.0.0","available":true,"crash_count":0,"api_failures":0,"p95_latency_ms":240,"availability_percent":99.95},{"app":"d2c-storefront","platform":"ios","version":"1.0.0","available":true,"crash_count":0,"api_failures":0,"p95_latency_ms":240,"availability_percent":99.95}]}'
```

An observation is degraded when it reports crashes, API failures, p95 latency of at least
2,000 ms or availability below 99%. Unavailable telemetry is recorded separately and is
not treated as recovery. Open incidents deduplicate by tenant, app, platform and version;
a healthy observation records recovery. The Supervisor routes aggregate incident evidence
to Backend Monitoring, and an operator can acknowledge incidents in the Mobile Application
district. These fixtures are a development path only; connecting a real mobile telemetry
provider requires an authorized source and deployment-specific credential isolation.

## Godot Agent City

Development guidance and asset import requirements are in the [Agent City skill](.agents/skills/d2c-agent-city/SKILL.md) and [security review](docs/agent-city/gamedev-skills-review.md).

The interactive 3D scene is a Godot 4.8 project in `apps/agent-city`. The Next.js
dashboard embeds its single-threaded Web export and sends worker states, theme colors,
camera commands and real handoff animation progress through a same-origin message bridge.
Godot returns projected district and courier positions plus building-selection events.
The existing accessible dashboard controls and the 2D fallback remain available.

### View a prebuilt export

Place the exported files (`index.html`, `index.js`, `index.wasm`, `index.pck` and audio
worklets) in `apps/dashboard/public/godot/` before starting the dashboard.
The export is a generated artifact and is excluded from Git.

### Edit or regenerate the city

Install the [Godot 4.8 editor](https://godotengine.org/download/windows/) and its
matching export templates using **Editor → Manage Export Templates**. Open
`apps/agent-city/project.godot` in Godot to edit the city.

In PowerShell, specify the editor executable if it is not on PATH (use the console
executable from the Godot download on Windows):

```powershell
$env:GODOT_BIN = "C:\path\to\Godot_v4.8-stable_win64_console.exe"
cd apps/dashboard
npm run godot:export
npm run dev
```

The export uses the Compatibility renderer and does not require cross-origin isolation.
Development startup automatically checks the city source fingerprint and regenerates the export when the source changes if Godot and its templates are available. A successful explicit export remembers the editor location locally for subsequent startups. If exporting fails, the dashboard retains the previous export and provides selectable artwork for missing districts. The backend and worker runtime execute independently of the Godot scene. Restart FastAPI after pulling backend changes to register new workers.

## Agent City

The city fills the dashboard viewport. Run a simulation or select an existing case using **Case queue**. Hover over a building or courier for a summary. Click, tap, or use the keyboard to inspect evidence, recorded handoffs, or workload details. Use the **Human Review** building to approve or reject a pending ticket. The inspector closes with **Close** or Escape.

The agent buildings and the Human Review hall represent the workflow's recorded participants. The couriers replay persisted node completions and approval events for the selected case. Hovering or focusing a courier pauses its handoff. **Replay handoffs** starts playback again. Cases created before activity collection have no historical trace to replay.

Drag the WebGL city to orbit, scroll or pinch to zoom, and use **Reset view** to return to the default angle. **Theme** changes the world palette and controls and saves the choice in this browser. The interactive map remains available when WebGL initialization fails or the rendering context is lost.

Keep shared orchestration, incident behavior, and city UI in the main project chat. Open an agent-specific project chat when an agent has a separate build or integration backlog. The first separate thread can be **Shopify Agent · Dev-store integration** when configuring the development store. Continue changes in the same GitHub repository.

## Optional Shopify development store

Create a dev store and a custom app under the same organization in the Shopify Dev Dashboard. Release an app version with `read_orders`, install the app on that development store, and copy the app's Client ID and Client Secret. The backend exchanges those credentials for a temporary token and makes a pinned Admin GraphQL order query for only the ID and fulfillment status. [Create a dev app](https://shopify.dev/docs/apps/build/dev-dashboard/create-apps-using-dev-dashboard) · [Client credentials grant](https://shopify.dev/docs/apps/build/authentication-authorization/client-credentials-grant) · [Order query](https://shopify.dev/docs/api/admin-graphql/2026-10/queries/order)

Set these variables in the PowerShell window that runs FastAPI, then start the backend from that window. Enter the secret at the secure prompt.

```powershell
$env:D2C_SHOPIFY_SHOP = Read-Host "Shop host (example.myshopify.com)"
$env:D2C_SHOPIFY_CLIENT_ID = Read-Host "Shopify Client ID"
$shopifySecret = Read-Host "Shopify Client Secret" -AsSecureString
$env:D2C_SHOPIFY_CLIENT_SECRET = [System.Net.NetworkCredential]::new("", $shopifySecret).Password
Remove-Variable shopifySecret
.\.venv\Scripts\python.exe -m uvicorn --app-dir services/ops d2c_ops.api:app --host 127.0.0.1 --port 8000
```

1. Open a recent test order in Shopify admin and note its fulfillment status and the numeric ID at the end of its admin URL.
2. In the dashboard, select **Shopify dev store**, open **Inspect order**, and submit that numeric ID.
3. Open the selected case. Under **Shopify evidence**, confirm that **Order fulfillment status** matches Shopify admin and the source is **Shopify Admin GraphQL**.
4. Close the case inspector, open the **Shopify Agent** building, and select its **Shopify evidence** handoff to **Order Management**. Confirm that the handoff shows the same fulfillment status.

A fulfilled order is marked **No action**. Other statuses go to **Manual review** because this connector supplies no fulfillment-service telemetry. Shopify cases and simulator cases have separate queues. When reporting a live check, record the fulfillment status and outcome and omit credentials and customer details.

The loopback-only `POST /shopify/fulfillment-webhook` handler also accepts signed Shopify `fulfillments/create` and `fulfillments/update` payloads for the configured shop. It verifies the signature over the raw bytes, records only allowlisted fields on failure/error deliveries, and deduplicates repeated deliveries. The local demo does not register a public webhook subscription. [Shopify webhook verification](https://shopify.dev/docs/apps/build/webhooks/verify-deliveries)

## Customer Support Agent

Select **Shopify dev store**, open a case with recorded Shopify evidence, and
choose **Process customer inquiry** in the case inspector or Customer Support building. Enter an optional inquiry to classify it locally. An empty inquiry defaults to order status. Refunds, cancellations, delivery problems and other inquiries are escalated to the Supervisor for manual handling. The raw inquiry is neither persisted nor sent to a model. The draft uses the recorded
fulfillment status. Review the text and choose **Approve reply** or **Reject reply**.
SQLite records the exact draft and operator decision across restarts. The
fulfillment case retains its original outcome, including manual investigation
when service evidence is missing. Approval records a decision for manual sending.

The default generator uses an evidence-based template and requires no additional
credential. To enable model-generated wording, choose an OpenAI model available
to your API project and set these variables in the backend PowerShell window:

```powershell
$env:D2C_SUPPORT_PROVIDER = "openai"
$env:D2C_SUPPORT_MODEL = Read-Host "OpenAI model ID"
$supportKey = Read-Host "OpenAI API key" -AsSecureString
$env:D2C_SUPPORT_OPENAI_API_KEY = [System.Net.NetworkCredential]::new("", $supportKey).Password
Remove-Variable supportKey
```

Alternatively, select Groq and configure a Groq API key in the same terminal:

```powershell
$env:D2C_SUPPORT_PROVIDER = "groq"
$env:D2C_SUPPORT_MODEL = "openai/gpt-oss-20b"
$supportKey = Read-Host "Groq API key" -AsSecureString
$env:D2C_SUPPORT_GROQ_API_KEY = [System.Net.NetworkCredential]::new("", $supportKey).Password
Remove-Variable supportKey
```

Restart FastAPI before drafting a new case. Only a generalized fulfillment fact
is sent to the model. Customer names, order IDs, store domains, and addresses
are excluded. Each case supports one persisted inquiry and, for order status, one draft and decision. The city replays recorded Shopify-to-support, support-to-review, review-to-support, and support-to-Supervisor handoffs. Existing drafts receive reconstructed handoffs at database upgrade time.

## Web Application Agent

The Web Application worker checks deployment-configured public HTTPS endpoints every
two minutes. Configure up to six targets per tenant, using stable non-sensitive labels
and one of `home`, `product`, `cart`, `checkout`, `api`, or `link`. For example,
in the backend PowerShell terminal, replace the example host with a storefront you own:

```powershell
$env:D2C_WEB_TARGETS = '{"shopify-dev":[{"id":"homepage","kind":"home","url":"https://example.com/"},{"id":"cart","kind":"cart","url":"https://example.com/cart"}]}'
```

Restart FastAPI. Open the Web Application building to see recorded HTTP status,
response-header latency, incident history and operator acknowledgement. The Supervisor
dispatches a backend storage health check when an incident opens, plus a read-only order scan for the configured Shopify development store. A healthy subsequent
check records recovery. Acknowledgement records human review without performing any
storefront mutation. With no targets configured the worker is unavailable.

This milestone uses read-only endpoint probes. It detects HTTP errors, redirects,
unreachable endpoints and response-header latency of two seconds or more. It does not
execute JavaScript, submit cart or checkout transactions, or crawl pages automatically.
Only explicitly configured links are checked. Redirects are recorded without following
them. Deployment configuration is the only source of destinations; DNS results must
all be public, the connection uses a validated address and TLS verifies the original
hostname. Response bodies, URLs and credentials are excluded from persisted check history.
Development startup refreshes the Godot city to include the Web Application and Mobile Application districts when the editor and templates are available.

### Browser storefront journeys (staging only)

Install Chromium once in the backend environment:

```powershell
.\.venv\Scripts\python.exe -m playwright install chromium --only-shell
```

Use a public HTTPS staging or development storefront that you own and have
authorized for synthetic cart activity. The following configuration is an example;
replace the origin and CSS selectors with the staging theme's actual values.
The example origin is a placeholder, and production storefronts should use the
read-only HTTP monitor above.

```powershell
$env:D2C_WEB_JOURNEYS = '{"shopify-dev":{"origin":"https://staging.example.com","staging":true,"product_link":"a[href^=\"/products/\"]","add_to_cart":"button[name=add]","cart_confirmation":"#cart-added","checkout_link":"a[href=\"/checkout\"]","checkout_confirmation":"#checkout-ready","cart_post_path":"/cart/add"}}'
```

A browser run opens the homepage, discovers up to five distinct storefront content
links, opens a product, tests one synthetic cart addition, waits for its confirmation,
and opens the same-origin checkout page to confirm its visibility. Only one variant with quantity one is allowed, using a URL-encoded form or single-item JSON request. The cart confirmation
selector must be hidden before the add and visible after it. Use a controlled theme
with a same-origin checkout link and a cart confirmation element. Checkout requires
a GET navigation to `/checkout`; hosted external checkout, password-protected stores,
third-party assets, query-string routes, multipart cart forms and form-based checkout initiation need a
different integration. The agent never clicks payment or order submission, enters
customer details, or issues authenticated storefront API mutations.

Every run uses a fresh anonymous browser context. The browser is sandboxed and its
requests are mediated through the existing public-DNS/TLS transport. The app persists
only the step label, result, HTTP status and elapsed milliseconds. Dependent steps
are skipped after an earlier failure. Failed checks create deduplicated incidents and
subsequent successful checks recover them. Open the Web Application building to see
both HTTP and browser history. Browser installation or sandbox failures appear as
`browser_unavailable`.

Run the complete regression suite with the browser installed:

```powershell
$env:PYTHONPATH = "services/ops"
$env:D2C_REQUIRE_BROWSER_TESTS = "1"
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Browser regression tests use an in-memory synthetic storefront, so they exercise
Chromium interactions without contacting a real shop. CI requires the browser suite.

### Shopify private storefront QA integration

The Shopify development-store worker has a dedicated mode for password-protected
Shopify-hosted themes, using the public storefront Ajax API rather than a store-owner
admin browser session. This mode is independent of the generic Playwright journey.

The following configuration uses the QA product verified on the D2C development
store on December 16, 2026. Run it in the backend PowerShell terminal from the
repository root:

```powershell
$env:D2C_WEB_SHOPIFY_JOURNEY = '{"origin":"https://d2c-ops.myshopify.com","staging":true,"product_handle":"d2c-ops-test-product-qa-only","variant_id":"53567452119327"}'
$storefrontPassword = Read-Host "Customer-facing Shopify storefront password" -AsSecureString
$env:D2C_WEB_STOREFRONT_PASSWORD = [System.Net.NetworkCredential]::new("", $storefrontPassword).Password
Remove-Variable storefrontPassword
.\.venv\Scripts\python.exe -m uvicorn --app-dir services/ops d2c_ops.api:app --host 127.0.0.1 --port 8000
```

Use the storefront password from Shopify Online Store preferences, rather than
your Shopify account credentials. The password is needed only for a protected shop.
If you configured the generic browser journey for this same Shopify store, remove
that entry from `D2C_WEB_JOURNEYS` to avoid duplicate checks.

Select **Shopify dev store** in the dashboard and open the **Web Application**
building. Its scheduled QA run records storefront access, homepage and catalog
navigation, QA product/variant availability, the contents of a fresh anonymous
cart, checkout availability, and up to five same-origin content links. The
worker uses Shopify's documented product and cart Ajax APIs, adds exactly one
unit of the configured QA variant to a verified empty session cart, reads it
back, and requests checkout without submitting an order. Anonymous session
cookies are discarded at the end. Checkout errors create an incident and the
Supervisor requests additional Shopify and backend evidence.

The owner-preview browser verified the homepage, catalog, product, cart insertion
and removal on the real store. Shopify returned HTTP 403 with a store-not-ready
message at checkout because selling was locked on the trial. The autonomous
integration reports that condition as `checkout_unavailable` when it observes the
same response. Autonomous network execution still requires a correct storefront
password and outbound public HTTPS connectivity from the backend host. An owner
preview session is not transferred to the worker. A rejected password pauses
the next authentication attempts for 15 minutes (restart after correcting the
password).

The generic browser journey remains available for separately configured staging
websites. The Shopify-specific journey uses HTML and Ajax evidence from the
live storefront. It does not render a browser, enter checkout details, or use
the Shopify Admin API to modify products or order records.
See [Shopify Ajax Cart API](https://shopify.dev/docs/api/ajax/reference/cart).
