---
title: Grand Central Overview
---

# Grand Central Overview

Grand Central is the part of SMG that chooses a worker for each request by rules that you write in a file. This page explains what it does, when to turn it on, and what happens to a request under it. Read it before the other Grand Central pages. To try it on your own gateway first, follow [Grand Central](../../getting-started/grand-central.md) in Getting Started.

---

## What is Grand Central?

Take a gateway with two workers that serve the model `chat-small`. A request for `chat-small` arrives. Without Grand Central, the `--policy` flag decides which of the two workers gets it. With Grand Central, a file of rules decides.

That file is the **policy spec**: a YAML or JSON file that says how to choose a worker for each request. Older pages of this site call it the policy document. Here is a small one:

```yaml
apiVersion: smg.policy/v1
profiles:
  default:
    filter: [healthy, not-overloaded, not-tried]
    score: [least-load]
    pick: best
```

A **profile** is one way to choose a worker. This profile first removes the workers that are unhealthy, overloaded, or already tried for this request. It then rates the rest by their estimated wait, and picks the worker with the best rating. The spec has no other rules, so this profile serves every request, whatever its model.

Some gateways split each request between two workers: a **prefill** worker reads the prompt, and a **decode** worker writes the answer. Such a prefill-decode gateway needs a binding as well, as [Bindings](bindings.md#plans-one-worker-or-a-pair) explains.

By default, Grand Central is off: `--grand-central` is `off`, and the routing policies of [Load Balancing](../routing/load-balancing.md) choose the workers.

---

## When should you use it?

Turn Grand Central on when the `--policy` flag cannot say what you need. These are the cases it is built for:

| You want to | What Grand Central offers |
|-------------|---------------------------|
| Route requests differently by model, prompt size, header, caller or priority | [Bindings](bindings.md) send each kind of request to its own profile. |
| Give each caller a budget of requests or tokens a minute | [Rate limits](admission.md#rate-limits), counted by Grand Central. |
| Make batch requests wait while the workers are busy | [Load limits and queues](admission.md#load-limits). |
| Send a share of the traffic to a new profile, or let a new profile choose a worker for each request without using its choice | [Canary and shadow profiles](bindings.md#trying-a-profile-safely-shadow-and-canary). |
| See why a request went to a worker | Decision records at `/policy/explain/{request_id}`. See [Routing Decisions](../../reference/api/admin.md#routing-decisions). |
| Let several gateways share one set of decisions | [Remote mode](run-modes.md#remote-mode), a preview in this release. |

If none of these applies, you gain nothing by turning it on. With `--grand-central on` and no spec file, the gateway builds the spec that matches your routing flags. Placement then follows the same rule as your `--policy` value.

---

## What happens to a request?

Grand Central handles each request in four steps:

1. **A binding chooses the profile.** A **binding** is a rule that matches requests, for example by model name. The bindings are read in order, and the first one that matches decides.
2. **The rate limits check the request.** This step runs only when the binding names an **admission**: a named block of the spec that holds rate limits, a queue, or both. A request over an enforced rate limit is refused at once.
3. **The queue holds low-priority requests while the workers are busy.** This step runs only when the admission has load limits and a queue.
4. **The profile chooses the worker.** Its filters remove workers, its scorers rate the rest, and its picker chooses one.

Every request ends in one of three outcomes:

| Outcome | What it means | What the client gets |
|---------|---------------|----------------------|
| A pick | A worker was chosen, with up to three alternates in case it cannot take the request. | The worker's answer. |
| A refusal | No worker was chosen. The refusal names its reason. | An error status, such as `503` with the code `no_available_workers`. |
| A hold | The request waits in a queue for its turn. | Nothing until its turn. A `429` if its wait runs out. |

The Grand Central pages and its metrics call a refusal a **shed**. [Grand Central Gateway Reference](../../reference/grand-central.md#what-a-client-receives) lists every status and code.

---

## Two ways to run it

| Mode | Who chooses the worker | Who keeps the worker list | How to turn it on |
|------|------------------------|---------------------------|-------------------|
| In process | Grand Central, inside the gateway | The gateway | `--grand-central on` |
| Remote mode, a preview | A standalone controller, for every gateway that asks it | The controller | `--grand-central on --grand-central-address HOST:PORT` |

**In process** means that Grand Central runs inside the gateway's own program. This is the mode to start with. Each gateway reads its own spec file and decides alone.

In **remote mode**, each gateway asks a separate program, the controller, which worker gets each request. The controller keeps one worker list, one spec and one set of counts for all its gateways. A gateway decides a request by itself when no answer comes within 5 ms.

Remote mode is a preview in this release. It works as these pages say, within the limits they list, and its behaviour and its wire may still change in a later release. The **wire** is the set of messages that a gateway and the controller send each other. [Run Modes](run-modes.md) explains both modes and lists what remote mode cannot do yet.

---

## What is not built in this release

These things do not work in the SMG gateway or in the controller:

- **Plugins.** A **plugin** is a stage that you write yourself, as a WebAssembly component or a gRPC service. Only a Rust program that builds Grand Central into its own code can load one. Neither the SMG gateway nor the controller loads a plugin.
- **TLS to gRPC workers.** Grand Central reaches a gRPC worker over a clear-text channel.
- **Load limits on encode workers that count sent requests.** A spec that uses a `sent.` value in a load limit of the `encode` pool is refused.
- **Two ways of keeping sessions in one prefill-decode gateway.** The `manual` policy keeps each session on one worker by itself. [Sticky sessions](../routing/sticky-sessions.md), turned on by `--routing-key-override`, do the same for other policies. A gateway that uses `manual` on one side and sticky sessions on the other is refused at start-up.
- **Cache events from an engine that requires an API key.** A **cache event** is a message in which an engine reports what its cache holds. Grand Central reads cache events to send a prompt to a worker that already holds its start. Neither the gateway nor the controller sends a key on the gRPC channel that carries them.
- **A request that chooses its own overload settings.** A binding's `overload` block says whether overloaded workers are kept out, and whether a request is refused when every worker is overloaded. A request cannot choose these settings for itself. This one is not planned.

Remote mode has limits of its own. [What remote mode cannot do yet](run-modes.md#what-remote-mode-cannot-do-yet) lists them.

---

## Where to go next

| You want to | Read |
|-------------|------|
| Turn it on and write a first spec | [Grand Central](../../getting-started/grand-central.md) in Getting Started |
| Understand filters, scorers and pickers | [Routing Profiles](profiles.md) |
| Send different requests to different profiles | [Bindings](bindings.md) |
| Limit request rates, or hold batch work | [Admission](admission.md) |
| Run one controller for several gateways | [Run Modes](run-modes.md) |
| Look up a field of the spec | [Grand Central Policy Spec Reference](../../reference/grand-central-policy-spec.md) |
| Look up a flag, a status code or a metric | [Grand Central Gateway Reference](../../reference/grand-central.md) |
