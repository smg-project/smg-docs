---
title: Grand Central Controller
---

# Grand Central Controller Reference

`smg-grand-central` is the standalone Grand Central controller: a program separate from the gateway that decides for several gateways. This page lists how to deploy it, its listeners, flags, calls and admin endpoints, and what changes on a gateway under it. For what the controller does, read [Run Modes](../concepts/grand-central/run-modes.md#remote-mode) first.

Remote mode, where gateways ask a controller, is a preview in this release. It works as these pages say, within the limits they list, and its behaviour and its wire may still change in a later release.

The controller keeps the worker list, monitors the workers' load, runs a policy spec, and answers the gateways' requests for workers over gRPC. A **policy spec** is the YAML or JSON file of Grand Central's rules. Older pages of this site call it the policy document.

The controller serves two kinds of gateway:

- **The SMG gateway.** Start it with `--grand-central on --grand-central-address HOST:PORT`. It follows the controller's worker list and runs the spec that the controller sends. See [A gateway under the controller](#a-gateway-under-the-controller).
- **A gateway that you build.** It registers workers with `RegisterWorker` on the control listener. It asks for workers with `Session` and `Decide` on the gateway listener.

Without `--grand-central-address`, `--grand-central on` runs the same engine inside the gateway's own process. See [Grand Central Overview](../concepts/grand-central/overview.md).

---

## Deploying the Controller

**With the Helm chart.** `grandCentral.enabled` deploys the controller beside the router, as a Deployment and a Service of its own. The chart scrapes the controller's admin listener. The spec comes from one of two places:

- `grandCentral.spec`: the spec as a map, rendered as a ConfigMap and read with `--spec-file`.
- `grandCentral.specStoreClaim`: a spec store on a volume claim, read with `--spec-store`.

`grandCentral.election.enabled` adds leader election among the replicas, over a Kubernetes `Lease`. [Deploy to Kubernetes](../getting-started/index.md#helm) lists the chart's resources and its `grandCentral.*` values. The controller's image is published under the gateway's tag with `-grand-central` appended.

**From a checkout.** The program builds under the `controller` cargo feature, and the build needs `protoc`. Save a policy spec as `policy.yaml`, then run from the checkout root:

```sh
cargo build --release --locked -p smg-grand-central --features controller
target/release/smg-grand-central --controller-id controller-0 --spec-file policy.yaml \
  --gateway-listen 127.0.0.1:30100 --control-listen 127.0.0.1:30101 \
  --replication-listen 127.0.0.1:30102 --admin-listen 127.0.0.1:30103 \
  --identity-as-told gateway,control
```

The published image also builds two more features:

- `kubernetes` adds leader election over a Kubernetes `Lease` (`--lease-name`).
- `discovery` lets the controller find its workers itself. See [Worker Discovery](#worker-discovery).

---

## Listeners

The controller serves four listeners, each bound on all addresses by default. Their ports are clear of the gateway's data port, 30000, and its metrics port, 29000.

| Listener | Default address | Protocol | What it serves |
|----------|-----------------|----------|----------------|
| Gateway | `0.0.0.0:30100` | gRPC | The gateways' calls: `Session`, `Decide` and `WatchWorkers`. |
| Control | `0.0.0.0:30101` | gRPC | The operators' calls: worker registration and the spec calls. |
| Replication | `0.0.0.0:30102` | gRPC | `Replicate`: a standby's copy of the leader's state. |
| Admin | `0.0.0.0:30103` | HTTP | The probes, `/version` and `/metrics`. See [Admin Endpoints](#admin-endpoints). |

Every gRPC listener also serves the standard gRPC health service and the `Leader` call. `Leader` reports the known leader, its address and its term, and needs no identity.

---

## Command-Line Flags

| Flags | Default | What they do |
|-------|---------|--------------|
| `--help`, `--version` | | Print the help or the version, and exit. |
| `--controller-id` | The value of `HOSTNAME` | The controller's name. It holds the leases that the controller takes, and appears on its log lines. Under Kubernetes it is the pod name. Letters, digits, `.`, `_` and `-` only. With neither the flag nor `HOSTNAME`, the start is refused. |
| `--spec-file` | Unset | The spec, as a watched YAML file, or JSON under a `.json` name. At most 128 KiB. Give exactly one of `--spec-file` and `--spec-store`. |
| `--spec-store` | Unset | The spec, as an existing directory that the controller manages through `ApplyPolicySpec`. It keeps the last 8 specs for `RollbackPolicySpec`. It runs under a process-local lease only: it is refused beside `--lease-file` or `--lease-name`. |
| `--gateway-listen`, `--control-listen`, `--replication-listen`, `--admin-listen` | `0.0.0.0:30100` to `0.0.0.0:30103` | Where the four listeners bind. |
| `--identity-as-told` | Empty | The listeners, by name (`gateway`, `control`, `replication`, comma-separated), that accept a caller's stated identity without a check. See [Identity and TLS](#identity-and-tls). |
| `--tls-cert`, `--tls-key` | Unset | The PEM server certificate chain and private key of every gRPC listener. Give both or neither. The admin listener stays plain HTTP. |
| `--gateway-client-ca`, `--control-client-ca`, `--replication-client-ca` | Unset | A PEM client CA for one listener, which then requires mutual TLS. Each needs server TLS, and conflicts with `--identity-as-told` on the same listener. |
| `--lease-file` | Unset | Leader election over a lease file, for replicas on one host. The file's directory must exist. With no lease flag, the controller runs alone and leads itself. |
| `--lease-name`, `--lease-namespace` | Unset. The namespace defaults to the pod's own. | Leader election over a Kubernetes `Lease` of this name. It needs the `kubernetes` feature. It conflicts with `--lease-file`, and the lease duration must be whole seconds. |
| `--advertise-address` | Unset | This replica's address as others dial it: a host, which takes the gateway listener's port, or `host:port`. A shared lease needs it when the gateway listener binds a wildcard address. |
| `--lease-duration-ms`, `--lease-renew-deadline-ms`, `--lease-renew-period-ms` | `3000`, `2000`, `1000` | How long a lease stays unrenewed before a standby takes it. How long a leader keeps leading after its last renewal. How often it renews. The duration must exceed the deadline, which must exceed the period. |
| `--load-monitor-interval` | `10` | Seconds between two load polls of a worker whose stream sends no load records, 1 at the least. Also the freshness bound that a pushed record must meet to stand in for a poll. The gateway's flag of the same name. |
| `--worker-overload-waiting-requests`, `--worker-overload-token-usage` | `8` and `0.8` | The overload thresholds of a worker whose registration states none. Start every replica with the same values. |
| `--shutdown-settle-secs`, `--shutdown-grace-period-secs` | `5` and `30` | The settle window keeps the listeners open after readiness fails, so probes see the change first. The grace period bounds the whole shutdown. Settle is at most half of the grace period. |
| `--decide-shards` | One per available CPU, 8 at most | Deciding threads, from 1 to 256. One model's decisions all run on one thread. |
| `--runtime-worker-threads` | The async runtime's default | From 1 to 4096. More than four per available CPU starts with a warning. |
| `--log-level`, `--log-json` | `info`, and text output | The level is `debug`, `info`, `warn` or `error`. `RUST_LOG`, when set, replaces the filter. |

**An empty spec store.** A controller whose spec store holds no spec starts and reports ready. Until the first `ApplyPolicySpec`, it answers every request `Busy` with no reason, and refuses none. Each gateway then decides the request itself, or holds it and asks again.

`smg_grand_central_decide_no_decision_total{cause="document_awaited"}` counts those answers.

**A changed spec file.** While the replica leads, a changed file applies as the next generation, or under the number that its `generation` line writes. A refused file leaves the running spec in place. A standby runs the leader's spec, and applies its own file only once it leads.

### What Startup Refuses

The start checks the whole configuration, and refuses with the first fault it finds:

- A missing or empty `--controller-id`, or one with characters other than letters, digits, `.`, `_` and `-`.
- Neither or both of `--spec-file` and `--spec-store`. A spec file that cannot be read. A spec that does not pass the check.
- Two listeners on one address, the admin listener included. A wildcard listener shares its port with every listener it covers.
- `--tls-cert` without `--tls-key`, or the reverse. A client CA without server TLS. `--identity-as-told` naming an unknown listener, or one with a client CA.
- Lease timings out of order. A shared lease behind a wildcard gateway listener without `--advertise-address`. A malformed or wildcard advertise address. A Kubernetes lease duration that is not whole seconds. `--spec-store` beside a shared lease.
- A zero `--shutdown-grace-period-secs`. A settle window over half the grace period. A zero `--load-monitor-interval`. An overload threshold out of its bounds.
- A discovery flag without a provider. See [Worker Discovery](#worker-discovery).

---

## Identity and TLS

Every call except `Leader` names its caller. The controller maps no certificate to an identity. A client CA checks the caller's certificate, and grants no identity. So the calls that need an identity are served only on a listener named in `--identity-as-told`.

Such a listener takes the caller's `x-smg-principal` metadata value as its identity, with no check. Anyone who reaches it acts as any identity. So name a listener there only on a loopback address, or behind a service mesh or a network policy that admits its callers alone. A stated identity is a visible ASCII token of at most 253 bytes, with no comma.

A call outside the listener's scope is refused `PERMISSION_DENIED`. A call that needs an identity and has none is refused `UNAUTHENTICATED`.

---

## gRPC Calls by Scope

| Scope | Call | What it does |
|-------|------|--------------|
| Any gRPC listener | `Leader` | Reports the known leader, its address and its term. One lease covers all models. Needs no identity. |
| Gateway | `Session` | One session per gateway. `Hello` names the caller and a protocol range that contains 2 or 3. `Welcome` answers with the identity, the limits and the spec generation in force. The stream then carries dispatch, completion, release and veto reports. A new session replaces the gateway's earlier one. |
| Gateway | `Decide` | The decision stream: single requests, a pair at its prefill, a decode call that names the pair's lease, and encode requests with their items. An answer names up to four workers in order and a lease. A decision that finds no worker is refused, with its reason and the stage that stopped it. |
| Gateway | `WatchWorkers` | A snapshot of worker membership and status, then the changes, for all models or a named set. It resumes from a term and a sequence number. The leader serves it, and so does a synced standby. |
| Control | `RegisterWorker`, `PatchWorker`, `DeregisterWorker` | Add, replace or upsert a worker by URL. Patch its labels and overload thresholds. Mark it draining, or remove it. Guarded by worker ID and revision. |
| Control | `GetSnapshot` | The leader answers nine slices, each redacted: workers, health, loads, sessions, leases, spec, plugins, KV index and gateways. A synced standby answers four: workers, spec, plugins and KV index. |
| Control | `Explain` | A sampled decision, by gateway name and request ID, on the leader. The spec's `explain: { sample: N }` turns sampling on. |
| Control | `ApplyPolicySpec`, `GetPolicySpec`, `RollbackPolicySpec` | Dry-run, read, apply and roll back specs. Applies and rollbacks write only under a spec store. Under a spec file they answer `read_only`. |
| Control | `StepDown` | The leader hands its lease over, after a bounded wait for a synced standby, or for the standby that the caller names. |
| Control | `WatchRegime` | Streams the leader's overload word and counts for each model and zone, at an interval. |
| Replication | `Replicate` | A standby follows the leader's term, replays retained events or restores a snapshot. A standby dials the leader's advertised host at the replication port, in cleartext, and only when `--identity-as-told` names `replication`. |

**When the controller answers `Busy`.** `Busy` means that the controller decided nothing. Some `Busy` answers carry a reason, and some carry none. A controller with no spec answers `Busy` with no reason, and so does a leader whose worker list is not yet proven.

`smg_grand_central_decide_no_decision_total` counts the answers with no reason, by seven causes. The gateway then decides the request itself, or holds it and asks again.

**When a gateway reconnects.** A `Hello` on protocol 3 that counts leases or pins is followed by `HelloPage` frames. They list the gateway's leases and its session pins, and a new leader restores them.

**A held request.** When the spec holds a request in a queue, the controller answers with a ticket: the request's place in the queue. The request waits at its gateway. At the ticket's turn, the gateway asks again with the ticket.

The specs that the controller runs are the same specs that the gateway's own engine takes, with a few exceptions. A spec that states a field the controller does not take is refused, by that field's path. `match.uncached_tokens` is one exception: the controller takes it on a `single` binding alone, and refuses `override: allowed` beside it. The controller estimates the uncached tokens itself, from its own index of cache events.

The controller reports each lease's issue, dispatch, completion and release to the spec's stages. So a spec can name stages that need those reports, such as the `bucket` scorer.

---

## A Gateway Under the Controller

`--grand-central-address HOST:PORT` puts the SMG gateway under the controller whose gateway listener it names. The flag needs `--grand-central on`, and runs on Linux and macOS alone. In the Helm chart, `router.grandCentralAddress` sets both flags. The release's own controller is at `<fullname>-grand-central:<grandCentral.ports.gateway>`.

**The controller supplies the workers.** The gateway follows the controller's worker list. It registers, discovers and health-checks no worker of its own, and polls no load. Add, change and remove workers at the controller.

- A write on the gateway's worker routes gets `409` with the code `WORKER_CONTROLLER_OWNED`.
- `GET /loads` and `GET /get_loads` get `409` with the code `LOADS_CONTROLLER_OWNED`.
- `/readiness` answers `503` until the controller's first worker list has arrived.
- While the controller is away, the gateway keeps the list that it last followed.

**Client settings to a followed worker.** The gateway dials a followed HTTP worker with its `--request-timeout-secs`, `--upstream-pool-idle-timeout-secs` and `--ca-cert-paths`. A request that the worker does not answer within the timeout ends in `504`.

The gateway presents no client certificate to a followed worker and sends it no key. `--api-key` still guards the gateway's own routes.

**HTTP/2.** Under `--upstream-http2`, a followed worker on a clear-text URL is dialed over HTTP/2 only where the controller's list says that the worker answered HTTP/2. The controller's own discovery probes a worker found at an `http://` address and records what answered.

A worker registered through a control call is dialed over HTTP/1.1. Under `https://`, the TLS handshake picks the version.

**Circuit breakers.** A followed worker's circuit breaker uses the gateway's `--cb-*` flags and `--disable-circuit-breaker`. With none set, 10 failed requests in a row open it for 60 seconds. The controller keeps its own breaker for each worker, with fixed settings: 5 failures in a row open it for 30 seconds.

**Settings that reach no followed worker.** The controller probes and polls the workers. So the gateway's health-check, load-monitoring and overload settings act on none of them. Neither do `--worker-stall-secs` and `--worker-stale-secs`.

The gateway names each such setting that it was given in one start-up warning.

**The spec.** Until the controller's first push, the gateway runs its own spec: the file of `--policy-spec`, or the spec that matches its routing flags. It then puts in force each spec that the controller pushes. A push that it refuses is answered with the reason, and the spec in force stays.

From the first push, the pushed spec's `plans.pd-pair.pairing` and its bindings' `shed_when_all_vetoed` replace `--pd-pairing-mode` and `--worker-overload-shed`.

**Who decides.** The controller decides a request's worker on the routes that ask it. The gateway's own engine decides every other request over the followed list. On the routes that ask, the gateway also decides a request itself in three cases:

- It has no session with the controller.
- No answer comes within 5 ms.
- The answer names no worker that it can send to.

A request that the spec holds in a queue is the exception. The gateway holds it and asks the controller again.

**What the gateway's start refuses.** Beside `--grand-central-address`, the gateway refuses to start on these:

- `--grand-central off`, and a gateway that places by no routing policy, such as an [external provider](../getting-started/external-providers.md) outside IGW mode.
- Worker URLs: `--worker-urls`, `--encode`, `--prefill` and `--decode`.
- A discovery provider: `--service-discovery` and `--discovery-provider`.
- `--enable-mesh`.
- A malformed address. The address is `host:port`, with a port from 1 to 65535, and brackets around an IPv6 address.
- A system other than Linux or macOS.

The gateway also refuses `--grand-central-ca-cert-path` without `--grand-central-address`. It refuses a root file that cannot be read, that holds a block that does not decode, or that holds no certificate.

**The connection.** By default, the gateway dials the controller's gateway listener in cleartext. With `--grand-central-ca-cert-path PATH`, it dials over TLS, trusts that root alone, and checks the certificate against the address's host.

In both cases it presents no certificate of its own, and states its name as its identity. So the controller accepts the session only where `--identity-as-told` names `gateway`.

The name is the host's name and the gateway's listen port, such as `smg-router-0-30000`. With no `HOSTNAME`, or under port 0, the name is random.

The controller keeps one session per name. Two gateways that state one name end each other's session in turn, with `ABORTED`. So give two gateways on one host two ports.

---

## Worker Discovery

A controller built with the `discovery` cargo feature finds its workers itself. The replica that leads runs the provider. It registers each worker that a pass finds, and removes each one that its source no longer lists.

The published image builds the feature. A build from a checkout leaves it off: add `discovery` beside `controller` in the [build command](#deploying-the-controller).

The controller takes the gateway's discovery flags under the same names and defaults. `--discovery-provider` selects `kubernetes`, `file`, `slurm` or `consul`. `--service-discovery` is the Kubernetes shorthand: give one of the two, not both. Unset, the controller runs no provider.

See [Service Discovery](configuration.md#service-discovery-kubernetes) for the shared flags. Two flags stay with the gateway: `--router-selector` and `--model-alias`.

A found worker that is still starting is waited for under `--worker-startup-timeout-secs`, `--worker-startup-delay` and `--worker-startup-check-interval`. See [Worker Startup Configuration](configuration.md#worker-startup-configuration). The controller refuses a startup delay or a check interval over 31536000 seconds, one year.

**The Slurm provider does not start on the published image.** It runs the `squeue` and `scontrol` commands, and the image has neither. Run `--discovery-provider slurm` from an image that adds the Slurm client commands. A provider that does not start is logged as an error, and tried again after the check interval.

**A key for found workers.** `--api-key` (or `SMG_API_KEY`) gives the key that the controller sends to the workers that discovery finds. `--api-key-file` (or `SMG_API_KEY_FILE`) reads it from a file that holds the key alone. A key together with a key file is refused at start-up.

The key goes with a found HTTP worker's registration reads, health probes and load polls. A gRPC call carries no key, and a worker registered through `RegisterWorker` is called with none. No worker row, log line, snapshot or replication frame carries the key. Start every replica with the same key.

**Client certificates and CAs for found workers.** `--client-cert-path` and `--client-key-path` name the PEM client certificate and key that the controller presents to found workers. Give both or neither. `--ca-cert-paths` names PEM CA certificates to check their TLS certificates against, beside the host's trust store.

The files are read once, at start-up. A file that cannot be read is refused, under the flag that names it. The files act on a found HTTP worker's dials. A found gRPC worker's channel is cleartext.

Start every replica with the same files.

The key, the client certificate and CAs, the check interval and the three startup-timing flags are for found workers alone. Each needs a discovery provider, and is refused at start-up without one.

---

## Admin Endpoints

The admin listener speaks plain HTTP. The probes keep the gateway's paths and bodies, so one probe set and one scrape configuration serve both programs.

| Path | Answer |
|------|--------|
| `/liveness`, `/health` | `200 OK`, also while draining. |
| `/readiness` | `200` with `{"status": "ready", "role": ...}` for the leader and for a ready standby. The role is `leader` or `follower`. Otherwise `503` with `{"status": "not ready", "reason": ...}`. Readiness drops at the start of a shutdown, before the listeners close. |
| `/version` | JSON naming the program, its version, and the protobuf package that its listeners speak, `smg.policy.v1`. |
| `/metrics` | The controller's Prometheus families. |

### Metrics

`/metrics` serves these families:

- The `smg_grand_central_*` families: the controller's state and start time, replication, load polling, the decision stream's counters, membership, overload changes and caught panics. No gateway publishes them.
- `smg_policy_spec_generation` and `smg_policy_spec_apply_total{result}`, for the spec that the controller's source keeps.
- `smg_policy_faults_total`, `smg_policy_shadow_decisions_total` and `smg_worker_health_checks_total`, for the controller's own engine and probes.
- The admission families, `smg_policy_admission_*`, for the rate limits and queues that the controller keeps for all its gateways.

A gateway that runs Grand Central publishes `smg_policy_spec_generation` and `smg_policy_spec_apply_total` too, for the spec that its own engine runs. The two numbers are not compared: a gateway numbers each pushed spec itself. The gateway's families are in [Grand Central Gateway Reference](grand-central.md#metrics) and the [Metrics Reference](metrics.md).
