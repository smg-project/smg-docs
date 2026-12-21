---
title: Grand Central Controller
---

# Grand Central Controller Reference

`smg-grand-central` is the standalone Grand Central controller: a second deployable binary, separate from the gateway, that runs the [Grand Central policy engine](../concepts/routing/load-balancing.md#grand-central) as a service of its own. It keeps the worker registry, monitors the workers' load, runs a policy document, and serves placement decisions, their leases, and worker membership to gateways over gRPC.

The controller serves two kinds of gateway. A gateway you host registers workers with `RegisterWorker` on the control listener, then asks for placements with `Session` and `Decide` on the gateway listener, through the generated gRPC client or the crate's reference client. The stock SMG gateway goes under a controller with `--grand-central-address`: it follows the controller's worker list, runs the policy documents the controller pushes, and lets the controller decide its requests' workers on the routes that ask it — see [A Gateway Under the Controller](#a-gateway-under-the-controller). Without that flag, `--grand-central on` runs the same engine embedded in the gateway's own process, documented under [Grand Central](../concepts/routing/load-balancing.md#grand-central).

---

## Deploying the Controller

**With the Helm chart.** `grandCentral.enabled` deploys the controller beside the router as a Deployment and Service of its own, with the admin listener as the chart's scrape target. The policy document comes from `grandCentral.spec`, rendered as a ConfigMap and read with `--spec-file`, or from a spec store on a claim named by `grandCentral.specStoreClaim` (`--spec-store`); `grandCentral.election.enabled` adds leader election among the replicas over a Kubernetes `Lease`. [Deploy to Kubernetes](../getting-started/index.md#helm) covers the chart's resources and the `grandCentral.*` values. Each release from 1.16.0 publishes a controller image beside the gateway's, under the gateway's tag with `-grand-central` appended.

**From a checkout.** The binary builds under the `controller` cargo feature, with `protoc` installed. Save a policy document as `policy.yaml`, then run from the checkout root:

```sh
cargo build --release --locked -p smg-grand-central --features controller
target/release/smg-grand-central --controller-id controller-0 --spec-file policy.yaml \
  --gateway-listen 127.0.0.1:30100 --control-listen 127.0.0.1:30101 \
  --replication-listen 127.0.0.1:30102 --admin-listen 127.0.0.1:30103 \
  --identity-as-told gateway,control
```

The published image also builds the `kubernetes` feature, which adds the Kubernetes `Lease` election backend (`--lease-name`), and the `discovery` feature, under which the controller can find its workers itself ([Worker Discovery](#worker-discovery)).

---

## Listeners

The controller serves four listeners, each bound on all addresses by default. Their ports sit in one block, clear of the gateway's data port (30000) and metrics port (29000).

| Listener | Default address | Protocol | Serves |
|----------|-----------------|----------|--------|
| Gateway | `0.0.0.0:30100` | gRPC | The gateways' calls: `Session`, `Decide`, `WatchWorkers` |
| Control | `0.0.0.0:30101` | gRPC | The operators' calls: worker registration, snapshots, `Explain`, the policy spec calls, `StepDown` and `WatchRegime` |
| Replication | `0.0.0.0:30102` | gRPC | `Replicate`: a standby's follow and restore |
| Admin | `0.0.0.0:30103` | HTTP | The probes, `/version` and `/metrics` ([below](#admin-endpoints)) |

Every gRPC listener also serves the standard gRPC health service and the `Leader` call, which reports the known leader, its address and its term, and takes no identity.

---

## Command-Line Flags

| Flags | Default and effect |
|-------|--------------------|
| `--help`, `--version` | Print help or the version and exit. |
| `--controller-id` | Omitted, it reads `HOSTNAME`; with neither, startup is refused. This controller's identity: the holder of the leases it takes and the name on its log lines; under Kubernetes, the pod name. Letters, digits, `.`, `_` and `-`. |
| `--spec-file` | The policy document as a watched YAML file (JSON under a `.json` name), at most 128 KiB. It is read and checked at startup: a file that cannot be read, or a document that does not run, refuses the start. While the replica leads, a changed file applies as the next generation — or under the number its `generation` line writes — and a rejected document leaves the running generation in place. A following replica runs the leader's document instead and applies its own file's document only once it leads, unless that document already ran on it since the file last changed. Give exactly one of `--spec-file` and `--spec-store`. |
| `--spec-store` | The policy document as an existing directory the controller manages through `ApplyPolicySpec`: the newest generation on file that runs applies at startup — where none runs, the start is refused — the last eight stay on file for `RollbackPolicySpec`, and a store with nothing on file starts, reports ready and declines every decision until the first apply: each request is answered `Busy`, and its gateway decides it. One process holds the directory under a lock; a start that finds the lock held waits up to the grace period for its holder to stop. A store runs under a process-local lease only: it is refused beside `--lease-file` or `--lease-name`. |
| `--gateway-listen`, `--control-listen`, `--replication-listen`, `--admin-listen` | `0.0.0.0:30100` through `0.0.0.0:30103`. Where the four listeners bind. |
| `--identity-as-told` | Empty. The listeners, by name (`gateway`, `control`, `replication`, comma-separated), that take a caller's stated `x-smg-principal` metadata value as its identity, unverified. See [Identity and TLS](#identity-and-tls). |
| `--tls-cert`, `--tls-key` | Unset. The PEM server certificate chain and private key of every gRPC listener, given together. The admin listener stays plain HTTP. |
| `--gateway-client-ca`, `--control-client-ca`, `--replication-client-ca` | Unset. A PEM client CA per scope: mutual TLS on that scope's listener. Each requires server TLS and conflicts with `--identity-as-told` on the same listener. |
| `--lease-file` | Unset. Leader election over a lease file, for replicas on one host; the file's directory must exist. Each renewal is a durable write: on storage whose sync is slow, run slower timings (for example `--lease-duration-ms 15000 --lease-renew-deadline-ms 10000 --lease-renew-period-ms 2000`). With no lease flag the controller runs alone and leads itself. |
| `--lease-name`, `--lease-namespace` | Unset. Leader election over a Kubernetes `Lease` of this name (needs the `kubernetes` feature, which the published image builds). The namespace defaults to the pod's own. Conflicts with `--lease-file`; the lease duration must be whole seconds. |
| `--advertise-address` | Unset. This replica's dialable address — a host, which takes the gateway listener's port, or `host:port` — written into the lease and answered by `Leader`. Required for a shared lease when the gateway listener binds a wildcard address. |
| `--lease-duration-ms`, `--lease-renew-deadline-ms`, `--lease-renew-period-ms` | `3000`, `2000`, `1000`. How long a lease stands unrenewed before a follower takes it; how long a leader serves on after its last renewal before it fences itself; how often it renews. The duration must exceed the deadline, which must exceed the positive period. |
| `--load-monitor-interval`, `--load-monitor-interval-ms` | `10` seconds; the milliseconds flag is unset. Seconds between two load polls of an engine whose stream is not serving load records, and the freshness bound a pushed record must meet to stand in for the poll. The milliseconds flag, when set, is the interval — 100 ms at the least — and the seconds flag is not read for it. The gateway's flags of the same names. |
| `--worker-overload-waiting-requests`, `--worker-overload-token-usage` | `8` and `0.8`, the gateway's flags of the same names. The overload thresholds of an engine's worker whose registration states none: queued requests (from 1 to 2^63 - 1) and KV usage (above 0, at most 1). A registration's own threshold stands over each, and a worker of the `external` runtime takes no default. Start every replica with the same two values: each judges by its own while it leads. |
| `--shutdown-settle-secs`, `--shutdown-grace-period-secs` | `5` and `30` seconds. The settle window keeps the listeners accepting after readiness fails, so probes see the change first; the grace period bounds the whole shutdown, settle included, and the listeners close with their streams when it runs out. Grace is positive, and settle is at most half of it. |
| `--decide-shards` | One per CPU available to the process, eight at most. Deciding threads, 1 to 256, each behind a queue of 128 requests. A model's decisions all run on one shard. |
| `--runtime-worker-threads` | Unset: the async runtime's default (`available_parallelism()`, which honors the cgroup CPU quota). 1 to 4096 when set; a count above four per available CPU starts with a warning. |
| `--log-level`, `--log-json` | `info` and text output. The level (`debug`, `info`, `warn` or `error`) applies to the controller's own crates; `RUST_LOG`, when set, replaces the filter whole. Text logs color on a terminal: `NO_COLOR` turns color off, and `FORCE_COLOR` or `CLICOLOR_FORCE` forces it on. |

One environment variable rides the election. Before turning the election off or replacing its lease records, stop every replica and save the highest term, then start each replacement with `SMG_GRAND_CENTRAL_LAST_SHARED_TERM` set to that decimal term; a lone controller's clock must pass it before it leads. A value that leaves no 31-bit successor is refused at startup.

### What Startup Refuses

Startup checks the whole configuration and refuses to start, naming the first fault it finds:

- A missing or empty `--controller-id` (nothing in `HOSTNAME` to read), or one with characters outside letters, digits, `.`, `_` and `-`.
- Neither or both of `--spec-file` and `--spec-store`; a spec file that cannot be read; a document that does not run.
- Two listeners on one address, the admin listener counted — a wildcard listener shares its port with every listener it covers.
- `--tls-cert` without `--tls-key` or the reverse; a client CA without server TLS; `--identity-as-told` naming an unknown listener, or one whose scope has a client CA.
- Lease timings out of order; a shared lease behind a wildcard gateway listener without `--advertise-address`; a malformed or wildcard advertise address; a Kubernetes lease duration that is not whole seconds; `--spec-store` beside a shared lease; a replication listener on port 0 on a replica that would follow a leader.
- A zero `--shutdown-grace-period-secs`; a settle window over half the grace; a zero `--load-monitor-interval`, or a `--load-monitor-interval-ms` under 100; an overload threshold out of its bounds.
- A flag for discovered workers — the worker key, the client identity and CAs, the check interval or the startup timing — without a provider ([worker discovery](#worker-discovery)); a worker key beside a key file; a client certificate without its key or the reverse; a credential file that cannot be read; a check interval or a startup timing out of its bounds.

---

## Identity and TLS

Every call except `Leader` names its caller. One call takes a verified certificate as its caller's identity: `Replicate`, under mutual TLS on the replication listener ([below](#grpc-calls-by-scope)). Every other client CA verifies the caller's certificate at the transport and grants no identity, so every other call that needs a principal is served only on a listener named in `--identity-as-told`. Such a listener takes the caller's `x-smg-principal` metadata value as its identity with nothing verified — whoever reaches it acts as any principal of its scopes — so name a listener only on a loopback or behind a mesh or network policy that admits its callers alone. A stated principal is a visible ASCII token of at most 253 bytes, without commas.

A call off the listener's scope is refused `PERMISSION_DENIED`, and the scope is checked before the identity: a call that needs a principal and has none is refused `UNAUTHENTICATED`.

---

## gRPC Calls by Scope

| Scope | Call | In brief |
|-------|------|----------|
| Any gRPC listener | `Leader` | The known leader, its address and term. One lease covers all models. Takes no identity. |
| Gateway | `Session` | One session per gateway: `Hello` names the caller and a protocol range containing 2 or 3, `Welcome` answers identity and limits, and the stream carries dispatch, completion, release and veto reports. On protocol 3 a hello's pages list the leases and pins the gateway holds, which a new leader restores. A new session replaces the gateway's earlier one. |
| Gateway | `Decide` | The decision stream: single requests, a pair decided at its prefill, a decode call that names the pair's lease, and encode requests that carry their items. Answers carry up to four ordered targets and a lease for the caller to dispatch and report; a decision that finds no worker is a shed, answered with its reason and the stage that stopped it, and a call the controller cannot serve answers `Busy` with a reason. |
| Gateway | `WatchWorkers` | A snapshot of worker membership and status followed by the changes, for all models or a named set, resumable from a term and sequence. A position outside the retained history can require a new snapshot. The leader serves it, and so does a synced standby. |
| Control | `RegisterWorker`, `PatchWorker`, `DeregisterWorker` | Add, replace or upsert a worker by URL; patch labels and overload thresholds; mark draining or remove, guarded by worker ID and revision. |
| Control | `GetSnapshot` | Redacted slices of the workers, their health and loads, the sessions' pins, the leases, the spec's status, the plugins, the cache index and the gateways: the slices the request names, or all nine with none named. A synced standby answers four — the workers, the spec's status, the plugins and the cache index — and refuses the others, naming the leader. |
| Control | `Explain` | A sampled decision, looked up by gateway and request ID on the leader. The document's `explain: { sample: N }` turns sampling on. |
| Control | `ApplyPolicySpec`, `GetPolicySpec`, `RollbackPolicySpec` | Dry-run, read, apply and roll back policy documents, through a generated client or the `smg spec` command ([below](#changing-the-spec-with-smg-spec)). Applies and rollbacks write only under a spec store; under a spec file they answer `read_only`. |
| Control | `StepDown` | The leader's planned hand-over of its lease: it waits `wait_ms` (at most 30,000) for a synced standby — for the named `successor` alone where one is given, refusing with `FAILED_PRECONDITION` where that wait ends unmet — then releases the lease and answers once it leads no more. |
| Control | `WatchRegime` | The leader's overload word for each model and zone, streamed at an interval for an autoscaler: `NONE`, `PARTIAL` or `SATURATED` over the usable workers, with queue and headroom counts. A standby does not serve it. |
| Replication | `Replicate` | A standby follows the leader's term, replays retained events or restores a snapshot. A replica that does not lead dials the leader's advertised host at the same replication port every replica listens on, under one of the two replication credentials below. |

The replication scope takes one of two credentials. In cleartext, `--identity-as-told` names `replication` and a standby states its controller id. Under `--replication-client-ca`, set with `--tls-cert` and `--tls-key` on every replica, the two ends verify each other against that CA: the standby holds the leader's certificate to its advertised host, and the leader reads the standby's identity from its certificate, whose subject alternative names must list its controller id exactly — a replica whose certificate lacks its own id accepts standbys but follows none. A replica under a shared lease with neither credential warns, reports `smg_grand_central_replication_off` as 1, and takes over without the old leader's workers or document generations.

The policy documents the controller runs are the same documents the embedded engine takes, a few fields aside; a document that states a field the controller does not take is refused by that field's path. [Grand Central](../concepts/routing/load-balancing.md#grand-central) covers the document itself.

One difference is `match.uncached_tokens`: the embedded engine takes it on a binding of any plan, while the controller takes it on a `single` binding alone and refuses `override: allowed` both on the binding that states the field and on a later binding that can take the same request. No `Decide` request states the estimate the field matches by: the controller takes the estimate itself, by its own index of cache events, only where it decides a `single` request.

The controller reports each lease's issue, dispatch, completion and release to the document's stages, so a document may name stages that need those reports — the [`bucket`](../concepts/routing/load-balancing.md#bucket) scorer among them.

### Changing the Spec with `smg spec`

The Rust gateway binary carries the operator client of the three policy-spec calls: `smg spec`, with `spec` before every option. The Python package's `smg` command does not carry it. `--controller` names the control listener as an `http://` or `https://` origin, without credentials, path, query or fragment. `--principal` states the caller's name, sent as `x-smg-principal`; the client presents no certificate of its own, so the calls are served only where `--identity-as-told` names `control`. Under an `https://` URL, `--ca-cert` is required — and refused under `http://` — naming the PEM file, at most 1 MiB with at least one usable root certificate, that proves the controller's certificate.

| Operation | Effect |
|-----------|--------|
| `get` | Writes the running document to stdout and its metadata to stderr: generation, digest, format, mode and apply time, then one line per present gateway's last answer to a pushed document. |
| `apply FILE` | Validates and applies the file: at most 128 KiB of YAML, or JSON under a `.json` name. `--dry-run` validates without changing the running spec. A write states `--expected-digest`, matched against the digest `get` reports, or `--unguarded` to skip the check — the first apply to an empty store needs it. A refused document prints each issue on stderr, one per line, and leaves the running generation in place; an accepted write answers the new generation and digest. |
| `rollback N` | Restores a retained generation, named from 1 up: its document is revalidated and applied again as the next generation, with no digest check. A generation not on file is refused. |

Applies and rollbacks against a controller on `--spec-file` fail, saying the controller is read-only; a dry run is served under either source. Each request waits 30 seconds — after a timeout, read the current spec before retrying. The command exits 0 on success, 1 on a refusal or a transport failure, and 2 on a usage error.

---

## A Gateway Under the Controller

`--grand-central-address HOST:PORT[,...]` on the stock SMG gateway lists one controller's gateway listener — or several replicas', in the order to try them — and puts the gateway under that controller. The flag requires `--grand-central on` and runs on Linux and macOS alone. A gateway under a controller runs in remote mode, a preview in this release: it works as this page says, and its behavior and wire can change in a later release. In the Helm chart, `router.grandCentralAddress` renders both flags and points the router at a controller; the release's own controller is reached at `<fullname>-grand-central:<grandCentral.ports.gateway>` ([Deploy to Kubernetes](../getting-started/index.md#helm)).

**The controller supplies the workers.** The gateway follows the controller's worker list into its own registry — each worker's membership and status are the controller's word. It registers, discovers, and health-checks no worker of its own, and polls no load. Add, change, and remove workers at the controller, through the [control calls](#grpc-calls-by-scope) or the controller's own [worker discovery](#worker-discovery): a gateway under a controller refuses a write on its own worker routes with `409`, and its `/loads` and `/get_loads` answer `409` too: it polls no worker's load. The gateway's `/readiness` answers `503` until the controller's first worker list has arrived, and while a pushed document's `share: auto` awaits the controller's count of gateways; while the controller is away, the gateway keeps the list it last followed.

**A followed worker is dialed with the gateway's client settings.** A followed worker that speaks HTTP is dialed with the gateway's `--request-timeout-secs`, `--upstream-pool-idle-timeout-secs`, and `--ca-cert-paths`, as a worker the gateway registers is. A request such a worker does not answer inside the request timeout ends in `504`. The gateway presents no client certificate to a followed worker and sends it no key: `--client-cert-path` and `--client-key-path` reach no followed worker, and `--api-key` is no followed worker's key, though it still guards the gateway's own routes.

**The worker's row states the HTTP version.** Under `--upstream-http2`, a followed worker on a clear-text URL is dialed over HTTP/2 by prior knowledge where its row states that the worker answered HTTP/2; the gateway probes no version itself, and without the flag every clear-text dial is HTTP/1.1. The row's word is the controller's: its own [worker discovery](#worker-discovery) probes a worker it registers at an `http://` address and writes what answered, while a worker registered through a control call, or one found at an address with no scheme, states no HTTP/2 and is dialed over HTTP/1.1. Under `https://` the handshake picks the version, whatever the row states.

**A followed worker's circuit breaker takes the gateway's settings.** It runs on `--cb-failure-threshold`, `--cb-success-threshold`, `--cb-timeout-duration-secs`, `--cb-window-duration-secs`, and `--disable-circuit-breaker`, as a registered worker's breaker does ([Circuit Breaker Configuration](configuration.md#circuit-breaker-configuration)). With none stated, ten failed requests in a row open a followed worker's breaker for 60 seconds. The controller also keeps a breaker of its own for each worker, on built-in settings no gateway option reaches — five failures in a row open it for 30 seconds — so two breakers judge one worker, each by its own numbers.

**One warning names the settings that reach no followed worker.** The controller probes and polls the workers it supplies, so the gateway's health-check, load-monitoring, and overload settings act on no followed worker, nor do its `--worker-stall-secs` and `--worker-stale-secs` bounds. Stated beside `--grand-central-address`, each is named in one startup warning, by its name in the configuration: the [health-check flags](configuration.md#health-check-configuration), `--load-monitor-interval` and `--load-monitor-interval-ms`, `--disable-load-monitoring`, `--engine-metrics`, the stall and stale bounds, `--disable-worker-overload-protection` and the `--worker-overload-*` flags, and the client certificate. The warning says the settings reach no followed worker, never that they do nothing — `--worker-overload-shed`, for one, is still read until the first pushed document (below). `--api-key` is not listed: it still guards the gateway's own routes.

**The pushed document rules placement.** The gateway puts in force each policy document the controller pushes; until the first push, it runs its startup document — a supplied `--policy-spec`, or the document its routing flags mean. A push the gateway refuses is answered with the refusal's words, and the document in force stays. From the first push, the pushed document's `plans.pd-pair.pairing` sets the [pairing strictness](../concepts/routing/pd-disaggregation.md#prefilldecode-pairing) and its bindings' `shed_when_all_vetoed` sets whether a request every usable worker vetoes is shed or steered ([overload protection](../concepts/reliability/overload-protection.md)): `--pd-pairing-mode` and `--worker-overload-shed` are read only until then. A pushed document whose bindings differ on the shed setting makes the routes steer, with one warning per push. A worker's `policy` label builds no document on a gateway under a controller: the workers and their labels are the controller's.

**Who decides.** The controller decides a request's worker on the routes that ask it; the gateway's own engine places every other request over the followed list. On the routes that ask, the gateway also decides a request itself when it has no session with the controller, no answer in time, or no target it can send to, under the same document in force. Each reply is waited for `--grand-central-answer-wait-ms` (from 1 to 50 milliseconds, 5 by default); a ticket the controller answers can extend the wait, and a request the gateway holds on such a ticket is not decided locally for want of an answer — it keeps the ticket and asks again.

**What the gateway's startup refuses.** Beside `--grand-central-address`, the gateway refuses to start, naming the fault:

- `--grand-central off`, and a mode that places by no routing policy (an [external provider](../getting-started/external-providers.md) outside IGW mode).
- Worker URLs: `--worker-urls`, `--encode`, `--prefill`, and `--decode`. The controller supplies the workers.
- A discovery provider: `--service-discovery` and `--discovery-provider`.
- The mesh: `--enable-mesh`.
- A watch of router pods: `--router-selector`. The controller counts the gateways.
- A malformed address. Each entry of the list is `host:port`, with a port from 1 to 65535 and brackets around an IPv6 address.
- A platform other than Linux or macOS.

**The session.** The gateway dials the controller's gateway listener in cleartext by default — start the controller without `--tls-cert` for that. Under `--grand-central-ca-cert-path` the dial is TLS and never plain: the flag names the PEM file of the root that proves the controller's certificate, the gateway trusts that root alone and holds the certificate to the address's host, and the controller then needs `--tls-cert` and `--tls-key`; in the chart, `router.grandCentralCaCert` mounts the root from a Secret you manage and renders the flag. Either way the gateway presents no certificate of its own and states its name as its identity, so the controller takes the session only where `--identity-as-told` names `gateway`. The name is the host's name and the gateway's listen port, as `smg-router-0-30000`; with no `HOSTNAME`, or under port 0, a random one. The controller keeps one session per name, so two gateways that state one name end each other's session in turn (`ABORTED`, `a newer session of this gateway took this one's place`): give two gateways on one host two ports.

---

## Worker Discovery

A controller built with the `discovery` cargo feature can find its workers itself instead of waiting for `RegisterWorker` calls: the replica that leads runs the provider and registers each worker a pass finds, and removes each one its source lists no more. The published controller image builds the feature; a build from a checkout leaves it off — add `discovery` beside `controller` in the [build command above](#deploying-the-controller).

The controller takes the gateway's worker-discovery flags under the same names and defaults: `--discovery-provider` selects `kubernetes`, `file`, `slurm` or `consul` (`--service-discovery` is the Kubernetes shorthand; give one of the two, not both), and unset, the controller runs no provider. See [Service Discovery](configuration.md#service-discovery-kubernetes) for the shared flags — `--discovery-check-interval-secs` and each provider's own among them. Two flags stay with the gateway: `--router-selector` and `--model-alias`.

A found worker that is still starting is waited for under the gateway's `--worker-startup-timeout-secs`, `--worker-startup-delay` and `--worker-startup-check-interval` ([Worker Startup Configuration](configuration.md#worker-startup-configuration)). One bound is the controller's own: a startup delay or a startup check interval over 31536000 seconds (one year) is refused at startup — the gateway takes such a value under the same flag.

**The Slurm provider cannot start on the published image.** It runs the `squeue` and `scontrol` commands, and the image carries neither: run `--discovery-provider slurm` from an image that adds the Slurm client commands. A provider that cannot start is logged as an error and tried again after the check interval.

**A worker key for the workers discovery finds.** `--api-key` (env `SMG_API_KEY`) gives the key the controller calls discovered workers with, and `--api-key-file` (env `SMG_API_KEY_FILE`) reads it from a file that holds the key alone, such as a mounted secret. Each flag beats its variable, and a key (from the flag or the variable) together with a key file is refused at startup. The key rides a found HTTP worker's calls — the registration's reads, then the health probes and load polls behind it — and a worker registered through `RegisterWorker` is called with none. A found worker on gRPC is not registered while a key is configured: the gateways that follow the controller hold no copy of the key, so the controller refuses the registration — register such a worker on a standalone gateway. The key stays in the process: no worker row, log line, watch, snapshot or replication frame carries it. Start every replica with the same key: a standby calls each found worker with what its own start gave, and an engine that requires the key refuses the calls of a replica started without it — while such a replica leads, those workers' load polls fail and no new worker that requires the key is registered.

**A client identity and private CAs for a found worker's dial.** `--client-cert-path` and `--client-key-path`, given together or not at all, name the PEM client certificate and key the controller presents to discovered workers, and `--ca-cert-paths` names PEM CA certificates their TLS certificates are verified against beside the host's trust store — several paths per flag, and the flag repeats. So a worker served under a private CA, or one that requires mutual TLS, can be found and registered. The files are read once, at startup; a file that cannot be read or is empty, a CA file that holds no readable certificate, and a certificate and key that make no identity are each refused, under the flag that names them. They act on a found HTTP worker's dials — the registration's, then the health probes and load polls behind it; a found gRPC worker's channel is cleartext and takes neither, and a worker registered through `RegisterWorker` is dialed without them. Start every replica with the same files, as with the key.

The worker key, the client identity and CAs, the check interval and the three startup-timing flags are for discovered workers alone: each needs a discovery provider and is refused at startup without one, and the two key variables are read only when a provider is selected.

---

## Admin Endpoints

The admin listener speaks plain HTTP. The probes keep the gateway's paths and bodies, so one probe set and one scrape configuration serve both processes.

| Path | Answer |
|------|--------|
| `/liveness`, `/health` | `200 OK`, even while draining: the process is healthy, just not taking new work. |
| `/readiness` | `200` with `{"status": "ready", "role": ...}` for the leader and a ready follower, the role `leader` or `follower`; `503` with `{"status": "not ready", "reason": ...}` otherwise. Readiness drops at the start of a shutdown, before the listeners close. |
| `/version` | JSON naming the binary, its version, and the protobuf package its listeners speak (`smg.policy.v1`). |
| `/metrics` | The controller's Prometheus families. |

### Metrics

`/metrics` serves the controller's own series — the `smg_grand_central_*` families: its state and start time, replication, load polling and scraping, the decision stream's counters, membership classification, overload flips and contained lifecycle panics, with two spec gauges its spec source adds — beside the spec families `smg_policy_spec_generation` and `smg_policy_spec_apply_total`, the engine's `smg_policy_faults_total` and `smg_policy_shadow_decisions_total` with the admission, shed and host families of the document in force, the probe counter `smg_worker_health_checks_total`, and the worker gauges `smg_engine_running_requests`, `smg_engine_waiting_requests` and `smg_workers_overloaded`. One page renders at a time and up to 32 scrapes wait their turn; one more is answered `503`.

The `smg_grand_central_*` families come from the controller alone: no gateway publishes them. The rest are shared names: a gateway publishes the probe counter and the worker gauges for the workers it keeps itself, and one running the embedded Grand Central engine publishes the `smg_policy_*` families too, each process counting what it decides and probes, so a fleet's count is the sum over the pages. The gateway's families are in the [Metrics Reference](metrics.md).
