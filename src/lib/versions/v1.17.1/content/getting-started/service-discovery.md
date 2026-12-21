---
title: Service Discovery
---

# Service Discovery

SMG can automatically discover workers in Kubernetes by watching pods with label selectors. Workers are registered when their pods become Ready and are drained and removed when pods scale down, terminate, or turn unready — no manual URL management needed.

<div class="prerequisites" markdown>

#### Before you begin

- Completed the [Getting Started](index.md) guide
- A Kubernetes cluster with worker pods deployed
- `kubectl` configured for your cluster

</div>

---

## Basic Setup

Enable service discovery with a label selector that matches your worker pods:

```bash
smg \
  --service-discovery \
  --selector app=sglang-worker \
  --service-discovery-namespace inference \
  --service-discovery-port 8000
```

SMG keeps a local cache of the matching pods, registers a worker for each Ready pod, and removes workers whose pods go away. Every pod change triggers a reconcile pass, and a full pass also runs every `--discovery-check-interval-secs` seconds (default `30`), so changes missed while the watch was disconnected still converge.

### Parameters

| Parameter | Default | Description |
|-----------|---------|-------------|
| `--service-discovery` | `false` | Enable Kubernetes service discovery |
| `--selector` | — | Label selector for worker pods (required unless PD or EPD mode is on) |
| `--service-discovery-namespace` | (all namespaces) | Kubernetes namespace to watch |
| `--service-discovery-port` | `80` | Worker port for pods without a `smg.ai/worker-ports` annotation |

