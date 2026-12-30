---
title: Configure TLS
---

# Configure TLS

This guide shows how to serve SMG over HTTPS, how to require client certificates from the gateway's own callers (inbound mTLS), and how to present a client certificate to workers that require mutual TLS (mTLS).

<div class="prerequisites" markdown>

#### Before you begin

- Completed the [Getting Started](index.md) guide
- TLS certificates (or follow the steps below to generate them)

</div>

---

## Overview

SMG supports TLS configurations for securing communications:

| Configuration | Purpose | Status |
|---------------|---------|--------|
| **Server TLS** | HTTPS for client → gateway communication | Available |
| **Inbound client mTLS** | Client certificate verification on the gateway's HTTPS listeners (client → gateway) | Available (`--tls-client-ca-paths`, `--tls-client-auth`) |
| **Client mTLS** | Mutual TLS for gateway → HTTP worker communication | Python launcher only |
| **gRPC worker transport** | Gateway → gRPC worker (`grpc://`) connections | Plaintext; mTLS through a service mesh |
| **Mesh mTLS** | Mutual TLS for router → router communication in the [high-availability mesh](../concepts/architecture/high-availability.md#mesh-mtls) | Available (`--mesh-tls-*` flags) |

!!! info "Client mTLS"
    The client certificate flags (`--client-cert-path`, `--client-key-path`, and `--ca-cert-paths`) exist only in the Python launcher: `smg launch` from pip, and the container image. The Rust `smg` binary has no client certificate flags in v1.11.0. See [Client mTLS to Workers](#client-mtls-to-workers).

---

## Generate Certificates

For testing, generate self-signed certificates:

### Step 1: Create CA

```bash
# Generate CA private key
openssl genrsa -out ca.key 4096

# Generate CA certificate
openssl req -new -x509 -days 365 -key ca.key -out ca.crt \
  -subj "/CN=SMG CA/O=SMG"
```

### Step 2: Create server certificate

```bash
# Generate server private key
openssl genrsa -out server.key 2048

# Generate server CSR
openssl req -new -key server.key -out server.csr \
  -subj "/CN=smg.example.com/O=SMG"

# Set the DNS name that HTTPS clients will verify
cat > server.ext <<'EOF'
subjectAltName = DNS:smg.example.com
EOF

# Sign with CA and include the DNS subject alternative name (SAN)
openssl x509 -req -days 365 -in server.csr \
  -CA ca.crt -CAkey ca.key -CAcreateserial \
  -extfile server.ext -out server.crt
```

### Step 3: Create client certificate (for mTLS to workers)

!!! note "Only for setups that verify a client certificate"
    Skip this step unless your workers require a client certificate from the gateway, or the gateway requires one from its own callers. The gateway presents this certificate to workers through the Python launcher's `--client-cert-path` and `--client-key-path` flags; a caller presents one like it under [inbound mTLS](#require-client-certificates-inbound-mtls).

```bash
# Generate client private key
openssl genrsa -out client.key 2048

# Generate client CSR
openssl req -new -key client.key -out client.csr \
  -subj "/CN=smg-client/O=SMG"

# Sign with CA
openssl x509 -req -days 365 -in client.csr \
  -CA ca.crt -CAkey ca.key -CAcreateserial \
  -out client.crt
```

---

## Enable Server TLS

Serve the gateway over HTTPS.

### Configuration

```bash
smg \
  --worker-urls http://worker:8000 \
  --tls-cert-path /path/to/server.crt \
  --tls-key-path /path/to/server.key \
  --host 0.0.0.0 \
  --port 8443
```

Set both flags or neither: SMG refuses to start with only one of them, or when it can't read one of the files. Both files are PEM. The example serves on `8443`: the published image runs as uid 65532 with every capability dropped by the Helm chart, so it cannot bind a port below 1024; put a Service, an ingress or a load balancer in front for `443`.

HTTPS covers the data listener (`--port`); when `--admin-port` puts the control plane on an [admin listener](control-plane-auth.md#admin-listener) of its own, that listener presents the same certificate and enforces the same [client-certificate policy](#require-client-certificates-inbound-mtls). The metrics listener (`--prometheus-port`) and the probe listener (`--health-check-port`, see [Gateway Probe Endpoints](../concepts/reliability/health-checks.md#gateway-probe-endpoints)) stay plain HTTP.

The TLS policy is fixed: TLS 1.2 and 1.3 only (a client limited to TLS 1.1 or older cannot connect), with rustls' default cipher suites, and no flag for a minimum version, a cipher list or SNI-based certificate selection. Plain HTTP sent to the TLS port is refused at the handshake.

The certificate and key are read at start-up. Under [`--secrets-auto-reload`](../concepts/security/authentication.md#automatic-reload) the gateway also watches both files and puts a renewed pair in force without a restart: new connections handshake with the new certificate, and a file that cannot be used is logged as a warning and leaves the active one serving. Without the flag, a renewed certificate takes effect at the next restart.

At startup SMG also checks the Unix mode of each TLS private key file it was given: the server key (`--tls-key-path`), the client key (`--client-key-path`), the Grand Central controller client key (`--grand-central-client-key-path`), and the mesh key (`--mesh-tls-key`, see [Mesh mTLS](../concepts/architecture/high-availability.md#mesh-mtls)). A key owned by the user the gateway runs as should be `0600` or `0400`: any permission bit for its group or for others triggers a warning. A key another user owns — a secret volume's key, or a `root:ssl-cert` key — may also be group-readable (`0640`), since group read is how the gateway reads it at all; group write, or any permission for others, still warns. The warning is one log line per key, naming the file, the flag and the mode — never the key's content. It does not block startup: a secret manager may tighten the mode after the file lands.

### Verification

```bash
curl --cacert ca.crt https://smg.example.com/health
```

---

## Require Client Certificates (Inbound mTLS)

The gateway's HTTPS listeners can verify client certificates. Give the gateway the CA certificates that callers' certificates must chain to — the flags exist on the Rust `smg` binary and the Python launcher alike:

```bash
smg \
  --worker-urls http://worker:8000 \
  --tls-cert-path /path/to/server.crt \
  --tls-key-path /path/to/server.key \
  --tls-client-ca-paths /path/to/ca.crt \
  --host 0.0.0.0 \
  --port 8443
```

| Flag | Description |
|------|-------------|
| `--tls-client-ca-paths` | One or more CA certificates (PEM) that inbound client certificates must chain to. Takes several paths after one flag, and the flag can repeat. Requires `--tls-cert-path` and `--tls-key-path`. |
| `--tls-client-auth` | Verification mode: `required` (the default when client CAs are given) or `optional`. Needs `--tls-client-ca-paths`. |

Under `required`, a client that presents no certificate, or one that does not verify against the CA bundle, is rejected at the handshake. Under `optional`, a client without a certificate connects, but a presented certificate is still verified and rejected when it fails — useful while callers gain certificates gradually. Either flag without its prerequisite refuses startup. TLS session resumption is off while client CAs are configured, so every new connection is a full handshake against the current bundle.

The policy covers the data listener and, when `--admin-port` is set, the [admin listener](control-plane-auth.md#admin-listener), which serves the same TLS configuration. The metrics and probe listeners stay plain HTTP. A client certificate authenticates the connection, not the request: API keys and JWTs ([Authentication](../concepts/security/authentication.md)) apply unchanged.

A test call presents the client certificate from [Step 3](#step-3-create-client-certificate-for-mtls-to-workers):

```bash
curl --cacert ca.crt --cert client.crt --key client.key https://smg.example.com/health
```

### Client Identity

The verified leaf certificate's identity is attached to each request on the connection and recorded on the request's log span as `client_cert_subject` (the subject distinguished name) and `client_cert_spiffe_uri` (the first `spiffe://` URI subject alternative name, when the certificate carries one). The identity is not forwarded to workers as HTTP headers.

### Rotate the Client CA Bundle

Under [`--secrets-auto-reload`](../concepts/security/authentication.md#automatic-reload) the gateway watches the client CA files together with the server certificate and key, and swaps a changed bundle in without a restart; a bundle that cannot be used is logged as a warning and leaves the active one in force. New connections handshake against the new bundle at once, and established keep-alive connections are re-checked:

- A rotation that only adds CAs leaves valid connections serving.
- A rotation that removes the CA a connected client was verified against answers that client's next request with `421 Misdirected Request` and the body `client certificate trust bundle rotated; reconnect required`, then closes the connection — `Connection: close` on HTTP/1.1, a GOAWAY frame on HTTP/2, with about a second for responses in flight to finish. Reconnecting with a certificate the new bundle trusts restores service; without one, the new handshake is refused.

Without the flag, the bundle read at start-up stands until a restart.

---

## Client mTLS to Workers

When your workers serve HTTPS and verify client certificates, give the gateway a client certificate and its key, plus the CA that signed the workers' server certificates:

```bash
smg launch \
  --worker-urls https://worker1:8443 https://worker2:8443 \
  --client-cert-path /path/to/client.crt \
  --client-key-path /path/to/client.key \
  --ca-cert-paths /path/to/ca.crt
```

| Flag | Description |
|------|-------------|
| `--client-cert-path` | Client certificate (PEM) that the gateway presents to workers. Set it together with `--client-key-path`. |
| `--client-key-path` | Private key (PEM) for the client certificate. |
| `--ca-cert-paths` | One or more CA certificates (PEM) that the gateway trusts, in addition to the system's trusted roots, when it verifies worker certificates. Takes several paths after one flag, and the flag can repeat. |

- These flags belong to the Python launcher (`smg launch` from pip, and the container image). The Rust `smg` binary does not accept them.
- SMG reads the files at startup, and under [`--secrets-auto-reload`](../concepts/security/authentication.md#automatic-reload) watches them and puts a changed file in force without a restart; a file that cannot be used leaves the active configuration standing. Setting only one of `--client-cert-path` and `--client-key-path`, or passing a file it can't read, stops startup.
- The startup permission check described in [Enable Server TLS](#enable-server-tls) covers the client key too: an over-permissive mode logs one warning, and the gateway still starts.
- The certificate and CAs apply to the gateway's HTTPS connections only: the per-worker clients that send requests, health probes and admin calls to HTTP workers, and the shared client for external providers and model discovery. gRPC workers (`grpc://`, `grpcs://`) don't use them; see [Gateway to gRPC Workers](#gateway-to-grpc-workers).

If you run the Rust binary, terminate mTLS toward the workers outside SMG, for example with a service mesh (such as Istio) or a sidecar proxy.

---

## Gateway to gRPC Workers

The connection from the gateway to a gRPC worker (a `grpc://` URL, or a pod that service discovery registered) is plaintext, and neither end can be configured otherwise:

- The gateway builds every gRPC channel with the same keep-alive and window profile and attaches no TLS configuration to it: no server-certificate verification, no CA bundle and no client certificate. `--client-cert-path`, `--client-key-path` and `--ca-cert-paths` act on the HTTPS clients above and change nothing on a gRPC dial. A `grpcs://` URL is accepted, but the dial fails at once: the log shows `grpc health check failed for explicitly configured worker URL grpcs://...: gRPC connection failed: transport error`, the registration is retried, and the worker never registers.
- The vLLM gRPC entrypoint, and the TokenSpeed and MLX servicers, listen on an insecure port only. The SGLang servicer accepts `--ssl-certfile` and `--ssl-keyfile` and, when both are set, serves TLS on its port. It also accepts `--ssl-ca-certs` and reads the CA file (re-reading it under `--enable-ssl-refresh`), but the servicer never requests a client certificate, so the flag does not enable client-certificate authentication: a client without a certificate still connects. That hop is not mutually authenticated either.

SMG has no native TLS on the gRPC channel. The supported way to encrypt and authenticate this hop is a service mesh: run the gateway and the workers with sidecar proxies (for example Istio or Linkerd) in strict mutual-TLS mode. The gateway keeps dialing `grpc://` to its local proxy, and the proxies secure the connection between the pods. What to check in the mesh configuration:

- **HTTP/2 passthrough.** The proxies must treat the worker port as gRPC (HTTP/2), for example through a Service port named `grpc-<name>` or `appProtocol: grpc`, so the long-lived streams are proxied as streams rather than buffered: one `Generate` stream per in-flight request, and one `SubscribeKvEvents` stream per worker, open for as long as the worker is registered. Under a cache-aware routing policy the stream carries the worker's KV cache events with its load records riding them. Under any other policy the gateway subscribes in loads-only mode whenever [load monitoring](../reference/configuration.md#load-monitoring-configuration) wants the worker's loads — always by default, and under `--disable-load-monitoring` only when a load-aware policy, `--dp-minimum-tokens-scheduler`, `--engine-metrics` or overload protection needs them — and the stream carries the load records alone, served by the worker's servicer even when the engine's KV events are off.
- **Pod-IP destinations.** Service discovery registers each pod as `grpc://<pod-ip>:<port>`, not by Service name. Confirm that the mesh applies mutual TLS to connections addressed directly to the pod IPs of workloads in the mesh, or pass `--worker-urls` with names the mesh routes.
- **Keepalive and idle timeouts.** The gateway sends an HTTP/2 keepalive ping every 30 seconds on each channel and expects the answer within 10 seconds; a connect attempt is bounded at 10 seconds. The local proxy answers the pings itself, so a worker that dies behind a live proxy is noticed by failing requests and by the health probe (every `--health-check-interval-secs` seconds, 60 by default, after `--health-failure-threshold` consecutive failures, 3 by default), not by the keepalive. On the `SubscribeKvEvents` stream the worker's servicer sends a load-only heartbeat after one second of silence, and every five seconds on an idle engine. The heartbeats flow from the moment the gateway subscribes — before the stream's first KV-event batch they carry sequence 0 — so a proxy's per-stream idle timeout (Envoy's default is five minutes) does not reset the stream, even on a fresh subscription to an idle engine. When a stream does drop, the gateway reconnects it with backoff; a KV-events subscription resumes from its last sequence, and a loads-only subscription simply subscribes again.

---

## Full TLS Configuration

With the Rust `smg` binary, TLS covers the gateway's own listeners:

```bash
smg \
  --worker-urls http://worker1:8000 http://worker2:8000 \
  --tls-cert-path /etc/certs/server.crt \
  --tls-key-path /etc/certs/server.key \
  --api-key "${API_KEY}" \
  --host 0.0.0.0 \
  --port 443
```

With the Python launcher, one command can serve HTTPS and present a client certificate to HTTPS workers:

```bash
smg launch \
  --worker-urls https://worker1:8443 https://worker2:8443 \
  --tls-cert-path /etc/certs/server.crt \
  --tls-key-path /etc/certs/server.key \
  --client-cert-path /etc/certs/client.crt \
  --client-key-path /etc/certs/client.key \
  --ca-cert-paths /etc/certs/ca.crt \
  --api-key "${API_KEY}" \
  --host 0.0.0.0 \
  --port 443
```

---

## Kubernetes with cert-manager

Use cert-manager for automatic certificate management.

### Step 1: Install cert-manager

```bash
kubectl apply -f https://github.com/cert-manager/cert-manager/releases/download/v1.14.0/cert-manager.yaml
```

### Step 2: Create Certificate

Before continuing, create the `inference` namespace and configure a `ClusterIssuer` named `letsencrypt-prod` for your domain and ACME challenge method. Installing cert-manager does not create this issuer. Follow the [cert-manager issuer configuration guide](https://cert-manager.io/docs/configuration/acme/) and confirm the issuer is ready:

```bash
kubectl wait --for=condition=Ready clusterissuer/letsencrypt-prod --timeout=120s
```

```yaml title="smg-certificate.yaml"
apiVersion: cert-manager.io/v1
kind: Certificate
metadata:
  name: smg-tls
  namespace: inference
spec:
  secretName: smg-tls-secret
  issuerRef:
    name: letsencrypt-prod
    kind: ClusterIssuer
  dnsNames:
    - smg.example.com
```

Apply the certificate and wait for issuance before mounting its secret:

```bash
kubectl apply -f smg-certificate.yaml
kubectl wait --for=condition=Ready certificate/smg-tls -n inference --timeout=300s
```

### Step 3: Mount in deployment

```yaml
spec:
  containers:
    - name: smg
      volumeMounts:
        - name: tls-certs
          mountPath: /etc/certs
          readOnly: true
      args:
        - --tls-cert-path
        - /etc/certs/tls.crt
        - --tls-key-path
        - /etc/certs/tls.key
  volumes:
    - name: tls-certs
      secret:
        secretName: smg-tls-secret
```

---

## Verification

### Test server TLS

```bash
# With CA certificate
curl --cacert ca.crt https://smg.example.com/health

# Check certificate details
openssl s_client -connect smg.example.com:443 -showcerts
```

### Test worker connectivity

```bash
# Check SMG logs for worker connections
kubectl logs -n inference -l app=smg | grep -i worker

# Verify worker connection via control plane API
curl --cacert ca.crt https://smg.example.com/workers
```

---

## Troubleshooting

??? question "Certificate verification failed"

    1. Verify CA certificate matches:
    ```bash
    openssl verify -CAfile ca.crt server.crt
    ```

    2. Check certificate expiration:
    ```bash
    openssl x509 -in server.crt -noout -dates
    ```

    3. Verify hostname matches:
    ```bash
    openssl x509 -in server.crt -noout -text | grep DNS
    ```

??? question "Connection refused"

    1. Check SMG is listening on correct port:
    ```bash
    netstat -tlnp | grep smg
    ```

    2. Verify TLS configuration in logs:
    ```bash
    smg --tls-cert-path ... 2>&1 | grep -i tls
    ```

??? question "Handshake failure"

    1. Check TLS version compatibility
    2. Verify cipher suite support
    3. Ensure certificate chain is complete

---

## What's Next?

- [Monitoring](monitoring.md) — Set up observability and alerts
- [Authentication Concepts](../concepts/security/authentication.md) — Security architecture and controls
