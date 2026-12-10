---
title: Run Modes
---

# Run Modes

Grand Central runs in one of two modes: inside each gateway, or in a standalone controller that several gateways ask. This page explains what each mode does, how to turn it on, and what remote mode cannot do yet. Read [Grand Central Overview](overview.md) first. The controller's flags and calls are in the [Grand Central Controller Reference](../../reference/grand-central-controller.md).

| Mode | Who chooses the worker | Who keeps the worker list | How to turn it on |
|------|------------------------|---------------------------|-------------------|
| In process | Grand Central, inside the gateway | The gateway | `--grand-central on` |
| Remote mode, a preview | The controller, for every gateway that asks it | The controller | `--grand-central on --grand-central-address HOST:PORT` |

The **worker list** is the set of workers to choose from. Whoever keeps it registers or discovers the workers, and checks their health.

---

## In process

**In process** means that Grand Central runs inside the gateway's own program. Each gateway reads its own policy spec and decides alone.

```bash
smg launch \
  --worker-urls http://worker1:8000 http://worker2:8000 \
  --grand-central on \
  --policy-spec policy.yaml
```

Without `--policy-spec`, the gateway builds the spec that matches its routing flags. [Grand Central](../../getting-started/grand-central.md) in Getting Started walks through both.

### Editing the spec while the gateway runs

A gateway that runs alone watches its spec file. It checks the file once a second, and reads it once the file has not changed for one check. So an edit takes effect about two seconds after you save it, with no restart.

The gateway checks an edit as a start-up checks the file. An edit that fails the check changes nothing. The spec in force stays, and one warning in the log gives the reason. An edit keeps the gateway's work:

- A decision under way ends under the spec that it began under.
- A session keeps its worker.
- A request that waits in a queue keeps waiting.

An edit empties the kept decision records, as a restart does.

Some changes need a restart. The gateway refuses an edit that does one of these, and names the field:

- An edit that changes `plans.pd-pair.pairing`, or a binding's `overload.enabled`.
- An edit that turns on `explain.sample` or `issue_session_id` while the spec in force has neither.

### Several gateways with no controller

Each gateway reads its own file and decides alone. A fleet takes a new spec one file at a time. The old and the new spec run side by side until the last file is written.

Rate limits and queues count in each gateway alone. With 3 gateways, a caller with a budget of 600 requests a minute gets about 3 times that budget.

An admission's `share` field fixes this. It is the part of each budget, and of each load limit's room, that one gateway uses. Set it to one over the number of gateways: `share: 0.33` for 3 gateways.

---

## Remote mode

Remote mode is a preview in this release. It works as these pages say, within the limits they list, and its behaviour and its wire may still change in a later release. The **wire** is the set of messages that a gateway and the controller send each other.

In **remote mode**, each gateway asks a standalone program, the **controller**, which worker gets each request. The controller is the `smg-grand-central` program. It keeps the worker list, the policy spec and one set of request counts for all its gateways.

You can run several copies of the controller, called **replicas**. One replica is the **leader**: it decides for every gateway. Each other replica is a **standby**: it copies the leader's state, and takes over when the leader stops. The [lease flags](../../reference/grand-central-controller.md#command-line-flags) of the controller set this up.

A standby copies the leader's worker list only where each controller's `--identity-as-told` lists `replication`. Otherwise a standby that takes over starts with no worker.

### What happens to a request

Take two gateways and one controller. A request reaches the first gateway:

| Step | Who | What happens |
|------|-----|--------------|
| 1 | Gateway | Asks the controller for a worker, and waits 5 ms for the answer. |
| 2 | Controller | Runs the policy spec over its worker list, and answers with a worker. |
| 3 | Gateway | Sends the request to that worker itself. |
| 4 | Gateway | Tells the controller when the request went out and how it ended. |

The 5 ms wait is fixed, and no flag changes it.

### What the gateway still decides by itself

A copy of Grand Central runs inside each gateway, called the gateway's own engine. The gateway decides a request with it, over the worker list that it got from the controller, in these cases:

