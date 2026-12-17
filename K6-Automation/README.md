# k6 Automation on HyperExecute

[`hyperexecute_k6_automation.py`](../hyperexecute_k6_automation.py) runs a k6 load test on HyperExecute (TestMu) through the API. It covers every step:

1. Create a project
2. Upload the files
3. Trigger the test
4. Wait for the job
5. Download the reports

It is the k6 version of [`hyperexecute_automation.py`](../hyperexecute_automation.py), which does the same for JMeter.

---

## Files

| File | What it is |
|---|---|
| [`hyperexecute_k6_automation.py`](../hyperexecute_k6_automation.py) | The automation script, with three commands: `create`, `upload`, `trigger` |
| [`k6_sample_test.js`](../k6_sample_test.js) | Sample k6 API test (GET + POST, checks, thresholds, `handleSummary` report) |

Requirements: Python 3.8+ and `requests` (`pip install -r requirements.txt`).

Run every command from the repository root, where the script and the sample test live.

---

## Credentials

The script needs your LambdaTest username and access key. Set them once per shell:

```bash
export LAMBDATEST_USERNAME=<username>
export LAMBDATEST_ACCESS_KEY=<access key>
```

Or pass them on each command with `--userName <username> --accessKey <access key>`. Flags win over the environment variables.

Without credentials the script stops with `Credentials required` before it calls any API.

---

## Quick start

A command is always required: `create`, `upload` or `trigger`. Running the script with no command prints the usage and exits.

```bash
# 1. Create a k6 project and upload the script (and any data files). Prints the Project ID.
python3 hyperexecute_k6_automation.py create \
  --project-name my-k6-api-test \
  --files k6_sample_test.js

#    ...or create, upload and run in one go
python3 hyperexecute_k6_automation.py create --run \
  --project-name my-k6-api-test --files k6_sample_test.js \
  --vus 10 --duration 120 --rampup 30

# 2. Run a test on the project: waits for the job, then downloads the reports
python3 hyperexecute_k6_automation.py trigger \
  --project-id <PROJECT_ID> --script k6_sample_test.js \
  --vus 10 --duration 120 --rampup 30 \
  --env BASE_URL=https://quickpizza.grafana.com \
  --tags team=qa --job-label k6-nightly \
  --output results/k6_nightly

# Re-upload after editing the script (same project)
python3 hyperexecute_k6_automation.py upload \
  --project-id <PROJECT_ID> --files k6_sample_test.js
```

---

## End-to-end flow (APIs used)

| Step | API |
|---|---|
| Create project | `POST https://api-hyperexecute.lambdatest.com/logistics/v1.0/project` → `{"name": "...", "type": "k6"}` |
| Upload files | `POST .../logistics/v1.0/project/{projectId}/files/upload` (multipart, every file in the field `files`) |
| Trigger | `POST .../reception/api/project/{projectId}/trigger-job` (payload below) |
| Job status | `GET https://api.hyperexecute.cloud/v2.0/job/{jobId}` → `initiated` → `running` → `completed` / `failed` |
| Artifact status | `GET https://api.hyperexecute.cloud/v2.0/job/{jobId}/artefacts` |
| Download | `GET https://api.hyperexecute.cloud/v2.0/artefacts/{jobId}/download?name=<artifact>` |

Every call uses Basic auth: `base64(username:accessKey)`.

### Trigger payload

```json
{
  "k6": [{
    "script": "k6_sample_test.js",
    "vus": 10,
    "duration": 120,
    "rampup": 30,
    "region": "eastus",
    "env":  { "BASE_URL": "https://quickpizza.grafana.com" },
    "tags": { "team": "qa" }
  }],
  "jobLabel": ["k6-nightly"],
  "concurrency": 1,
  "globalTimeout": 30,
  "uploadArtefacts": [{ "name": "k6-report", "path": ["k6-report-*"] }]
}
```

The script builds this payload from its CLI flags. Each `--script` value becomes one entry in `k6[]`.

---

## Reports and artifacts

| Artifact | Contents | Produced by |
|---|---|---|
| `k6-logs` | `k6-run.log` (console output and text summary), `k6-errors.csv` (failed requests) | Platform, every run |
| `k6-reports` | `k6-summary.json` (**JSON report**), `k6-report.html` (**HTML report**, the k6 web dashboard) | Platform, every run |
| `k6-report` | `k6-report-summary.json` / `.html` | Only if the script has a `handleSummary()` like the sample (optional) |

The script downloads every artifact into `results/`, unzips it, and prints a summary:

```
  Requests        238 (3.38/s)
  Failed rate     0.00 %
  Resp avg        47.8 ms
  Resp p90        110.3 ms
  Resp p95        119.7 ms
  Checks          357 passed / 0 failed
  Summary JSON    results/..._k6-reports/.../k6-summary.json
  HTML report     results/..._k6-reports/.../k6-report.html
```