`--service-discovery` is the legacy spelling of `--discovery-provider kubernetes` — give one or the other, not both. Kubernetes is one of four providers: `--discovery-provider file` reads workers from a JSON manifest on disk, `slurm` discovers a worker on every node of each running Slurm job you name, and `consul` registers the instances of a Consul service whose health checks all pass. [File-Based Discovery](../concepts/architecture/service-discovery.md#file-based-discovery) and [Slurm Discovery](../concepts/architecture/service-discovery.md#slurm-discovery) cover those two in depth; the [configuration reference](../reference/configuration.md#file-consul-and-slurm-providers) documents the flags of all three, including Consul's.

Connection mode (HTTP vs gRPC) is probed automatically during worker registration, so no protocol flag is required: both protocols are probed in parallel and the one that answers is kept, with HTTP preferred when both answer. With the gateway's `--api-key` set, gRPC is probed first, without the key, and preferred — a worker that answers it registers as gRPC with the key withheld — and HTTP, probed with the key, is kept only when nothing answers gRPC (see [Registration Flow](../concepts/architecture/service-discovery.md#registration-flow)).

Service discovery also turns on IGW mode (`--enable-igw`) automatically — except in SGLang EPD mode (`--epd-disaggregation --backend sglang`), which refuses IGW at startup and runs discovery without it (see [Prepared Input (SGLang)](../concepts/routing/pd-disaggregation.md#prepared-input-sglang)).

---

## Multiple Engines per Pod

If a pod runs several engine servers, list their ports in the `smg.ai/worker-ports` annotation — at most 256 of them. SMG registers one worker per port:

```yaml
metadata:
  labels:
    app: sglang-worker
  annotations:
    smg.ai/worker-ports: "8000,8001,8002,8003"
```

Pods without the annotation get a single worker at `--service-discovery-port`. If the annotation is invalid or lists more than 256 entries, SMG logs a warning and falls back to that port.

---

## Label Selectors

### Single Label

```bash
smg --service-discovery --selector app=vllm
```

### Multiple Labels

Pass multiple `key=value` pairs separated by spaces:

```bash
smg --service-discovery --selector app=sglang environment=production
```

Matches pods that carry every listed label.

---

## PD Disaggregation Discovery

For prefill-decode deployments, use separate selectors:

```bash
smg launch \
  --service-discovery \
  --pd-disaggregation \
  --prefill-selector app=vllm role=prefill \
  --decode-selector app=vllm role=decode \
  --service-discovery-namespace inference \
  --service-discovery-port 8000
```

Label your pods accordingly, and annotate prefill pods with their bootstrap port. vLLM pods also declare their KV connector, and Mooncake prefill pods their KV engine id:

```yaml
# Prefill worker pod
metadata:
  labels:
    app: vllm
    role: prefill
  annotations:
    sglang.ai/bootstrap-port: "8998"         # SGLang, TokenSpeed, vLLM Mooncake
    smg.ai/kv-connector: MooncakeConnector   # vLLM: NixlConnector, MooncakeConnector, or a KV-store connector
    smg.ai/kv-engine-id: prefill-0           # vLLM Mooncake: engine_id from --kv-transfer-config

# Decode worker pod
metadata:
  labels:
    app: vllm
    role: decode
  annotations:
    smg.ai/kv-connector: MooncakeConnector   # vLLM only
```

- vLLM's HTTP server does not report its KV connector, so HTTP vLLM workers need `smg.ai/kv-connector` for a KV handoff. gRPC workers report it themselves.
- On a pod that runs several workers (`smg.ai/worker-ports`), `smg.ai/kv-engine-id` needs a comma-separated list with one distinct id per port, in order. `sglang.ai/bootstrap-port` takes either one port for all of them or one port per worker port.
- `--kv-connector-annotation` and `--kv-engine-id-annotation` rename the two `smg.ai/kv-*` annotations.
- A `smg.ai/pairing-protocol` pod label (renamed by `--pairing-protocol-label`) sets its workers' [pairing protocol](../concepts/routing/pd-disaggregation.md#explicit-pairing-protocol), outranking the protocol an engine reports about itself (`SMG_PAIRING_PROTOCOL`): a prefill and a decode that both carry one pair only when the values are equal, and nothing except the runtime is then compared. When only one leg carries a protocol, the default `lenient` pairing mode falls back to the facts the engines report, and only `--pd-pairing-mode strict` refuses the pair — so to isolate a rollout, label its prefill and decode pods together.
- Editing these annotations or the pairing-protocol label on a live pod updates its registered workers in place on a later reconcile pass; no pod replacement is needed.
- Service discovery turns on IGW mode automatically — except in SGLang EPD (`--epd-disaggregation --backend sglang`), which refuses IGW and runs discovery without it. The PD or EPD mode and the per-role policies are kept either way.
- For EPD, use `--epd-disaggregation` and add an `--encode-selector`; encode pods take the bootstrap-port annotation too.

See [PD Disaggregation Discovery](../concepts/architecture/service-discovery.md#pd-disaggregation-discovery) for the annotation formats and a full pod example.

---

## RBAC

SMG's informer lists and watches pods and reads no other resources. Apply these resources to your cluster:

```yaml
apiVersion: v1
kind: ServiceAccount
metadata:
  name: smg
  namespace: inference
---
apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata:
  name: smg-discovery
  namespace: inference
rules:
  - apiGroups: [""]
    resources: ["pods"]
    verbs: ["get", "list", "watch"]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: RoleBinding
metadata:
  name: smg-discovery
  namespace: inference
subjects:
  - kind: ServiceAccount
    name: smg
    namespace: inference
roleRef:
  kind: Role
  name: smg-discovery
  apiGroup: rbac.authorization.k8s.io
```

Without `--service-discovery-namespace`, SMG watches all namespaces: use a `ClusterRole` and `ClusterRoleBinding` with the same rule instead.

---

## Deployment Example

### SMG Deployment

```yaml
apiVersion: apps/v1
kind: Deployment
metadata:
  name: smg
  namespace: inference
spec:
  replicas: 1
  selector:
    matchLabels:
      app: smg
  template:
    metadata:
      labels:
        app: smg
    spec:
      serviceAccountName: smg
      containers:
        - name: smg
          image: ghcr.io/smg-project/smg:latest
          args:
            - --service-discovery
            - --selector=app=sglang-worker
            - --service-discovery-namespace=inference
            - --service-discovery-port=8000
            - --policy=cache_aware
          ports:
            - containerPort: 30000
              name: http
```

### Worker StatefulSet

```yaml
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: sglang-worker
  namespace: inference
spec:
  serviceName: sglang-worker
  replicas: 3
  selector:
    matchLabels:
      app: sglang-worker
  template:
    metadata:
      labels:
        app: sglang-worker
    spec:
      # Includes the preStop wait, engine shutdown, and scheduling margin.
      terminationGracePeriodSeconds: 180
      containers:
        - name: sglang
          image: lmsysorg/sglang:latest
          lifecycle:
            preStop:
              exec:
                command: ["sleep", "135"]
          args:
            - --model-path=meta-llama/Llama-3.1-8B-Instruct
            - --port=8000
          ports:
            - containerPort: 8000
          readinessProbe:
            httpGet:
              path: /health
              port: 8000
            periodSeconds: 10
```

The readiness probe matters: SMG registers a pod only once its `Ready` condition is `True`, and drains its workers as soon as it turns unready.

---

## Rollouts and Draining

When SMG observes a pod's `deletionTimestamp`, selector change, or failed readiness condition, it stops routing new requests to that pod's workers. They enter `Draining`, then leave the registry after `--drain-settle-secs` (default `5`). A non-terminating pod can be registered again when it becomes Ready.

The settle window does not keep the engine process alive or wait for its active stream count to reach zero. Existing streams can finish only while the engine and its connections remain available. Increasing `--drain-settle-secs` alone cannot protect them from an engine that exits on SIGTERM.

The worker example above delays SIGTERM with a `preStop` hook. Its illustrative 135-second wait allows 10 seconds for discovery to observe termination, the 5-second settle window, and up to 120 seconds for the longest remaining request. Size these values for your workload, including queued requests, and check that the image contains `sleep`. Configure the hook on each engine container, including vLLM workers, rather than only on the gateway.

[Kubernetes runs `preStop` before sending TERM](https://kubernetes.io/docs/concepts/containers/container-lifecycle-hooks/), and the pod's termination grace period includes the hook. The example reserves 30 seconds for engine shutdown after the wait, plus 15 seconds of scheduling margin. Adjust that margin for your environment. Set `terminationGracePeriodSeconds` above the entire hook plus engine shutdown budget; an exhausted grace period ends in SIGKILL. A tested engine shutdown mode that stops admission and waits for active generations can replace the sleep.

Verify this with long streamed requests during a one-pod rollout: observe the worker leave routing, confirm its existing streams complete, then confirm the engine exits within the pod grace period. Discovery delays and unbounded streams need an explicit operational limit; a fixed sleep is not a guarantee against forced deletion or node failure. See [Worker Draining](../concepts/reliability/graceful-shutdown.md#worker-draining).

With service discovery on, worker auto-recovery (`--remove-unhealthy-workers`) is also on by default for the workers discovery registered: one that reaches `Failed` is removed, and discovery registers it again while its pod is still Ready. See [Health Checks](../concepts/reliability/health-checks.md#worker-auto-recovery).

---

## Verify

```bash
# If SMG runs in the cluster, forward its port first
kubectl -n inference port-forward deployment/smg 30000:30000 &

# Check discovered workers, their state, and the pod behind each one
curl -s http://localhost:30000/workers | jq '.workers[] | {url, status, pod: .labels["smg.ai/pod-name"]}'

# Check pod labels match selector
kubectl get pods -n inference -l app=sglang-worker

# Verify RBAC permissions
kubectl auth can-i list pods -n inference --as=system:serviceaccount:inference:smg
kubectl auth can-i watch pods -n inference --as=system:serviceaccount:inference:smg
```

---

## Troubleshooting

| Symptom | Cause | Solution |
|---------|-------|----------|
| No workers discovered | Wrong selector, or pods not Ready | Verify labels match: `kubectl get pods -l <selector>`, and check the `READY` column |
| RBAC error | Missing permissions | Apply Role and RoleBinding above |
| Only one worker per multi-engine pod | `smg.ai/worker-ports` missing, invalid, or over 256 entries | Check the pod annotation; SMG logs a warning for invalid or too-long values |
| Workers not ready | Health check failing | Check worker health endpoint |
| Workers not added or removed | Watch cannot reach the API server | Check Kubernetes API connectivity; discovery converges once the watch reconnects |

---

## Next Steps

- [Service Discovery Concepts](../concepts/architecture/service-discovery.md) — Reconcile loop, worker lifecycle, fleet-scale tuning, monitoring metrics
- [Health Checks](../concepts/reliability/health-checks.md) — Worker states and auto-recovery
- [Load Balancing](load-balancing.md) — Choose a routing policy for discovered workers
- [PD Disaggregation](pd-disaggregation.md) — Full PD setup with SGLang and vLLM