| Case | What the gateway does |
|------|-----------------------|
| It has no connection to the controller. | Its own engine decides. |
| No answer comes within 5 ms. | Its own engine decides. |
| The controller names workers, and the gateway can send to none of them. | Its own engine decides. |
| The controller answers `Busy`, its word that it decided nothing. | Its own engine decides. |

For a few kinds of request the gateway never asks the controller. Its own engine decides each of those too.

So a gateway that has a worker list still serves its requests when the controller is slow or away. A refusal by the controller is the request's answer: the gateway refuses the request too.

A request of a band that a queue holds is the exception. The gateway does not decide it alone when no answer comes. It holds the request and asks the controller again, until the request's wait in the queue ends.

### Turning remote mode on

1. Start the controller with a spec file. [Deploying the Controller](../../reference/grand-central-controller.md#deploying-the-controller) shows how to build it, or to deploy it with the Helm chart. From a build, this line starts it on this host:

```bash
target/release/smg-grand-central --controller-id controller-0 --spec-file policy.yaml \
  --gateway-listen 127.0.0.1:30100 --control-listen 127.0.0.1:30101 \
  --replication-listen 127.0.0.1:30102 --admin-listen 127.0.0.1:30103 \
  --identity-as-told gateway,control
```

2. Give the controller its workers, in one of two ways. It can discover them itself, with `--discovery-provider`. A build from a checkout needs the `discovery` feature for that: see [Worker Discovery](../../reference/grand-central-controller.md#worker-discovery). Or a program of yours calls `RegisterWorker` on the control listener for each worker. SMG ships no command for that call. [gRPC Calls by Scope](../../reference/grand-central-controller.md#grpc-calls-by-scope) lists it.
3. Start each gateway with the controller's gateway listener as its address:

```bash
smg launch \
  --grand-central on \
  --grand-central-address 127.0.0.1:30100
```

The gateway then follows the controller's worker list, and runs the spec that the controller sends it. Until the first spec arrives, it runs its own spec: the file of `--policy-spec`, or the spec that matches its routing flags. Its log names the controller's address in one line:

```text
Grand Central decides in remote mode: this gateway asks the controller at 127.0.0.1:30100, and runs the policy spec that the routing settings mean until that controller sends its own
```

The gateway refuses to start with `--grand-central-address` in these cases, and [A Gateway Under the Controller](../../reference/grand-central-controller.md#a-gateway-under-the-controller) lists every case:

- Without `--grand-central on`.
- On a system other than Linux or macOS.
- With its own worker URLs: `--worker-urls`, `--encode`, `--prefill` or `--decode`.
- With `--service-discovery`, `--discovery-provider` or `--enable-mesh`.

By default, the gateway connects to the controller without TLS. With `--grand-central-ca-cert-path PATH`, it connects over TLS, trusts only that root certificate, and checks the controller's certificate against the address's host. Start the controller with `--tls-cert` and `--tls-key` in that case.

The gateway presents no certificate of its own. So the controller takes the name that the gateway gives, and its `--identity-as-told` flag must list the `gateway` listener.

### What changes on a gateway under a controller

- Adding, changing or removing a worker at the gateway gets `409` with the code `WORKER_CONTROLLER_OWNED`. Do it at the controller.
- `/loads` and `/get_loads` get `409` with the code `LOADS_CONTROLLER_OWNED`. The gateway polls no worker's load.
- `/readiness` answers `503` until the controller's first worker list has arrived.
- The gateway's health-check, load and overload settings apply to no worker of the list. The controller probes and polls those workers. Give the controller `--load-monitor-interval`, `--worker-overload-waiting-requests` and `--worker-overload-token-usage` instead.
- The gateway's circuit breaker still applies to each worker of the list.
- The gateway gives the controller a name: the value of `HOSTNAME`, a dash and its listen port, such as `smg-router-0-30000`. Two gateways with one name keep ending each other's connection, so give two gateways on one host two ports.
- `/policy/explain/{request_id}` reads only the decisions of the gateway's own engine. The controller's `Explain` call reads the decisions that the controller made.

### Rate limits and queues under a controller

The controller keeps one count for all its gateways, and charges each request that it decides. A gateway's own engine charges the requests that the gateway decides by itself. The controller ignores `share`: its budget is the limit's full amount. Set `share` to one over the number of gateways anyway, for the requests that each gateway decides by itself.

A rate limit `by: tenant` counts each request under the tenant key that its gateway states. So give every gateway the same API keys, `--trust-tenant-header` and `--tenant-header-name`.

The controller keeps one queue for all its gateways, and judges the workers' load once for all of them. A held request waits at its gateway with a **ticket** from the controller: its place in the queue. When the ticket's turn comes, the gateway asks the controller again. A gateway whose priority scheduler is on refuses a spec with a queue in `enforce` mode, also when the controller sends one.

A gateway holds at most one request fewer than its `--max-concurrent-requests`. A request over that count gets `429` with the code `policy_hold_full` at once, and `Retry-After: 1`. Under a controller, no gateway refuses a spec by that bound.

### What remote mode cannot do yet

| What | Today |
|------|-------|
| Keep a rate limit's counts when another controller replica becomes the leader | The new leader does not have the old leader's counts. |
| Keep the record of sent prompt starts when another replica becomes the leader. That record says which worker each prompt start was sent to. | A standby that takes the lead starts with an empty record. |
| Route a prefill-decode pair or an encode request by its uncached tokens | A controller refuses `match.uncached_tokens` on a `pd-pair` or `epd` binding, and beside `override: allowed`. |
| Prove a gateway's identity with a certificate | A gateway presents none, so the controller accepts the name that it gives. |
| Present a client certificate or an API key to a worker | A gateway presents neither to a worker of the controller's list. |
| Use a spec store with more than one controller. A **spec store** is a directory of specs that the controller manages through its spec calls. | A standby gets its spec from a spec file only. |
| Copy a leader's worker list under TLS | A standby copies it only when the controllers start without `--tls-cert`. |
| Size a pair's load limit by uncached tokens | A controller refuses `sent.uncached_tokens` on a load limit of the `prefill` or `decode` side. |
| Run a [canary profile](bindings.md#canary) whose hash ring differs from its binding's. A **hash ring** is the order of workers that `consistent-hash` gives each routing key. | A controller refuses the spec. |
| Poll a worker's load more often than once a second | The controller's `--load-monitor-interval` counts whole seconds, 1 at the least. A gateway alone polls as often as every 100 ms. |
| Reach a worker over ZMQ, a messaging transport that some engines offer | A controller refuses a ZMQ worker. |
| Speak HTTP/2 over clear text to a worker of the controller's list | The gateway uses HTTP/1.1, also under `--upstream-http2`, unless the controller's discovery found the worker at an `http://` address. |
| Keep a worker's count of failed health checks when another replica becomes the leader | The new leader counts from zero. |
| Read cache events from an engine that requires an API key | A controller sends no key to an engine. |
| Have the controller place an encode request whose media item names its worker by a number | The gateway decides that request itself. |
| Tell the controller that a gateway's liveness check doubts a worker | Under a controller the gateway runs no liveness check. It sends its circuit breaker's verdict alone. |
| Keep the lease for a named successor for more than one renew period | Every other standby waits one renew period for it, and then takes the lease itself. |
| Run an audit as a dry run. An audit tries a new spec beside the running one, and serves no request. | Not built. A dry run checks a spec only as one to put in force. |

Two more limits concern a host that runs its own code against the controller.

---

## Where to go next

- [Grand Central Controller Reference](../../reference/grand-central-controller.md): the controller's flags, listeners and calls
- [Grand Central Gateway Reference](../../reference/grand-central.md): the gateway's flags for Grand Central
- [Admission](admission.md): rate limits, load limits and queues
