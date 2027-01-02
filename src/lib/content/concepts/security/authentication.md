---
title: Authentication
---

# Authentication

SMG supports multiple authentication methods for securing access to inference APIs and the control plane, including JWT/OIDC integration, API keys, and role-based access control.

---

## Overview

<div class="grid" markdown>

<div class="card" markdown>

### :material-key-chain: Multiple Auth Methods

Support for JWT/OIDC, API keys, and worker authentication to fit your deployment model.

</div>

<div class="card" markdown>

### :material-shield-account: Role-Based Access

The admin role has full control plane access; the user role is read-only (`GET` and `HEAD`, except two admin-only reads). Data plane APIs use API keys, not roles.

</div>

<div class="card" markdown>

### :material-office-building: Enterprise SSO

Integrate with Keycloak, Auth0, Azure AD, Okta, and other OIDC providers.

</div>

<div class="card" markdown>

### :material-clipboard-text: Audit Logging

Track all control plane operations for security monitoring and compliance.

</div>

</div>

---

## Authentication Methods

| Method | Use Case | Configuration |
|--------|----------|---------------|
| **Control plane JWT/OIDC** | Enterprise SSO integration with identity providers (admin routes) | `--jwt-issuer`, `--jwt-audience` |
| **Control plane API keys** | Service accounts and programmatic access (admin routes) | `--control-plane-api-keys` |
| **Data plane API key** | Shared bearer token gating data plane routes; also the default API key of startup and discovered workers, except gRPC workers | `--api-key` |
| **Data plane tenant keys** | Per-tenant bearer tokens for data plane routes, each resolving to its own tenant identity | `--tenant-api-key` |

### When to Use Each Method

- **Control plane JWT/OIDC**: Use for enterprise deployments with existing identity providers (Keycloak, Auth0, Azure AD, Okta). Provides centralized user management and SSO for control plane operations.
- **Control plane API keys**: Use for service-to-service automation against admin endpoints (CI/CD pipelines, tooling). Simpler to set up but requires manual key management.
- **Data plane API key**: Use when you want a single shared secret that clients present on data plane routes (chat, completions, responses, and so on), and that workers started with the same key accept.
- **Data plane tenant keys**: Use when each team or application needs its own data plane key, so that [tenant rate limits](../reliability/tenant-rate-limiting.md) and priority scheduling can tell callers apart. Each `--tenant-api-key tenant_id:key` resolves to the tenant `auth:<tenant_id>`. Tenant keys never unlock control plane routes, and the flag belongs to the Rust `smg` binary (the Python launcher does not accept it).

JWTs and control plane API keys are checked only on control plane routes. Data plane routes accept only `--api-key` and `--tenant-api-key` credentials, and are open when neither is set.

---

## JWT/OIDC Authentication

JWT (JSON Web Token) authentication allows integration with OIDC-compliant identity providers for enterprise single sign-on on the control plane.

### Configuration Options

| Option | Environment Variable | Description |
|--------|---------------------|-------------|
| `--jwt-issuer` | `JWT_ISSUER` | OIDC issuer URL (required for JWT auth) |
| `--jwt-audience` | `JWT_AUDIENCE` | Expected audience claim (required for JWT auth) |
| `--jwt-jwks-uri` | `JWT_JWKS_URI` | Explicit JWKS URI (auto-discovered if not set) |
| `--jwt-role-claim` | - | Claim name containing roles (default: `roles`) |
| `--jwt-role-mapping` | - | Map IDP roles to gateway roles |

