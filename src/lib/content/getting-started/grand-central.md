---
title: Grand Central
---

# Grand Central

Grand Central is the part of SMG that chooses a worker for each request by rules that you write. This page takes you from your current gateway to one that Grand Central runs. You write a first set of rules, check it, start the gateway with it, and see one request routed by it. Then you add a rate limit, a load limit and a queue, one step at a time.

<div class="prerequisites" markdown>

#### Before you begin

- Completed the [Getting Started](index.md) guide
- Two workers running that serve the same model
- The `smg` command, from Cargo, a source build, pip or the Docker image
- For Steps 7 and 8: workers that send load reports, as [Step 7](#step-7-add-a-load-limit-and-a-queue-that-only-count) explains

</div>

The examples use two workers at `http://worker1:8000` and `http://worker2:8000`. Replace them with your own worker URLs. Replace `my-model` with the model that your workers serve. The gateway listens on port 30000 by default, and the examples send requests there.

---

## Step 1: Turn Grand Central on with your current flags

By default, `--grand-central` is `off`, and the gateway's built-in routing policies choose the workers. Add `--grand-central on` to the start line that you use today, and keep your routing flags:

```bash
smg launch \
  --worker-urls http://worker1:8000 http://worker2:8000 \
  --policy round_robin \
  --grand-central on
```

Look for this line in the gateway's log:

```text
Grand Central decides in process, by the policy spec that the routing settings mean
```

Grand Central now chooses the workers. "In process" means that it runs inside the gateway's own program.

Grand Central reads its rules from a **policy spec**: a YAML or JSON file that says how to choose a worker for each request. Older pages of this site call it the policy document. When you give no file, as here, the gateway builds a spec from your routing flags.

**Does this change where your requests go?** The rule stays the same: with `--policy round_robin`, the workers still take requests in turn. A single request is not promised to reach the same worker that the built-in policy would have chosen.

To see the spec that the gateway built, print it:

=== "Cargo binary"

    The `smg` binary from `cargo install` or a source build has `--print-policy-spec`. Run your start line with it in place of `--grand-central on`. The gateway prints the spec and exits. It starts nothing and opens no port.

    ```bash
    smg launch \
      --worker-urls http://worker1:8000 http://worker2:8000 \
      --policy round_robin \
      --print-policy-spec
    ```

    ```yaml
    apiVersion: smg.policy/v1
    generation: 1
    profiles:
      round_robin:
        filter:
        - healthy
        - not-overloaded
        - not-tried
        score: []
        pick: round-robin
    bindings:
    - match:
        model: '*'
        phase: []
      profile: round_robin
    ```

    `generation` is the spec's version number. A gateway that watches its spec file raises it by one at each edit that takes effect. The spec has one profile, named `round_robin`, and one binding that sends every model (`'*'`) to it. Step 2 explains profiles and bindings.

=== "pip or Docker"

    The Python launcher behind `pip install smg` and the container image has no `--print-policy-spec`. Skip this command. Step 2 writes a spec by hand.

Stop the gateway with Ctrl-C before you go on.

---

## Step 2: Write a first policy spec

Save this file as `policy.yaml`:

```yaml
apiVersion: smg.policy/v1
profiles:
  default:
    filter: [healthy, not-overloaded, not-tried]
    pick: round-robin
explain:
  sample: 1
```

Where to save it:

- With the `smg` command, save it in the folder where you start the gateway.
- With the Docker image, save it in a folder on the host. Step 4 mounts that folder into the container.

A **profile** is one way to choose a worker. It runs in three stages. Filters remove the workers that should not take the request. Scorers rate the workers that are left, and a picker chooses one.

| Line | What it does |
|------|--------------|
| `apiVersion: smg.policy/v1` | Names the format. It is required, and this is its only value. |
| `profiles:` | Lists the profiles by name. This spec has one, named `default`. |
| `filter: [healthy, not-overloaded, not-tried]` | Removes workers that are not healthy, workers that are overloaded, and workers that this request already tried. |
| `pick: round-robin` | Chooses the workers in turn. This profile has no scorer, so it rates nothing. |
| `explain: { sample: 1 }` | Keeps a record of every decision, so that you can read it back in Step 5. The default, `0`, keeps none. |

A worker's **KV cache** is the memory where it keeps the computed state of its prompts. A worker is **overloaded** when 8 or more requests wait in its queue, or when it uses 0.8 or more of its KV cache. Those are the defaults of the gateway's `--worker-overload-waiting-requests` and `--worker-overload-token-usage` flags.

This spec has one profile and no bindings. A **binding** is a rule that says which requests use which profile.

With no bindings, the one profile serves every request that one worker answers alone, whatever its model. With two plain workers like these, that is every request. A gateway with separate prefill and decode workers needs bindings.

---

## Step 3: Check the spec before you start

=== "Cargo binary"

    Add `--check-policy-spec` to the start line that you will use in Step 4:

    ```bash
    smg launch \
      --worker-urls http://worker1:8000 http://worker2:8000 \
      --grand-central on \
      --policy-spec policy.yaml \
      --check-policy-spec
    ```

    If the gateway would accept the spec at start-up, the check prints one line and exits with code 0:

    ```text
    Grand Central: the policy spec policy.yaml passes this gateway's checks
    ```

    If the gateway would refuse the spec, the check prints the same `Error:` line that a refused start prints, and exits with code 1. The line gives the reason and where the fault is. That is a field's path, a profile's name, a binding's number, or a line and column. The check starts nothing: it opens no port and reaches no worker.

=== "pip or Docker"

    The launcher has no `--check-policy-spec`. Start the gateway as Step 4 shows instead. At start-up the gateway runs the same check first, before it opens any port.

    If the check refuses the spec, the gateway stops. The launcher logs a line that begins `Error starting router:`, followed by the same reason and place of the fault.

---

## Step 4: Start the gateway with the spec

Start the gateway with `--policy-spec`, and take `--policy` out of the line:

=== "smg command"

    ```bash
    smg launch \
      --worker-urls http://worker1:8000 http://worker2:8000 \
      --grand-central on \
      --policy-spec policy.yaml
    ```

=== "Docker"

    Run the command in the folder that holds `policy.yaml`. It mounts that folder at `/etc/smg` in the container, and gives the flag the path inside the container:

    ```bash
    docker run -d \
      --name smg \
      -p 30000:30000 \
      -p 29000:29000 \
      -v "$PWD":/etc/smg \
      lightseekorg/smg:latest \
      --worker-urls http://worker1:8000 http://worker2:8000 \
      --grand-central on \
      --policy-spec /etc/smg/policy.yaml
    ```

    The image runs as a user without root rights, with the user ID 65532. Make sure that this user can read the file, for example with file mode `644`.

The spec replaces the routing flags. They are the policy names, such as `--policy` and `--prefill-policy`, and each policy's own settings, such as `--cache-threshold`. They also include `--worker-overload-protection`, `--disable-worker-overload-protection`, `--worker-overload-shed`, the five `--worker-warmup-*` flags, `--pd-pairing-mode`, `--routing-key-override`, `--grouped-dp-sticky` and `--dp-minimum-tokens-scheduler`. The two overload thresholds of Step 2 stay on the line.

Leave them all out. The Cargo binary refuses each one beside `--policy-spec`, and names it. The launcher refuses each one that is not at its default value. [Common errors](#common-errors) shows the message.

Look for these two lines in the log. Under the Docker tab, read the log with `docker logs smg`.

```text
Grand Central decides in process, by the policy spec policy.yaml
the policy spec file is watched: an edit takes force with no restart path=policy.yaml
```

Under the Docker tab, both lines show the path as the flag gives it: `/etc/smg/policy.yaml`.

The second line matters for the steps that follow. The gateway checks the file for changes once a second. An edit takes effect about two seconds after you save the file, with no restart.

---

## Step 5: Send a request and see how it was routed

Send one chat request, and keep the response headers with `-i`:

```bash
curl -s -i http://localhost:30000/v1/chat/completions \
  -H 'content-type: application/json' \
  -d '{"model": "my-model", "messages": [{"role": "user", "content": "Say hello"}]}'
```

The `x-request-id` header in the response is the request's id:

```text
HTTP/1.1 200 OK
[...]
x-request-id: chatcmpl-U9eglqalLuICVZyStAPIvqo2
```

Now ask the gateway how it routed that request.

`/policy/explain/` is an admin route. Its key depends on how your gateway runs:

- With no keys configured, the route needs none.
- With `--api-key`, add `-H 'Authorization: Bearer <your key>'` to the command.
- With control-plane auth (`--control-plane-api-keys`, or `--jwt-issuer`), send a control-plane key or token in the same header. The `--api-key` value is not accepted then.
- With per-tenant keys alone (`--tenant-api-key`), the route answers nobody.
- With `--admin-port`, send the call to that port instead of 30000.

Put your own request id at the end of the path. `python3 -m json.tool` prints the answer one field per line:

```bash
curl -s http://localhost:30000/policy/explain/chatcmpl-U9eglqalLuICVZyStAPIvqo2 | python3 -m json.tool
```

The answer is the **decision record**: what Grand Central chose, and the names of the profile and stages that chose it. Look for these fields:

| Field | What it tells you |
|-------|-------------------|
| `url`, under `decision` then `pick` then `targets` | The worker the request went to. |
| `profile_name` | The profile that decided: `default`. |
| `filter_names`, `picker_name` | The profile's stages: the three filters, and `round-robin`. |

Send the chat request a second time, and read its record the same way. It went to the other worker, because `round-robin` takes the workers in turn. [Routing Decisions](../reference/api/admin.md#routing-decisions) describes every field of the record, and the keys that the route accepts.

---

## Step 6: Add a rate limit

A **rate limit** gives a group of requests a budget for each minute. Rate limits live in an **admission**: a named block of the spec that a binding points to. Replace the contents of `policy.yaml` with this file and save it:

```yaml
apiVersion: smg.policy/v1
profiles:
  default:
    filter: [healthy, not-overloaded, not-tried]
    pick: round-robin
admissions:
  shared:
    rate_limits:
      - by: admission
        requests_per_minute: 2
        mode: enforce
bindings:
  - match: { model: "*" }
    profile: default
    admission: shared
explain:
  sample: 1
```

| Line | What it does |
|------|--------------|
| `admissions: shared:` | Defines one admission, named `shared`. |
| `by: admission` | Keeps one budget for all requests of the bindings that name `shared`. The other value, `tenant`, is the default: it keeps a budget for each caller. |
| `requests_per_minute: 2` | Sets the budget to 2 requests a minute. |
| `mode: enforce` | Refuses a request when the budget is empty. The default, `count-only`, refuses nothing and only counts the requests that it would refuse. |
| `bindings:` | Holds one binding. It sends every model (`"*"`) to the profile `default`, and applies the admission `shared` to those requests. |

An admission is on only where a binding names it. That is why this spec now has a binding.

The budget works like a bucket. It starts full, each request takes one from it, and it refills evenly over each minute. Here the bucket holds 2 requests, and it refills by 1 request every 30 seconds.

About two seconds after you save the file, the log says `an edit of the policy spec file is in force`. Now send the chat request from Step 5 three times within 30 seconds. The first two pass. The third gets this answer:

```text
HTTP/1.1 429 Too Many Requests
content-type: application/json
x-smg-error-code: policy_rate_limit_exceeded
retry-after: 20
[...]

{"error":{"type":"rate_limit_error","code":"policy_rate_limit_exceeded","message":"A rate limit of the policy spec in force refused this request: no room in its requests","param":null}}
```

`Retry-After` is the number of seconds until the budget has room again, rounded up to a whole second. Its value depends on when you sent the requests. The gateway does not retry this 429 on another worker.

---

## Step 7: Add a load limit and a queue that only count

A **load limit** compares how busy a group of workers is with the capacity that you give it. Here that group is the two workers of your model. When the load limit is full, the admission's **queue** holds low-priority requests until there is room.

### Priority bands

The queue chooses the requests that wait by their **priority band**: a number for how urgent a request is. A client chooses the band with the `x-smg-priority` header. The header's value is the request's **class**:

| Class | Band |
|--------------|------|
| `system` | 200 |
| `interactive` | 100 |
| `default` | 0 |
| `bulk` | -100 |

A request with no `x-smg-priority` header is in band 0. By default, the gateway also caps every caller's class at `default`. So a request that sends `interactive` or `system` is in band 0 too. [Priority Scheduler](../reference/priority-scheduler.md#tenant-clamp) explains that cap and how to raise it.

### Load reports

A **load report** is a set of figures that a worker gives about itself, such as its queued requests and its KV-cache use. The gateway asks each worker for one every 10 seconds by default.

The gateway first asks an HTTP worker's own load route: a URL on the worker that answers with its load. A vLLM or SGLang worker without one reports through its `/metrics` page. A worker whose engine offers neither sends no load report.

To see which of your workers send one, ask the gateway:

```bash
curl -s http://localhost:30000/loads
```

This route needs no key. The answer lists each worker that has a current load report. A worker that is missing from the answer sends none. Read it at least 10 seconds after start-up, the default time between two polls.

The load limit below needs both workers in the answer. [Overload Protection](../concepts/reliability/overload-protection.md) lists where each kind of worker's load report comes from.

### The spec

In this step the queue only counts. It holds no request yet, so you can see what it would do first. Replace the contents of `policy.yaml` with this file:

```yaml
apiVersion: smg.policy/v1
view:
  max_report_age_ms: 15000
profiles:
  default:
    filter: [healthy, not-overloaded, not-tried]
    pick: round-robin
admissions:
  shared:
    rate_limits:
      - by: admission
        requests_per_minute: 600
        mode: enforce
    load_limits:
      - used: { load.queued: 1, sent.requests: 1 }
        capacity_per_worker: 1
    scheduler:
      retry_after_s: { min: 10, max: 30 }
      queues:
        - priority: { max: -1 }
          size: 500
          timeout_ms: 60000
bindings:
  - match: { model: "*" }
    profile: default
    admission: shared
explain:
  sample: 1
```

The rate limit is now 600 requests a minute, so it stops refusing your test requests. The new lines:

| Line | What it does |
|------|--------------|
| `used: { load.queued: 1, sent.requests: 1 }` | Measures each worker's use. It adds the requests queued in the worker's last load report and the requests sent since then that have not ended. |
| `capacity_per_worker: 1` | Gives each worker a capacity of 1, in the units of `used`. With two workers, the load limit's ceiling is 2. |
| `view: { max_report_age_ms: 15000 }` | Counts a load report for 15 seconds after it arrives. An older report counts as missing. |
| `scheduler:` | The queue's settings. A spec with a load limit must have one. |
| `retry_after_s: { min: 10, max: 30 }` | The range of seconds from which a refusal's `Retry-After` value is drawn. |
| `priority: { max: -1 }` | The priority bands that wait in this queue: every band below 0. So only `bulk` requests wait. |
| `size: 500` | The most requests that wait in the queue at one time. |
| `timeout_ms: 60000` | The longest that one request waits: 60 seconds. |

A capacity this small keeps the test easy to see. For real traffic, find the number under `count-only` first, by reading the ratio below.

A load limit that reads a `load.` value requires the `view.max_report_age_ms` line. The scheduler has no `mode` line, so it runs in its default mode, `count-only`. That mode holds nothing, and counts the requests that it would hold.

### Check what the load limit counts

Wait until the log says `an edit of the policy spec file is in force`, then two seconds more.

Send three chat requests with the header `-H 'x-smg-priority: bulk'`, and leave at least one second between them. Then read the admission's metrics on the gateway's metrics port, 29000 by default:

```bash
curl -s http://localhost:29000/metrics | grep smg_policy_admission
```

Check these three series:

| Series | What to look for |
|--------|------------------|
| `smg_policy_admission_load_limit_workers` | The number of workers that the load limit counts. It must read 2 here. |
| `smg_policy_admission_load_limit_use_ratio` | The use divided by the ceiling. At 1, the load limit is full. |
| `smg_policy_admission_requests_total` | The `bulk` requests by their answer. `passed` means that a request fit. `would-hold` means that it would have waited. |

With idle workers and a second between the requests, every request fits, so you see lines like this one:

```text
smg_policy_admission_requests_total{admission="shared",band="-100",result="passed"} 3
```

Requests sent closer together than one second can read `would-hold` in this step, even on idle workers.

If `smg_policy_admission_load_limit_workers` still reads 0 a few seconds after the edit, the load limit has no fresh load report to count. Stop here, and check your workers with `/loads` as shown above. Under `enforce`, a load limit that counts no worker holds every `bulk` request until it times out.

---

## Step 8: Hold batch requests while the load limit is full

Add `mode: enforce` to the scheduler, and save the file:

```yaml
    scheduler:
      mode: enforce
      retry_after_s: { min: 10, max: 30 }
      queues:
        - priority: { max: -1 }
          size: 500
          timeout_ms: 60000
```

The rest of the file stays as it was in Step 7. Now the queue holds `bulk` requests while the load limit is full. Here is what happens with three `bulk` requests that arrive together at two idle workers:

1. The ceiling is 2: a capacity of 1 for each of the two workers. The use is 0.
2. The first request fits, and the gateway sends it. The use is 1.
3. The second request fits too. The use is now 2, so the load limit is full.
4. The third request waits in the queue. Its client receives nothing yet.
5. By default, a full load limit opens again when its use falls to 9 tenths of its ceiling: 1.8 here. The load limit's `reopen` field changes that share. The use counts whole requests, so here it opens when the use falls to 1.
6. The use falls when one of the first two requests ends. It also falls at the next load report. The report covers the requests sent before it, so the `sent.requests` part of the use drops to 0. The report's `load.queued` counts only queued requests, and the first two are running. So here the third request leaves within 10 seconds, even while the first two still run.
7. The third request is then sent, like any other request.

To see this, send three long `bulk` requests at the same time, then read the metrics one second later:

```bash
for i in 1 2 3; do
  curl -s -o /dev/null http://localhost:30000/v1/chat/completions \
    -H 'content-type: application/json' \
    -H 'x-smg-priority: bulk' \
    -d '{"model": "my-model", "max_tokens": 2000, "messages": [{"role": "user", "content": "Write a long story."}]}' &
done
sleep 1
curl -s http://localhost:29000/metrics | grep -E 'smg_policy_admission_(held|requests_total)'
```

These two lines show the held request:

```text
smg_policy_admission_held{admission="shared"} 1
smg_policy_admission_requests_total{admission="shared",band="-100",result="held"} 1
```

`smg_policy_admission_held` counts the requests that wait now. If it reads 0, a load report arrived within that second and let the third request go. Run the commands again.

A request without the `bulk` header is never held by this queue. It is sent at once, whatever the load limit shows.

A held request that waits longer than 60 seconds gets a 429 with the code `policy_hold_timeout`. When 500 requests already wait, a new `bulk` request gets a 429 with the code `policy_hold_full`. Both answers carry a `Retry-After` value between 10 and 30 seconds.

---

## Turn Grand Central off

Restart the gateway without `--grand-central on` and without `--policy-spec`. Put back the routing flags that the spec replaced, such as `--policy`. The built-in routing policies then choose the workers, as before.

---

## Common errors

| What you see | Why | What to do |
|--------------|-----|------------|
| `error: the argument '--policy <POLICY>' cannot be used with '--policy-spec <FILE>'`, and exit code 2 (Cargo binary) | The spec replaces the routing flags. The binary refuses a routing flag beside `--policy-spec`, even at its default value. | Take `--policy` and the other routing flags out of the line. |
| `A policy document replaces the routing settings, and these are set beside it:` followed by the settings (pip or Docker) | The same rule. The launcher refuses a routing setting that is not at its default value. | Take those flags out of the line. |
| The gateway does not start, and the error holds `a policy document is run by Grand Central: set --grand-central on` | `--policy-spec` was given without `--grand-central on`. | Add `--grand-central on`. |
| `404` with the code `EXPLAIN_SAMPLE_OFF` from `/policy/explain/...` | The spec in force has no `explain.sample`. | Add `explain: { sample: 1 }` and restart the gateway. An edit does not turn it on while the gateway runs. |
| `404` with the code `DECISION_NOT_KEPT` | No record is kept under that id. An edit of the spec and a restart both empty the kept records. | Send the request again, and use the new `x-request-id`. |
| `404` with the code `GRAND_CENTRAL_OFF` | The gateway runs without `--grand-central on`. | Restart with `--grand-central on`. |
| `an edit of the policy spec file is refused: the spec in force stays` in the log | The saved file failed the check. The old spec keeps running. | Read the reason at the end of the line, fix the file and save it again. |
| `501` with the code `no_policy_plan_for_model` | No binding matches the request's model. | Add a last binding with `match: { model: "*" }`. |
| The gateway refuses the spec of Step 8, and the reason names `priority_scheduler_enabled` | The gateway runs with `--priority-scheduler-enabled`. That scheduler and a queue in `enforce` mode do not run together. | Remove `--priority-scheduler-enabled`, or keep the queue in `count-only` mode. |
| Every `bulk` request waits, then gets `429` with the code `policy_hold_timeout` | The load limit counts no worker, because no worker sent a fresh load report. | Check your workers with `curl -s http://localhost:30000/loads`, as [Step 7](#load-reports) shows. |

---

## Next Steps

- [Grand Central Overview](../concepts/grand-central/overview.md): what Grand Central is, when to use it, and what a request goes through
- [Bindings](../concepts/grand-central/bindings.md) and [Admission](../concepts/grand-central/admission.md): match requests by header, caller or priority, and the full rules of rate limits and queues
- [Grand Central Policy Spec Reference](../reference/grand-central-policy-spec.md): every field of a policy spec
- [Routing Decisions](../reference/api/admin.md#routing-decisions): read a decision record field by field
- [Priority Scheduler](../reference/priority-scheduler.md): the `x-smg-priority` header and the cap on each caller's class
- [Overload Protection](../concepts/reliability/overload-protection.md): the overload thresholds behind the `not-overloaded` filter, and where load reports come from
- [Grand Central Controller](../reference/grand-central-controller.md): one controller that decides for several gateways
