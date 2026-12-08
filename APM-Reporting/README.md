# APM Reporting with Performance Testing (JMeter + HyperExecute + Dynatrace)

This setup sends the results of a JMeter load test that runs on **TestMu / HyperExecute** to **Dynatrace**, where they appear live on an APM dashboard. You get the same kind of "APM report" that BlazeMeter shows, built only from features HyperExecute already has: external plugin jars and properties files.

**Live dashboard:**
https://myi00262.apps.dynatrace.com/ui/apps/dynatrace.dashboards/dashboard/bf964f8e-637a-4436-a2fd-523220521a0d
(requires a login to the Dynatrace environment; share it from Dynatrace with **Share → Share with users/groups**)

![Dashboard – summary, users, throughput](screenshots/dashboard-1.png)
![Dashboard – response times, requests vs errors, data](screenshots/dashboard-2.png)
![Dashboard – per-transaction summary](screenshots/dashboard-3.png)

---

## How it works

```
JMeter (on HyperExecute)
   └─ Dynatrace MINT Backend Listener   (jmeter-dynatrace-plugin-1.10.0.jar)
         └─ POST every 60 s + at test end ──►  Dynatrace Metrics API v2 (/api/v2/metrics/ingest)
                                                   └─ Dashboard (DQL on jmeter.usermetrics.*)
```

JMeter **pushes** metrics while the test runs. Dynatrace never connects to TestMu.

The plugin sends these metrics:

| Metric (`jmeter.usermetrics.…`) | Meaning |
|---|---|
| `startedthreads`, `finishedthreads`, `minactivethreads`, `maxactivethreads`, `meanactivethreads` | Virtual users |
| `transaction.count`, `transaction.success`, `transaction.error` | Requests / pass / fail per sampler |
| `transaction.hits` | Throughput |
| `transaction.mintime`, `transaction.meantime`, `transaction.maxtime` | Response time (ms) |
| `transaction.sentbytes`, `transaction.receivedbytes` | Network |

Each metric is tagged with `testname`, `users` and `transaction` (the sampler or transaction name).

---

## Files involved

| File | What it is |
|---|---|
| [`jmeter-dynatrace-plugin-1.10.0.jar`](../jmeter-dynatrace-plugin-1.10.0.jar) | Dynatrace MINT backend listener plugin. It is uploaded to HyperExecute with the test. |
| [`UIbasedload_4users.jmx`](../UIbasedload_4users.jmx) | Test plan with the Dynatrace Backend Listener added (4 users) |
| `user.properties` | Holds the Dynatrace URL and token. **Not committed. Create your own (see step 3).** |
| [`dynatrace_jmeter_dashboard.json`](../dynatrace_jmeter_dashboard.json) | Dashboard definition to import into Dynatrace |
| [`plugin_logging.groovy`](../plugin_logging.groovy) | Optional. Writes the plugin's own logs to `plugin-logs/` so they come back as a HyperExecute artifact. |
| [`hyperexecute_automation.py`](../hyperexecute_automation.py) | Creates the project, triggers the run and downloads artifacts. Its `uploadArtefacts` list includes a `plugins` artifact. |

---

## End-to-end setup

### 1. Dynatrace: create an access token

1. In Dynatrace, open **Access Tokens** (search "Access tokens") and select **Generate new token**.
2. Give it a name, e.g. `jmeter-hyperexecute`.
3. Add the scope **`metrics.ingest`** (Ingest metrics). No other scope is needed.
4. Copy the token (`dt0c01.…`). It is shown only once.
5. Your ingest URL is `https://<ENV_ID>.live.dynatrace.com/api/v2/metrics/ingest`.

### 2. JMX: add the Backend Listener

In JMeter: **Test Plan → Add → Listener → Backend Listener**. Place it at Test Plan level, above the Thread Group.

- **Backend Listener implementation:** `com.dynatrace.jmeter.plugins.MintBackendListener`
- **Async queue size:** `5000`

| Parameter | Value | Notes |
|---|---|---|
| `dynatraceMetricIngestUrl` | `${__P(dynatrace.url,https://YOUR_ENV_ID.live.dynatrace.com/api/v2/metrics/ingest)}` | Read from `user.properties` |
| `dynatraceApiToken` | `${__P(dynatrace.token,REPLACE_WITH_DYNATRACE_TOKEN)}` | Read from `user.properties`. Never hard-code it. |
| `samplersRegex` | `.*` | Which samplers to send |
| `testDimensions` | `testname=UIbasedload,users=4` | Tags on test-level metrics |
| `transactionDimensions` | `testname=UIbasedload` | Tags on per-transaction metrics. See the warning below. |
| `enabled` | `true` | |

> ⚠️ **Do not** put `dt.entity.service=...` (or any other `dt.entity.*`) in `transactionDimensions` unless that entity really exists in Dynatrace. Dynatrace accepts those lines and replies "OK", but then **silently drops** them. Every per-transaction tile then shows "No records" and only active users appear.

Optional, for debugging the plugin: add a User Defined Variable on the Test Plan:

