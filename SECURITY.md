# D2C Ops security foundation

D2C Ops has two operating modes. **Demo** is intended for a loopback development
server. **Secure** requires provisioned accounts and an explicit dashboard
origin. A configured public origin prevents the backend from starting in demo
mode. The browser dashboard uses cookies in secure mode. Existing demo credentials
are accepted only by the loopback demo backend.

## Enable secure mode locally

From the repository root, in the PowerShell terminal used for FastAPI:

```powershell
$env:PYTHONPATH = "services/ops"
.\.venv\Scripts\python.exe -m d2c_ops.auth --file .runtime/auth-users.json --username tridev --grant shopify-dev:operator --grant northstar:operator --grant daymark:operator
$env:D2C_AUTH_MODE = "secure"
$env:D2C_PUBLIC_ORIGIN = "http://localhost:3000"
$env:D2C_AUTH_USERS_FILE = (Resolve-Path ".runtime/auth-users.json").Path
.\.venv\Scripts\python.exe -m uvicorn --app-dir services/ops d2c_ops.api:app --host 127.0.0.1 --port 8000 --reload --reload-dir services/ops
```

The provisioning command asks for a password interactively and stores a salted
scrypt password hash. Open `http://localhost:3000` and sign in. If opening the
dashboard at a different loopback origin, use that exact origin in the backend
configuration. Keep the account file outside Git. Provision a viewer by using
`--grant shopify-dev:viewer`. Repeat `--grant` for multiple stores.
Running the provisioner again for an existing username replaces the password
hash and permissions. Restart FastAPI to apply the account file. Previous
sessions for a changed password cease to authenticate.

## Implemented controls

| Boundary | Control |
|---|---|
| Authentication | Individual accounts, salted memory-hard password hashes, bounded concurrent password verification, persisted login attempt limits, no default secure account |
| Sessions | Random opaque tokens, only token hashes persisted, HTTP-only and strict SameSite cookies, Secure cookie on HTTPS, server-enforced eight-hour lifetime and 30-minute inactivity based on authenticated requests, revocation at logout |
| Authorization | Explicit store membership and viewer/operator roles on every protected endpoint, existing tenant-scoped database queries, no browser-supplied identity used as authority |
| Browser requests | Exact configured Origin and independent unpredictable CSRF tokens on authenticated state changes, origin check on login, no cross-origin API permissions |
| Request handling | Bounded request bodies, sanitized validation errors, no-store API responses, security headers, disabled API docs in secure mode |
| Audit | Login outcomes and authenticated mutation attempts record actor, authorized tenant, route template, timestamp and response status; approvals retain their existing durable case review records |
| Agent tools | Shopify connector is read-only and validates its scopes; model inputs contain generalized fulfillment facts; customer reply sending remains manual after approval |
| Storefront monitor | Deployment-only HTTPS targets, validated public DNS addresses, pinned connection address with TLS hostname verification, no redirects, response body or credential capture, tenant-scoped history and operator-only acknowledgement |
| Supply chain | Locked dependencies, CI Python advisory scan and JavaScript high/critical advisory gate |

The dashboard's **Security** panel exposes store-scoped security events to
operators. Operator authentication events are visible to that operator.
Audit records are local database history. They are not an independently
tamper-resistant log and are not transactional with every business mutation.

The browser Content Security Policy restricts resource origins, framing and
object execution. Inline scripts and styles are permitted for Next.js hydration
and the Godot Web shell, and WebAssembly execution is permitted. Development
mode also allows JavaScript evaluation for the Next.js development tooling.

## Hosting trust boundaries

Keep FastAPI and the SQLite files on a private host/network. Only the HTTPS
dashboard or its controlled reverse proxy should be publicly reachable. For a
remote dashboard, configure `D2C_AUTH_MODE=secure` and
`D2C_PUBLIC_ORIGIN=https://your-actual-domain` on FastAPI and configure the
dashboard with the same public origin at build/deployment time. The dashboard's
`D2C_API_URL` must resolve to the private backend, not an arbitrary public service.
Keep the configured origin exact, without a trailing slash.

Keep Shopify and Groq credentials in the host's secret store, not in client
configuration, Git, generated Godot assets or diagnostic logs. Protect the
account and database files with host access controls. Use one FastAPI process
with the current SQLite runtime and a persistent volume.

The signed Shopify webhook endpoint is disabled in secure mode by default.
Enable it explicitly with `D2C_WEBHOOKS_ENABLED=1` only when registering a
webhook receiver. The Shopify signature, store and delivery validation still
apply. Background order monitoring works without webhook registration.

## Deployment work remaining

This change establishes the local application security layer. Before opening
production access, configure and verify managed identity/MFA, TLS termination,
private API networking, persistent encrypted storage and restore-tested backups,
external rate limiting and monitoring, secret rotation, dependency/secret
scanning of the deployment pipeline, and an independent security review of the
hosted configuration. Public deployment is a separate, uncompleted milestone.

## References

- [OWASP Session Management Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet)
- [OWASP Password Storage Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet)

### Staging browser checks

Browser journeys are opt-in via deployment configuration and require a staging
authorization flag. The browser uses a blank context, Chromium sandbox, blocked
service workers and WebSockets, a deny-by-default direct network proxy and a
same-origin request gate. The gate resolves and connects through the public-IP
TLS transport, bounds response and cart-request bodies, checks request count and
elapsed time, and permits only one explicitly configured cart-add POST after the
add action begins. It denies payment and order POSTs, cross-origin requests and
query-string URLs. Only fixed observations are persisted. Browser fixtures use a
mock transport and can run without a browser sandbox in CI; runtime browser
launch requires the sandbox. Deploy the browser worker in a restricted network
environment and retain host egress controls as defense in depth.

### Shopify password-protected QA storefront

The separate Shopify QA integration accepts a deployment-only configuration
for the development tenant, an exact HTTPS `.myshopify.com` origin, a test
product handle and numeric variant ID. The storefront password is supplied
through a separate server environment variable, never in the JSON config or
the dashboard. It is submitted exclusively to `/password` on that configured
origin using the TLS/public-IP transport. Fresh scoped cookies remain in
process memory and are discarded after the run. Rejected authentication is
cooled down before attempting again.

The only other write is a quantity-one Ajax cart addition after the configured
variant is confirmed available on a product explicitly labeled `QA Only` and
the anonymous session cart is confirmed empty. Checkout uses bounded GET
navigation and allows only same-origin checkout redirects. There is no order or
payment submission. The response bodies, credential, session cookies, checkout
tokens, and URLs are excluded from persisted evidence and dashboard payloads.