The environment variables and `--jwt-role-claim` belong to the Rust `smg` binary. The Python launcher (`smg launch` from pip, and the container image) takes only the flags and always uses the default `roles` claim (see [Supported Claims](#supported-claims)). See [Python Launcher Differences](../../reference/configuration.md#python-launcher-differences).

### Basic Setup

Enable JWT authentication by providing the issuer and audience:

```bash
smg \
  --worker-urls http://worker:8000 \
  --jwt-issuer "https://auth.example.com/realms/myrealm" \
  --jwt-audience "smg-gateway"
```

`--jwt-issuer` and `--jwt-audience` are required together: SMG refuses to start with only one of them.

### JWKS Discovery

By default, SMG discovers the JWKS (JSON Web Key Set) endpoint automatically via OIDC discovery (`/.well-known/openid-configuration`). You can override this with an explicit JWKS URI:

```bash
smg \
  --worker-urls http://worker:8000 \
  --jwt-issuer "https://auth.example.com" \
  --jwt-audience "smg-gateway" \
  --jwt-jwks-uri "https://auth.example.com/.well-known/jwks.json"
```

Without `--jwt-jwks-uri`, SMG fetches the discovery document at startup. Either way, SMG fetches the key set on first use and caches it for an hour.

Only one fetch of the key set runs at a time: while a fetch is underway, token validations that need the set wait for it and share its result, so a burst of validations costs the identity provider a single request.

When a fetch fails, SMG waits before fetching again — 1 second after the first failure, doubling with each consecutive failure up to 60 seconds. Inside that wait, token validations that need the key set are rejected with the failed fetch's error, without a request to the identity provider. The first validation after the wait has passed triggers the next fetch, and a successful fetch ends the wait. A failure that comes after a success starts the wait again at 1 second.

The discovery document's `issuer` must be identical to the configured `--jwt-issuer`: a document naming another issuer — even one differing only in a trailing slash — is refused, and JWT initialization fails.

Tokens must carry a `kid` header that names a key in the set. When a token names a key the cached set doesn't have, SMG fetches the set again, which is how a rotated key gets picked up. This refetch happens at most once a minute, and a failed fetch also counts against the minute. Until the minute has passed, tokens naming unknown keys are rejected without a request to the identity provider.

The discovery URL and the JWKS URI must use HTTPS; plain HTTP is allowed only for `localhost`, `127.0.0.1`, and `::1`. An HTTPS URL is refused when its host is a private, loopback, link-local, or other internal IP address literal, or an internal host name: `metadata`, `localhost`, or any name ending in `.internal`, `.local`, or `.localhost`. The plain-HTTP allowance is the only localhost exception — over HTTPS, `localhost`, `*.localhost` names, `127.0.0.1`, and `::1` are all refused. SMG does not follow redirects on these requests.

Trailing dots and upper case do not get around these checks: host names are compared with trailing dots trimmed and case ignored, and a trailing-dot IP spelling is read as the IP address. `metadata.google.internal.` and `127.0.0.1.` are refused like their plain spellings, while a public name such as `example.com.` stays allowed.

If SMG cannot set up JWT validation at startup (for example, OIDC discovery fails or a URL is rejected), control plane authentication stays required: SMG logs `Failed to initialize JWT authentication: <error>` and runs with JWT validation unavailable. Keys from `--control-plane-api-keys` keep working, while JWTs, the shared `--api-key`, and any other token get `401` on control plane routes. SMG does not retry JWT initialization while running; restart the gateway after correcting the configuration or restoring the identity provider.

### Role Mapping

Map identity provider roles to SMG gateway roles:

```bash
smg \
  --worker-urls http://worker:8000 \
  --jwt-issuer "https://auth.example.com" \
  --jwt-audience "smg-gateway" \
  --jwt-role-mapping "Gateway.Admin=admin" \
  --jwt-role-mapping "Gateway.User=user"
```

**Role Mapping Format**: `idp_role=gateway_role`

SMG refuses to start on a malformed mapping: one without `=`, or with a gateway role other than `admin` or `user`.

| Gateway Role | Permissions |
|--------------|-------------|
| `admin` | Full access to all control plane APIs (workers, WASM modules, tokenizers) |
| `user` | Read-only control plane access: `GET` and `HEAD`, except the admin-only reads `GET /config` and `GET /rate-limits/tenants`; any other method answers `403` |

### Supported Claims

SMG reads role values from the configured `--jwt-role-claim` (default: `roles`). Each role claim may be a string or an array of strings.

- Without `--jwt-role-mapping`, only the configured claim is read: the first of its values equal to `admin` or `user` (ignoring case) sets the role. A token without the configured claim gets the `user` role, whatever its other claims hold — an `admin` in `groups`, for example, counts for nothing.
- With `--jwt-role-mapping`, the first value that has a mapping sets the role; unmapped values are ignored. When the token lacks the configured claim, SMG falls back to the `role`, `roles`, `groups`, and `group` claims, collecting the values of all of them in that order — an `admin` in `groups` still grants nothing unless the mapping holds that name.

If no role is found, the user defaults to the `user` role.

### Supported Algorithms

SMG supports the following JWT signing algorithms:

- **RSA**: RS256, RS384, RS512
- **ECDSA**: ES256, ES384

---

## Identity Provider Setup

### Keycloak

<div class="grid" markdown>

<div class="card" markdown>

**1. Create a Client**

- Navigate to Clients > Create
- Client ID: `smg-gateway`
- Client Protocol: `openid-connect`
- Access Type: `confidential` or `public`

</div>

<div class="card" markdown>

**2. Configure Mappers**

- Add a mapper of type "User Realm Role"
- Token Claim Name: `roles`
- Add to ID token: Yes
- Add to access token: Yes

</div>

</div>

```bash
smg \
  --worker-urls http://worker:8000 \
  --jwt-issuer "https://keycloak.example.com/realms/myrealm" \
  --jwt-audience "smg-gateway" \
  --jwt-role-mapping "admin=admin" \
  --jwt-role-mapping "user=user"
```

### Auth0

<div class="grid" markdown>

<div class="card" markdown>

**1. Create an API**

- Navigate to Applications > APIs > Create API
- Name: `SMG Gateway`
- Identifier: `https://smg.example.com/api`

</div>

<div class="card" markdown>

**2. Add Roles Action**

```javascript
exports.onExecutePostLogin = async (event, api) => {
  const namespace = 'https://smg.example.com';
  if (event.authorization) {
    api.accessToken.setCustomClaim(
      `${namespace}/roles`,
      event.authorization.roles
    );
  }
};
```

</div>

</div>

```bash
smg \
  --worker-urls http://worker:8000 \
  --jwt-issuer "https://your-tenant.auth0.com/" \
  --jwt-audience "https://smg.example.com/api" \
  --jwt-role-claim "https://smg.example.com/roles" \
  --jwt-role-mapping "smg-admin=admin" \
  --jwt-role-mapping "smg-user=user"
```

### Azure AD / Entra ID

<div class="grid" markdown>

<div class="card" markdown>

**1. Register an Application**

- Navigate to Azure Portal > App registrations
- Name: `SMG Gateway`
- Configure app roles: `Gateway.Admin`, `Gateway.User`

</div>

<div class="card" markdown>

**2. Expose an API**

- Navigate to Expose an API
- Set Application ID URI: `api://smg-gateway`

</div>

</div>

```bash
smg \
  --worker-urls http://worker:8000 \
  --jwt-issuer "https://login.microsoftonline.com/{tenant-id}/v2.0" \
  --jwt-audience "api://smg-gateway" \
  --jwt-role-mapping "Gateway.Admin=admin" \
  --jwt-role-mapping "Gateway.User=user"
```

### Okta

```bash
smg \
  --worker-urls http://worker:8000 \
  --jwt-issuer "https://your-org.okta.com/oauth2/default" \
  --jwt-audience "api://smg" \
  --jwt-role-mapping "smg_admins=admin" \
  --jwt-role-mapping "smg_users=user"
```

---

## API Key Authentication

API keys provide a simpler authentication method for service accounts and programmatic access.

### Control Plane API Keys

Configure API keys for control plane access:

```bash
smg \
  --worker-urls http://worker:8000 \
  --control-plane-api-keys "key1:Service Account:admin:sk-your-secret-key-here"
```

**Format**: `id:name:role:key`

| Component | Description |
|-----------|-------------|
| `id` | Unique identifier for the key |
| `name` | Human-readable name/description |
| `role` | Gateway role (`admin` or `user`) |
| `key` | The secret API key value |

SMG refuses to start on a malformed entry, including one with a role other than `admin` or `user`. The error does not echo the entry, since it carries the key.

### Multiple API Keys

```bash
smg \
  --worker-urls http://worker:8000 \
  --control-plane-api-keys "admin1:Admin Service:admin:sk-admin-key-12345" \
  --control-plane-api-keys "user1:Read Only Service:user:sk-readonly-key-67890"
```

A `user` key can read the control plane (`GET` and `HEAD`, except the admin-only reads `GET /config` and `GET /rate-limits/tenants`); any other control plane method answers it with `403` (see [Role-Based Access Control](#role-based-access-control)).

### Environment Variable Configuration

For security, pass API keys via environment variable:

```bash
export CONTROL_PLANE_API_KEYS="admin1:Admin Service:admin:sk-admin-key-12345"
smg --worker-urls http://worker:8000
```

The variable holds one key, and only the Rust `smg` binary reads it; the Python launcher (`smg launch` from pip, and the container image) takes keys only from `--control-plane-api-keys`.

### Using API Keys

Clients authenticate by including the API key in the Authorization header:

```bash
curl -H "Authorization: Bearer sk-admin-key-12345" \
  https://smg.example.com/workers
```

### Security Features

- **Hashed Storage**: Keys are SHA-256 hashed immediately; plaintext keys are never stored in memory
- **Constant-Time Comparison**: Key verification uses constant-time comparison to prevent timing attacks
- **Role-Based Access**: Each key is assigned a specific role limiting its permissions

---

## Data Plane API Key (`--api-key`)

The `--api-key` option configures a single bearer token that does two things:

```bash
smg \
  --worker-urls http://worker:8000 \
  --api-key "shared-secret-key"
```

1. **Gates incoming data plane requests.** The gateway requires every client
   request to data plane routes (`/v1/chat/completions`, `/v1/completions`,
   `/v1/responses`, `/v1/embeddings`, `/v1/rerank`, `/v1/messages`,
   `/v1/realtime/*`, etc.) to present `Authorization: Bearer <api-key>`
   (or a `--tenant-api-key` key). Requests without a valid token receive
   `401 Unauthorized`. Public routes such as `/health` and `/v1/models`
   stay open.
2. **Becomes the API key of startup and discovered workers — except gRPC
   workers.** Workers from `--worker-urls` (and from `--prefill` and
   `--decode`) and workers that Kubernetes service discovery registers get
   the `--api-key` value as their worker API key; a `grpc://` worker is
   handed none, and a discovered pod that answers gRPC registers without
   one. A worker added through `POST /workers` uses only
   the `api_key` in its own spec; SMG logs a warning when one arrives
   without a key while `--api-key` is set.

What reaches a worker depends on the path:

| Path | What the worker receives |
|------|--------------------------|
| HTTP regular router | The client's `Authorization` header as sent, else the worker's API key as `Authorization: Bearer <key>`. A matched gateway key (`--api-key` or a tenant key) is removed at authentication, so the worker receives its own API key or, when it has no key, no `Authorization` header at all. |
| HTTP PD router | The client's allowlisted headers on both the prefill and the decode request, with the same `Authorization` precedence as the regular router: the client's header when one reaches the router, else each worker's own API key as `Authorization: Bearer <key>`. |
| gRPC workers | Never the gateway's `--api-key`. A gRPC worker registered with its own `api_key` receives it as `Authorization: Bearer <key>` metadata on every gRPC call — generation, health checks, load queries, and KV-event subscriptions alike. Without a key in its spec, no `Authorization` metadata. |
| ZMQ workers | No API key and no `Authorization` metadata. |
| SMG's own calls to HTTP workers (health checks, metadata discovery, load polling) | The worker's API key, as `Authorization: Bearer <key>`. |
| External providers | See [External Providers](../../getting-started/external-providers.md#api-key-handling). |

A gRPC worker can carry a key only from its own spec, and only with an explicit `grpc://` URL, which selects the plaintext worker channel — the key travels in clear text. A keyed registration is otherwise refused: one with a `grpcs://` URL (or an `https://` URL on a gRPC worker), because the gRPC worker channel does not support authenticated TLS; one with a bare `host:port` address that answers gRPC, because the plaintext channel must be selected explicitly; and one whose key cannot travel in a gRPC header (a value ending in a space or tab, or holding a control character other than a tab).

Service discovery registers each pod as a bare `host:port`, so SMG reaches it over plain HTTP (or plaintext gRPC). A pod that answers HTTP gets the `--api-key` value as its worker key, which then crosses the network unencrypted; a pod that answers gRPC registers without a key.

This is useful when:

- Clients and workers share a common token
- Workers require authentication (e.g., deployed with API key protection)
- Using DP-aware scheduling that requires authenticated worker queries
- Workers are behind an authentication proxy

Control plane routes (`/workers`, `/wasm`, `/v1/tokenizers`, etc.) use
their own middleware stack. When `--control-plane-api-keys` or
`--jwt-*` are configured they take over as the admin auth backend
(with role-based access control). With this backend, the Rust binary enables
audit logging by default; the Python launcher (pip and container image) requires
`--control-plane-audit-enabled`. When neither auth option is set, admin routes
fall back to the same `--api-key` bearer check that
guards the data plane (tenant keys are never accepted there, and with
only `--tenant-api-key` set, admin routes reject every request with
`401`). If you run with **only** `--api-key`, the same
shared secret therefore gates both the data plane and the control
plane — which is rarely what you want in production. See
[Control Plane Auth](../../getting-started/control-plane-auth.md) for
configuring JWT/OIDC or dedicated control-plane keys.

---

## Role-Based Access Control

SMG implements role-based access control (RBAC) with two primary roles:

### Admin Role

Full access to all control plane APIs:

- Worker management (`/workers`, `/workers/{id}`)
- WASM module management (`/wasm/*`)
- Tokenizer configuration
- System administration
- The admin-only reads: the effective-configuration view ([`GET /config`](../../reference/api/admin.md#effective-configuration)) and the tenant rate-limit document ([`GET /rate-limits/tenants`](../../reference/api/admin.md#tenant-rate-limit-policy))

### User Role

Read-only control plane access: `GET` and `HEAD` on the control plane routes. Every other method answers a `user` credential with `403 Admin role required for this control plane operation`. Two reads are the exception, kept to the `admin` role: `GET /config`, whose view names every worker and store address, and `GET /rate-limits/tenants`; both answer a `user` credential with the same `403`.

Roles don't apply to data plane routes (chat completions, completions, embeddings, and the rest): those accept only `--api-key` and `--tenant-api-key` credentials, never JWTs or control plane API keys. `/v1/models` is public.

### Role Assignment

Roles are assigned through:

1. **JWT Claims**: Via `--jwt-role-mapping` configuration
2. **API Key Configuration**: Via the role component in `--control-plane-api-keys`

If no role can be determined, the user defaults to `user` role for safety.

---

## Audit Logging

SMG provides audit logging for control plane operations to support security monitoring and compliance.

### Configuration

With control plane authentication configured (`--jwt-issuer` with `--jwt-audience`, or `--control-plane-api-keys`), the Rust `smg` binary logs audit events **by default**. To disable:

```bash
smg \
  --worker-urls http://worker:8000 \
  --jwt-issuer "https://auth.example.com" \
  --jwt-audience "smg-gateway" \
  --disable-audit-logging
```

The Python launcher (`smg launch` from pip, and the container image) works the other way around: audit logging is off unless you pass `--control-plane-audit-enabled`, and it has no `--disable-audit-logging` flag. Neither launcher audits admin requests checked by the `--api-key` fallback.

### Audit Log Format

Each audit event is an `INFO` log record with target `smg::audit`; the layout of the record follows your log format (`--log-json` for JSON). A control-plane call writes up to two lines:

- **`control_plane_audit`** — the admission line, written before the handler runs, for every request that reaches the control plane authentication check: successes, `403` role denials, and `401` authentication failures.
- **`control_plane_mutation`** — the outcome line, written once an admitted request other than a `GET` or `HEAD` has run to its answer. It records the HTTP `status` of that answer, an `outcome` of `success` for a 2xx status and `failed` for any other, and the `resource` the handler acted on, when it named one.

Both lines of a mutation carry the same `principal`, `auth_method`, `role`, `method`, `path`, and `request_id`, so one request ID correlates them. A read (`GET` or `HEAD`) writes the admission line alone. A denied or unauthenticated request also writes only the admission line, recording the denial — no handler ran, so there is no outcome line. `--disable-audit-logging` silences both lines.

The outcome line does not depend on the client staying connected. A client that disconnects early abandons only its wait: the mutation still runs to its answer, and the line records the status the handler actually answered. When a handler fails without answering (a panic), the request is answered `500`, and the outcome line says so: `status` `500`, `outcome` `failed`, and no `resource`.

[Graceful shutdown](../reliability/graceful-shutdown.md) counts an admitted mutation among the in-flight requests it drains, so an orderly stop waits for the mutation and its outcome line — including one whose client already left — within the ordinary shutdown grace period. Only a stop that cuts the mutation short, such as the grace period expiring with it still running or the process being killed outright, leaves the admission line standing alone. For an admitted mutation, an admission line with no outcome line therefore means the gateway stopped with it in flight, not that the handler failed; a failure writes a `failed` outcome line.

### Audit Event Fields

| Field | Description |
|-------|-------------|
| `timestamp` | RFC 3339 timestamp of the event |
| `principal` | JWT subject (or its `email`, then `preferred_username`, when `sub` is missing), the API key's `id`, or `unauthenticated` when authentication failed |
| `auth_method` | Authentication method (`jwt`, `api_key`, or `none` when authentication failed) |
| `role` | Role of the principal (`admin`, `user`) |
| `method` | HTTP method (GET, POST, DELETE, etc.) |
| `path` | Request path |
| `resource` | What the handler acted on: a worker ID, a tokenizer ID, WASM module UUIDs (comma-joined for a batch), `secrets` for a [key-file reload](#key-rotation) (`POST /secrets/reload`), or `rate-limits/tenants` for an applied tenant rate-limit policy write (a `PUT /rate-limits/tenants` dry run names none). Only on a `control_plane_mutation` line whose handler named one; left out everywhere else |
| `outcome` | On the admission line, `success` (admitted) or `denied` — decided before the handler runs; on the outcome line, `success` (a 2xx status) or `failed` (any other status) |
| `status` | The HTTP status the request was answered with: the handler's answer, or the `500` recorded for a handler that failed without one. Only on the `control_plane_mutation` line; the admission line carries none |
| `request_id` | Correlation ID for request tracing; a mutation's admission and outcome lines share it |
| `details` | Why the request was denied or failed authentication |

### Viewing Audit Logs

```bash
# Filter for audit logs
RUST_LOG=smg::audit=info smg ...

# Or view in combined logs (both the admission and the outcome lines)
kubectl logs -n inference -l app=smg | grep -E "control_plane_(audit|mutation)"
```

---

## Production Configuration

A production setup combining JWT and API key authentication:

```bash
smg \
  --worker-urls http://worker1:8000 http://worker2:8000 \
  --host 0.0.0.0 \
  --port 8443 \
  --tls-cert-path /etc/certs/server.crt \
  --tls-key-path /etc/certs/server.key \
  --jwt-issuer "https://auth.example.com/realms/production" \
  --jwt-audience "smg-gateway" \
  --jwt-role-mapping "Gateway.Admin=admin" \
  --jwt-role-mapping "Gateway.User=user" \
  --control-plane-api-keys "ci-cd:CI/CD Pipeline:admin:${CI_CD_API_KEY}" \
  --api-key "${DATA_PLANE_API_KEY}"
```

JWT and the control plane key protect the control plane routes. `--api-key` protects the data plane routes, which are open without it.

The example serves on `8443`, not `443`: the published image runs as uid 65532 and the Helm chart drops every capability, so a gateway in that image cannot bind a port below 1024. Put a Service, an ingress or a load balancer in front for `443`, or grant the container `CAP_NET_BIND_SERVICE`.

---

## Kubernetes Deployment

### Secret for API Keys

```yaml
apiVersion: v1
kind: Secret
metadata:
  name: smg-auth
  namespace: inference
type: Opaque
stringData:
  CONTROL_PLANE_API_KEYS: "admin1:Admin:admin:sk-secret-key"
```

### ConfigMap for JWT Configuration

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: smg-config
  namespace: inference
data:
  JWT_ISSUER: "https://auth.example.com/realms/production"
  JWT_AUDIENCE: "smg-gateway"
```

### Deployment

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: smg
  namespace: inference
spec:
  template:
    spec:
      containers:
        - name: smg
          image: lightseekorg/smg:latest
          envFrom:
            - configMapRef:
                name: smg-config
            - secretRef:
                name: smg-auth
          args:
            - --service-discovery
            - --selector
            - app=sglang-worker
            - --jwt-issuer
            - $(JWT_ISSUER)
            - --jwt-audience
            - $(JWT_AUDIENCE)
            - --control-plane-api-keys
            - $(CONTROL_PLANE_API_KEYS)
            - --jwt-role-mapping
            - "Gateway.Admin=admin"
            - --jwt-role-mapping
            - "Gateway.User=user"
            - --control-plane-audit-enabled
```

The container image runs the Python launcher, which does not read `JWT_ISSUER`, `JWT_AUDIENCE`, or `CONTROL_PLANE_API_KEYS` itself, so the `args` pass them as flags; Kubernetes expands each `$(VAR)` reference from the container's environment. `--control-plane-audit-enabled` turns on audit logging, which the Python launcher leaves off by default.

This manifest passes the keys as a flag value, which is fixed until the pod restarts: a changed Secret takes effect only when new pods start. To rotate keys without a restart, mount the Secret as a file instead, point `--control-plane-api-keys-file` at it, and reload — see [Key Rotation](#key-rotation) below. The [Helm chart](../../getting-started/index.md#helm) mounts the control-plane keys as a file this way.

---

## Key Rotation

API keys the gateway read from files at startup — `--api-key-file`, `--tenant-api-keys-file`, and `--control-plane-api-keys-file`, or the environment variables naming those files — can be rotated without a restart: update the files (in Kubernetes, the Secret behind the mount), then run a reload. A key given as a flag or environment value is fixed for the life of the process; a reload keeps it and rebuilds the key set from that fixed part and the files' keys. The route and the flag below work the same under the Rust binary, the Python launcher (`pip install smg`), and the container image.

### Reload on Demand

An `admin` credential puts rotated key files in force with one call:

```bash
curl -X POST -H "Authorization: Bearer sk-admin-key-12345" \
  https://smg.example.com/secrets/reload
```

The gateway reads every key file again by the same rules and parsers as at startup, checks the key set that would be in force, and swaps each set once. A `200` reports the files read and whether the serving and the control-plane key sets changed.

A `409` means no key came from a file at start, so there is nothing to reload. On a `422` a file could not be used — unreadable, unparsable, or breaking a startup rule such as an unknown role or a key value used twice — and every key in force stands: a reload applies wholly or not at all. The error names the setting and the file path, never a key. See the [route reference](../../reference/api/admin.md#key-reload) for the response shapes.

The route is mounted only when control-plane auth is configured (`404` without it) and, as a mutation, is kept to the `admin` role. A successful reload is recorded on the [audit log](#audit-logging)'s outcome line with `resource` `secrets`, and [`GET /config`](../../reference/api/admin.md#effective-configuration) then names the keys in force by their new fingerprints and entry counts.

### Automatic Reload

`--secrets-auto-reload` makes the gateway watch its key files and its TLS files, and put a changed file in force without a restart. A changed key file runs the same reload as the route:

```bash
smg launch \
  --worker-urls http://worker:8000 \
  --api-key-file /etc/smg/keys/api-key \
  --control-plane-api-keys-file /etc/smg/keys/control-plane \
  --secrets-auto-reload
```

The watch covers each key file's directory, so it catches a file rewritten in place, swapped in by rename, or rotated by Kubernetes updating a mounted Secret (which swaps a symlink beside the files). A burst of writes settles into one reload rather than one per event, and the files are read once more as the watch starts, so a rotation in the gap between startup and the watch is not lost.

A change that cannot be applied is logged as a warning and the keys in force stand, exactly as on a `422` from the route. A watched directory that is removed or moved away is logged once and watched again when it exists, with one reload then.

The same watch extends to the TLS files the start read: the server certificate, key and inbound client CA bundles (`--tls-cert-path`, `--tls-key-path`, `--tls-client-ca-paths`), and the client certificate, key and CA bundles toward workers (`--client-cert-path`, `--client-key-path`, `--ca-cert-paths`). A changed file is loaded in place, so new connections use the rotated material without a restart, and one that cannot be used is logged as a warning and leaves the active TLS configuration serving. These files reload only through the watch — `POST /secrets/reload` covers keys alone. See [Configure TLS](../../getting-started/tls.md) for what a rotation means for connections already open.

A directory that cannot be watched fails the start with an error naming `--secrets-auto-reload` and the directory; on Linux, the error also names the inotify limit to raise when one caused the failure (`fs.inotify.max_user_watches` when the watch limit was hit; `fs.inotify.max_user_instances`, or the process's open-file limit, when the cause was "too many open files"). Set with no key or TLS file to watch, the gateway logs a warning and starts. The startup log's `CREDENTIAL SOURCES` record says which it is in its `secrets_auto_reload` field — `off`, `on` with the settings whose files are watched, or `on (no file to watch)`.

### What a Reload Covers

Requests already in flight finish under the keys they were admitted with; every request after the swap is checked against the new set. A reload never turns authentication on or off — an empty key file is refused, so a plane keyed at start stays keyed — and it covers only the API keys the gateway accepts:

- The shared key the gateway **sends upstream** is not rotated: startup and discovered HTTP workers keep the start's `--api-key` value as their worker key until a restart. A reload changes only what the gateway accepts from clients, so rotate a secret the gateway shares with its workers by restarting the gateway.
- TLS certificates, private keys and CA bundles are not re-read by the route; under `--secrets-auto-reload` the gateway watches them and loads a changed file in place, as [Automatic Reload](#automatic-reload) describes ([Configure TLS](../../getting-started/tls.md)).
- The store connection URLs (`--postgres-db-url-file`, `--redis-url-file`) are read once at startup.

When no control-plane auth is configured, the admin routes fall back to the shared `--api-key`, and that fallback follows the shared key's file through a reload too. The reload route itself is not mounted in that posture, so rotate with `--secrets-auto-reload` there.

---

## Troubleshooting

### JWT Validation Failures

**Symptom**: `Invalid JWT` or `Token validation failed` errors

**Solutions**:

1. Verify issuer URL matches exactly (including trailing slash):
   ```bash
   curl https://auth.example.com/.well-known/openid-configuration
   ```

2. Verify audience claim matches your configuration:
   ```bash
   echo "YOUR_JWT" | cut -d. -f2 | base64 -d | jq .
   ```

3. Check clock synchronization (JWT validation uses time-based claims and allows 30 seconds of clock skew)

4. Verify JWKS endpoint is accessible from the SMG pod

### API Key Not Working

**Symptom**: `Invalid authentication token` errors

**Solutions**:

1. Verify key format is correct: `id:name:role:key`
2. Check for special characters that may need escaping
3. Ensure the Authorization header format is correct: `Bearer <key>`

### Role Mapping Issues

**Symptom**: Users getting wrong permissions

**Solutions**:

1. Check which claim contains roles in your JWT
2. Verify role mapping syntax: `idp_role=gateway_role`
3. Check if role claim name needs to be specified with `--jwt-role-claim`

---

## Security Best Practices

<div class="grid" markdown>

<div class="card" markdown>

### :material-shield-lock: Use HTTPS

Always enable TLS for the gateway in production.

</div>

<div class="card" markdown>

### :material-key-change: Rotate Keys

Regularly rotate API keys and use short-lived JWT tokens. Keys read from files rotate without a restart.

[Key Rotation →](#key-rotation)

</div>

<div class="card" markdown>

### :material-account-lock: Least Privilege

Assign `user` role by default, `admin` only when needed.

</div>

<div class="card" markdown>

### :material-clipboard-text: Enable Auditing

Keep audit logs for security monitoring and compliance.

</div>

</div>

---

## What's Next?

<div class="grid" markdown>

<div class="card" markdown>

### :material-traffic-light: Rate Limiting

Protect against overload and abuse.

[Rate Limiting →](../reliability/rate-limiting.md)

</div>

<div class="card" markdown>

### :material-shield-check: High Availability

Deploy SMG in a highly available configuration.

[High Availability →](../architecture/high-availability.md)

</div>

<div class="card" markdown>

### :material-chart-box: Metrics Reference

Count `401` and `403` responses by path with `smg_http_responses_total`.

[Metrics Reference →](../../reference/metrics.md)

</div>

</div>