Each artifact is saved as `<prefix>_<artifact>.zip` and unzipped into the folder `<prefix>_<artifact>/`. The prefix is `results/<jobId>` unless you set `--output`.

Notes:
- **Failed jobs:** reports are still downloaded when the job fails (for example, when a threshold is crossed). The script then exits with code `1`, so a CI step fails too.
- **Short runs:** k6 skips the HTML report on very short runs ("not enough data").
- **Extra files:** collect any other file the script writes with `--extra-artifact "name=glob1,glob2"`.

---

## k6 rules on HyperExecute (differences from JMeter)

| Rule | Detail |
|---|---|
| Region | Only `eastus`. Other regions are rejected. |
| Load profile | `--vus`, `--duration` and `--rampup` are **required in the trigger**. `options` in the script that set VUs or duration are overridden. `iterations` is not supported. |
| Script type | `.js` or `.ts`. Uploads accept `.js .mjs .cjs .ts .json .csv .txt .yaml .yml .xml .html .pem .crt .key .bin .proto` (at most 20 files). |
| Blocked k6 args | `--vus --duration --stage --iterations --out -o --summary-export --config ...` (the platform sets these). `--k6-args` is for things like `--insecure-skip-tls-verify`. |
| Env vars | `--env KEY=VALUE`, read in the script as `__ENV.KEY`. Not allowed: `K6_*` (except the browser ones), `PATH`, `LD_*`, `INFLUX_*`, `HYPEREXECUTE_*`; also values containing quotes, `$` or `\`. |
| Tags | `--tags KEY=VALUE`. `jobId` and `region` are reserved. |
| Timeout | `rampup + duration` must be less than `--global-timeout` (minutes, default 150). |
| Scaling | VMs = `ceil(vus / min(1500, --max-vusers-per-vm))` |

The script checks all of these locally before calling the API, so mistakes fail fast with a clear message.

---

## Command reference

All commands accept `--userName`, `--accessKey` and `--debug`.

| Command | Required flags | What it does |
|---|---|---|
| `create` | `--project-name`, `--files` | Creates a k6 project and uploads the files. Add `--run` (with `--vus` and `--duration`) to run a test right away. |
| `upload` | `--project-id`, `--files` | Uploads or replaces files in an existing project. |
| `trigger` | `--project-id`, `--script`, `--vus`, `--duration` | Runs a test, waits for it, downloads the reports. |

`trigger` (and `create --run`) options:

| Flag | Meaning |
|---|---|
| `--project-id` | Project ID, or the `HYPEREXECUTE_PROJECT_ID` env var |
| `--script` | Uploaded script name(s) |
| `--vus` / `--duration` / `--rampup` | Load profile: users, steady-state duration in seconds, ramp-up in seconds |
| `--env` | Values passed to the script as `KEY=VALUE` |
| `--tags` | Tags added to every metric, as `KEY=VALUE` |
| `--k6-args` | Extra k6 flags (not the blocked ones) |
| `--platform` | `azure` / `aws` / `gcp` (optional) |
| `--max-vusers-per-vm` | VUs per VM (controls sharding) |
| `--global-timeout` | Job timeout in minutes |
| `--concurrency` | Job concurrency (default `1`) |
| `--job-label` | Label shown on the dashboard |
| `--extra-artifact` | Extra files to collect, as `name=glob[,glob]` |
| `--no-report-artifact` | Skip the `k6-report` (`handleSummary`) artifact |
| `--output` | Prefix for downloaded zips (default `results/<jobId>`) |
| `--no-download` | Only run, don't download |
| `--job-poll-interval` / `--artifact-poll-interval` | Seconds between status checks (default `10` each) |
| `--debug` | Print the HTTP calls and payloads |

---

## Troubleshooting

| Message | Cause and fix |
|---|---|
| `the following arguments are required: command` | No command given. Add `create`, `upload` or `trigger`. |
| `Credentials required` | Set `LAMBDATEST_USERNAME` and `LAMBDATEST_ACCESS_KEY`, or pass `--userName` and `--accessKey`. |
| `Project ID required` | Pass `--project-id` or set `HYPEREXECUTE_PROJECT_ID`. `create` prints the ID. |
| `A project named '...' already exists` | Use `trigger` with that project's ID, or pick another `--project-name`. |
| `Fix these before triggering:` | A local check failed (see the rules table above). Nothing was sent to the platform. |
| `Trigger rejected (HTTP 4xx)` | The platform refused the payload. Re-run with `--debug` to see the request and the response. |
| `No HTML report found` | The run was too short for k6 to build the dashboard. Use a longer `--duration`. |
| `Not produced: k6-report` | The script has no `handleSummary()` that writes `k6-report-*` files. Add one, or pass `--no-report-artifact`. |
| `NotOpenSSLWarning` from `urllib3` | A harmless warning from the macOS system Python. The script still works. |