| Name | Value |
|---|---|
| `PLUGIN_LOGGING` | `${__groovy(evaluate(new File('plugin_logging.groovy')))}` |

This writes `plugin-logs/dynatrace-mint-listener.log`. Look for `Success, number of metrics written: N` in it.

### 3. Config: create `user.properties`

The HyperExecute trigger API does not accept `-J` properties, so the URL and token go in `user.properties`, which is uploaded with the project:

```properties
dynatrace.url=https://<ENV_ID>.live.dynatrace.com/api/v2/metrics/ingest
dynatrace.token=<your dt0c01 token>
```

> Keep this file out of git. It contains the token.

### 4. HyperExecute: upload and run

```bash
export LAMBDATEST_USERNAME=<username>
export LAMBDATEST_ACCESS_KEY=<access key>

# Create the project and upload the jmx, plugin jar, properties and groovy hook
python3 hyperexecute_automation.py create \
  --project-name UIbasedload-4users-dynatrace \
  --files UIbasedload_4users.jmx jmeter-dynatrace-plugin-1.10.0.jar \
          user.properties system.properties plugin_logging.groovy

# Run it (use the project ID printed by create)
python3 hyperexecute_automation.py trigger \
  --project-id <PROJECT_ID> --jmx-path UIbasedload_4users.jmx \
  --job-label UIbasedload-4users-dynatrace --output results/dynatrace
```

Artifacts downloaded to `results/`:
- `*_JMeter.zip`: JMeter logs and results
- `*_report.zip`: JMeter HTML dashboard
- `*_plugins.zip`: `plugin-logs/` (the Dynatrace plugin log)

### 5. Dashboard: import once

Dynatrace has no ready-made JMeter dashboard, so import the provided one. You only do this once per Dynatrace environment.

1. In Dynatrace, open **Dashboards** and select **Upload** (or **New dashboard → Upload**).
2. Choose [`dynatrace_jmeter_dashboard.json`](../dynatrace_jmeter_dashboard.json).
3. Set the timeframe to cover the run, e.g. **Last 30 minutes**.
4. Click **refresh** after the test ends, because the final batch arrives at test end.

Tiles:
- **Summary:** Total requests, Total errors, Error rate %, Peak users
- **Charts:** Active users, Throughput (hits/min), Mean and max response time per transaction, Requests vs errors, Data received/sent
- **Table:** per-transaction requests, errors, error %, min, mean and max (ms)

Every run that uses the same metric names lands on the same dashboard. To compare runs, filter by `testname`.

### 6. Verify

- **Plugin log:** `plugin-logs/dynatrace-mint-listener.log` should contain `Success, number of metrics written`.
- **In Dynatrace:** open **Notebooks** and run this DQL query:
  ```
  timeseries c = sum(jmeter.usermetrics.transaction.count), by:{transaction}
  ```

---

## Summary of changes on our side

1. The plugin jar is uploaded with the test. HyperExecute already supports external plugins.
2. A Backend Listener was added to the jmx, with the URL and token taken from properties.
3. `user.properties` holds the URL and token, because the trigger API rejects `-J`.
4. The per-transaction tag was fixed: `testname=...`, not a fake `dt.entity.service`.
5. A Dynatrace token with only the `metrics.ingest` scope.
6. A dashboard JSON, imported once.
7. Optional: a plugin log hook and a `plugins` artifact in `hyperexecute_automation.py`.

No changes to the HyperExecute platform were needed.

---

## BlazeMeter vs TestMu (current state)

| | BlazeMeter | TestMu / HyperExecute (this setup) |
|---|---|---|
| Setup | Add APM credentials once in settings and select them in the test | Add the jar, edit the jmx, add the token to `user.properties` |
| Direction | BlazeMeter **pulls** server metrics from the APM tool | JMeter **pushes** load metrics to the APM tool |
| Where results show | Inside the BlazeMeter report, load and server metrics side by side | Only in Dynatrace, not in the HyperExecute report |
| Dashboard | Built in | Imported once per environment (JSON provided) |
| Server metrics (CPU, memory) | Shown next to the load metrics | Only if OneAgent is on the app servers, viewed separately |
| Percentiles (p90/p95) | Yes | No: the plugin only sends min, mean and max |
| jmx changes | None | Backend Listener required |

**To match BlazeMeter, the product would need an "APM integration" setting that:**
- stores the customer's APM keys;
- adds the listener and jar automatically, with no jmx edit;
- either creates the dashboard for the customer, or pulls APM data back into the HyperExecute report as HTML/JSON artifacts.

---

## Known limits

- **No percentiles:** the MINT plugin sends min, mean and max only.
- **No server-side metrics:** these need Dynatrace OneAgent on the application under test.
- **Results stay in Dynatrace:** pulling them back into HyperExecute as HTML/JSON needs a token with read access (`metrics.read`, or a platform token).
- **This sample run's errors:** the browser (WebDriver) steps in `UIbasedload*.jmx` currently have empty scripts, so most steps fail (97.8% errors). That is a problem in the test script, not the integration.
