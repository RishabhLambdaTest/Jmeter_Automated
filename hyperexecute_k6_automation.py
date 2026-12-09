#!/usr/bin/env python3

"""
HyperExecute k6 End-to-End Automation Script

Automates the COMPLETE k6 workflow on HyperExecute:
1. Create a HyperExecute project (type "k6")
2. Upload files (k6 script .js/.ts + any data/module files)
3. Trigger a k6 job (vus / duration / rampup / env / tags / args)
4. Monitor job status until completion
5. Monitor artifact status until completion
6. Download artifacts (k6 summary JSON + HTML report + logs) and print a
   summary of the key metrics from k6-summary.json

Same two-command layout as hyperexecute_automation.py (JMeter):
  create   -> create project + upload files, prints the project ID
  trigger  -> run a test on an existing project, wait, download reports

How k6 runs on HyperExecute (from the platform source):
  - k6 runs ONLY in region "eastus" (any other region is rejected).
  - The platform builds the command itself:
      k6 run --stage '<rampup>s:<vus>,<duration>s:<vus>'   (or --vus/--duration)
             <your args> --tag k=v ... --summary-export k6-summary.json
             --out web-dashboard <script>
    with K6_WEB_DASHBOARD_EXPORT=k6-report.html.
  - Artifacts the platform creates for every k6 job (verified 2026-12-09):
      k6-logs     ->  <n>/k6-run.log (console + text summary),
                      <n>/k6-errors.csv (failed requests)
      k6-reports  ->  k6-summary.json (summary JSON),
                      k6-report.html (k6 web-dashboard HTML report)
    k6 skips the HTML report on very short runs ("not enough data").
  - Optional: a script can also write its own report via handleSummary()
    (see k6_sample_test.js -> k6-report-summary.json/.html). These files are
    collected as the "k6-report" artifact (disable: --no-report-artifact).
  - Load is controlled by the payload (vus / duration / rampup), NOT by
    `options` in the script. `iterations` is not supported.
  - Flags that control load/output (--vus, --duration, --stage, --out, -o,
    --summary-export, --config, ...) are rejected in `args`. `-e KEY=val`
    is allowed, but prefer --env.
"""

import argparse
import base64
import json
import os
import re
import sys
import time
import zipfile
from typing import Any, Dict, List, Optional

import requests

# ---------------------------------------------------------------------- #
# Small helpers for clean, readable terminal output                      #
# ---------------------------------------------------------------------- #
_WIDTH = 62


def ui_header(title: str) -> None:
    print()
    print("=" * _WIDTH)
    print(f"  {title}")
    print("=" * _WIDTH)


def ui_field(label: str, value: Any) -> None:
    print(f"  {label:<16}{value}")


def ui_step(message: str) -> None:
    print(f"  -> {message}")


def ui_ok(message: str) -> None:
    print(f"  [OK] {message}")


def ui_warn(message: str) -> None:
    print(f"  [WARN] {message}")


def ui_error(message: str) -> None:
    print(f"  [ERROR] {message}")


# ---------------------------------------------------------------------- #
# Platform rules for k6 (mirrors HyperExecute reception validation, so   #
# mistakes fail fast locally instead of as an HTTP 400)                  #
# ---------------------------------------------------------------------- #
K6_PROJECT_TYPE = "k6"
K6_REGION = "eastus"
# Artifacts the platform creates by itself for every k6 job (verified live):
#   k6-logs    -> <n>/k6-run.log, <n>/k6-errors.csv
#   k6-reports -> k6-summary.json, k6-report.html (k6 web dashboard)
PLATFORM_ARTIFACTS = ("k6-logs", "k6-reports")
# Our own report artifact: files written by handleSummary() in the script.
DEFAULT_REPORT_ARTIFACT = {"name": "k6-report", "path": ["k6-report-*"]}
SUMMARY_FILES = ("k6-summary.json", "k6-report-summary.json")   # preferred first
HTML_REPORTS = ("k6-report.html", "k6-report-summary.html")
DEFAULT_GLOBAL_TIMEOUT_MIN = 150

ALLOWED_UPLOAD_EXTS = {
    ".js", ".mjs", ".cjs", ".ts", ".json", ".csv", ".txt", ".yaml", ".yml",
    ".xml", ".html", ".pem", ".crt", ".key", ".bin", ".proto",
}
MAX_UPLOAD_FILES = 20
SCRIPT_EXTS = (".js", ".ts")
SCRIPT_PATH_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_./-]{0,255}$")

BLOCKED_LONG_ARGS = {
    "--vus", "--duration", "--stage", "--iterations", "--rps", "--paused",
    "--linger", "--no-thresholds", "--http-debug", "--out",
    "--execution-segment", "--execution-segment-sequence", "--config",
    "--summary-export", "--log-output", "--address", "--log-format",
    "--console-output", "--help", "--version",
}
# Single-dash tokens are rejected if they contain any of these letters.
BLOCKED_SHORT_LETTERS = set("udsipoclah")

ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
ENV_ALLOWED_K6_KEYS = {"K6_BROWSER_HEADLESS", "K6_BROWSER_TIMEOUT",
                       "K6_BROWSER_TRACES_METADATA"}
ENV_BLOCKED_KEYS = {"PATH", "LD_PRELOAD", "LD_LIBRARY_PATH", "BASH_ENV", "ENV"}
ENV_BLOCKED_PREFIXES = ("INFLUX_", "HYPEREXECUTE_")
ENV_BAD_VALUE_CHARS = re.compile(r"['\"$\\\x00-\x1f\x7f]")
RESERVED_TAGS = {"jobId", "region"}


def _parse_kv(items: Optional[List[str]], what: str) -> Dict[str, str]:
    """Turn ['A=1', 'B=2'] into {'A': '1', 'B': '2'}."""
    out: Dict[str, str] = {}
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"{what} '{item}' must be KEY=VALUE")
        k, v = item.split("=", 1)
        out[k.strip()] = v
    return out


def validate_k6_inputs(scripts: List[str], vus: int, duration: int,
                       rampup: Optional[int], global_timeout: Optional[int],
                       args: List[str], env: Dict[str, str],
                       tags: Dict[str, str]) -> List[str]:
    """Return a list of human-readable problems (empty list = OK)."""
    problems = []
    for s in scripts:
        if not s.lower().endswith(SCRIPT_EXTS):
            problems.append(f"script '{s}' must end with .js or .ts")
        if not SCRIPT_PATH_RE.match(s) or ".." in s:
            problems.append(f"script path '{s}' has unsupported characters")
    if vus < 1:
        problems.append("--vus must be at least 1")
    if duration < 1:
        problems.append("--duration must be at least 1 second")
    timeout = global_timeout or DEFAULT_GLOBAL_TIMEOUT_MIN
    if (rampup or 0) + duration >= timeout * 60:
        problems.append(f"rampup + duration ({(rampup or 0) + duration}s) must be "
                        f"less than the global timeout ({timeout} min)")
    for a in args:
        flag = a.split("=", 1)[0]
        if flag in BLOCKED_LONG_ARGS:
            problems.append(f"arg '{a}' is not allowed (the platform controls it)")
        elif a.startswith("-") and not a.startswith("--") and \
                set(a[1:]) & BLOCKED_SHORT_LETTERS:
            problems.append(f"short arg '{a}' is not allowed")
    if len(env) > 100:
        problems.append("at most 100 env vars")
    for k, v in env.items():
        if not ENV_KEY_RE.match(k):
            problems.append(f"env key '{k}' is invalid")
        if (k.startswith("K6_") and k not in ENV_ALLOWED_K6_KEYS) or \
                k in ENV_BLOCKED_KEYS or k.startswith(ENV_BLOCKED_PREFIXES):
            problems.append(f"env key '{k}' is reserved by the platform")
        if len(v) > 256 or ENV_BAD_VALUE_CHARS.search(v):
            problems.append(f"env value for '{k}' is too long or has quotes/$/\\")
    if len(tags) > 50:
        problems.append("at most 50 tags")
    for k in tags:
        if k in RESERVED_TAGS:
            problems.append(f"tag '{k}' is reserved by the platform")
    return problems


class HyperExecuteK6API:
    """HyperExecute API client for k6 projects."""

    def __init__(self, username: str, api_key: str,
                 project_id: Optional[str] = None, debug: bool = False):
        self.username = username
        self.project_id = project_id
        self.debug = debug

        token = base64.b64encode(f"{username}:{api_key}".encode()).decode()
        self.auth_token = token

        # Project/upload/trigger (reception + logistics) host
        self.base_url_trigger = "https://api-hyperexecute.lambdatest.com"
        # Job/artifact status host
        self.base_url_status = "https://api.hyperexecute.cloud"

        self.headers = {
            'accept': 'application/json',
            'Authorization': f'Basic {token}',
            'content-type': 'application/json',
        }
        self.reception_headers = {
            'accept': 'application/json',
            'authorization': f'Basic {token}',
            'content-type': 'application/json',
            'origin': 'https://hyperexecute.lambdatest.com',
            'referer': 'https://hyperexecute.lambdatest.com/hyperexecute/projects',
        }

    def _dbg(self, message: str) -> None:
        if self.debug:
            print(message)

    # ------------------------------------------------------------------ #
    # Step 1: Create project                                             #
    # ------------------------------------------------------------------ #
    def create_project(self, name: str) -> Optional[str]:
        url = f"{self.base_url_trigger}/logistics/v1.0/project"
        payload = {"name": name, "type": K6_PROJECT_TYPE}
        try:
            ui_step(f"Creating project '{name}' ({K6_PROJECT_TYPE}) ...")
            self._dbg(f"[DEBUG] POST {url}\n[DEBUG] {payload}")
            response = requests.post(url, headers=self.reception_headers,
                                     json=payload, timeout=30)
            self._dbg(f"[DEBUG] {response.status_code} {response.text[:300]}")
            try:
                result = response.json()
            except ValueError:
                result = {}

            err = str((result.get('error') or {}).get('message', '')).lower()
            if 'already exists' in err or response.status_code == 409:
                ui_error(f"A project named '{name}' already exists. Use 'trigger' "
                         "with its --project-id, or pick another --project-name.")
                return None
            if not response.ok:
                reason = (result.get('error') or {}).get('message') or response.text[:300]
                ui_error(f"Could not create project (HTTP {response.status_code}): {reason}")
                return None

            data = result.get('data') or {}
            project_id = (result.get('id') or result.get('projectId')
                          or result.get('projectID') or data.get('id')
                          or data.get('projectId'))
            if not project_id:
                ui_error(f"Project created but no ID found in response: {result}")
                return None
            self.project_id = project_id
            ui_ok(f"Project created  (ID: {project_id})")
            return project_id
        except requests.exceptions.RequestException as e:
            ui_error(f"Network error while creating project: {e}")
            return None

    # ------------------------------------------------------------------ #
    # Step 2: Upload files                                               #
    # ------------------------------------------------------------------ #
    def upload_files(self, file_paths: List[str]) -> bool:
        if not self.project_id:
            ui_error("No project_id set. Create a project first.")
            return False

        missing = [p for p in file_paths if not os.path.isfile(p)]
        if missing:
            ui_error(f"These files do not exist: {missing}")
            return False
        bad = [p for p in file_paths
               if os.path.splitext(p)[1].lower() not in ALLOWED_UPLOAD_EXTS]
        if bad:
            ui_error(f"Unsupported file type for k6 projects: {bad}")
            print(f"        Allowed: {' '.join(sorted(ALLOWED_UPLOAD_EXTS))}")
            return False
        if len(file_paths) > MAX_UPLOAD_FILES:
            ui_error(f"At most {MAX_UPLOAD_FILES} files per upload")
            return False

        url = f"{self.base_url_trigger}/logistics/v1.0/project/{self.project_id}/files/upload"
        upload_headers = {k: v for k, v in self.reception_headers.items()
                          if k != 'content-type'}   # requests sets multipart
        open_files = []
        try:
            ui_step(f"Uploading {len(file_paths)} file(s):")
            multipart = []
            for path in file_paths:
                print(f"       - {os.path.basename(path)}")
                fh = open(path, 'rb')
                open_files.append(fh)
                multipart.append(('files', (os.path.basename(path), fh,
                                            'application/octet-stream')))
            response = requests.post(url, headers=upload_headers,
                                     files=multipart, timeout=120)
            self._dbg(f"[DEBUG] {response.status_code} {response.text[:300]}")
            response.raise_for_status()
            ui_ok("Files uploaded")
            return True
        except requests.exceptions.RequestException as e:
            ui_error(f"Error uploading files: {e}")
            if getattr(e, 'response', None) is not None:
                print(f"        {e.response.text[:300]}")
            return False
        finally:
            for fh in open_files:
                fh.close()

    # ------------------------------------------------------------------ #
    # Step 3: Trigger job                                                #
    # ------------------------------------------------------------------ #
    def trigger_job(self, scripts: List[str], vus: int, duration: int,
                    rampup: Optional[int] = None,
                    platform: Optional[str] = None,
                    args: Optional[List[str]] = None,
                    env: Optional[Dict[str, str]] = None,
                    tags: Optional[Dict[str, str]] = None,
                    max_vusers_per_vm: Optional[int] = None,
                    global_timeout: Optional[int] = None,
                    concurrency: int = 1,
                    job_label: Optional[str] = None,
                    extra_artifacts: Optional[List[Dict[str, Any]]] = None
                    ) -> Optional[str]:
        """
        Trigger a k6 job. One `k6` entry is created per script; all run in
        eastus with the same vus/duration/rampup. Returns the job ID.
        """
        if not self.project_id:
            ui_error("No project_id set. Create a project first.")
            return None

        url = f"{self.base_url_trigger}/reception/api/project/{self.project_id}/trigger-job"

        entries = []
        for script in scripts:
            entry: Dict[str, Any] = {
                "script": script,
                "vus": vus,
                "duration": duration,
                "region": K6_REGION,
            }
            if rampup is not None:
                entry["rampup"] = rampup
            if platform:
                entry["platform"] = platform
            if args:
                entry["args"] = list(args)
            if env:
                entry["env"] = dict(env)
            if tags:
                entry["tags"] = dict(tags)
            entries.append(entry)

        payload: Dict[str, Any] = {
            "k6": entries,
            "jobLabel": [job_label] if job_label else [],
            "concurrency": concurrency,
            # The platform adds k6-logs and k6-reports by itself.
            # Only our extra artifacts go here.
            "uploadArtefacts": list(extra_artifacts or []),
        }
        if max_vusers_per_vm is not None:
            payload["max_vusers_per_vm"] = max_vusers_per_vm
        if global_timeout is not None:
            payload["globalTimeout"] = global_timeout

        try:
            ui_step(f"Triggering k6 job ({len(entries)} script(s), {vus} VUs, "
                    f"{duration}s) ...")
            self._dbg(f"[DEBUG] POST {url}")
            self._dbg(f"[DEBUG] Payload: {json.dumps(payload, indent=2)}")
            response = requests.post(url, headers=self.reception_headers,
                                     json=payload, timeout=30)
            self._dbg(f"[DEBUG] {response.status_code} {response.text[:500]}")
            if not response.ok:
                ui_error(f"Trigger rejected (HTTP {response.status_code}): "
                         f"{response.text[:500]}")
                return None
            result = response.json()
            job_id = result.get('jobId') or result.get('jobID')
            if result.get('status') == 'success' and job_id:
                ui_ok(f"Job triggered  (Job ID: {job_id})")
                return job_id
            ui_error(f"Failed to trigger job: {result}")
            return None
        except requests.exceptions.RequestException as e:
            ui_error(f"Error triggering job: {e}")
            return None

    # ------------------------------------------------------------------ #
    # Step 4: Monitor job status                                         #
    # ------------------------------------------------------------------ #
    def check_job_status(self, job_id: str, poll_interval: int = 10,
                         max_wait_time: int = 3600) -> bool:
        url = f"{self.base_url_status}/v2.0/job/{job_id}"
        ui_step(f"Waiting for job to finish (polling every {poll_interval}s) ...")
        start = time.time()
        last_status = None
        while True:
            try:
                response = requests.get(url, headers=self.headers, timeout=30)
                response.raise_for_status()
                result = response.json()
                data = result.get('data', {})
                status = data.get('status')
                elapsed = int(time.time() - start)
                if status != last_status:
                    print(f"       [{elapsed:>4}s] {status}")
                    last_status = status
                if status == 'completed':
                    ui_ok("Job completed")
                    self._display_job_summary(data, result)
                    return True
                if status in ('failed', 'cancelled', 'aborted', 'timeout'):
                    ui_error(f"Job ended with status: {status}")
                    self._display_job_summary(data, result)
                    if data.get('remark'):
                        ui_field("Remark", data.get('remark'))
                    return False
                if elapsed > max_wait_time:
                    ui_error(f"Timeout: job did not complete within {max_wait_time}s")
                    return False
                time.sleep(poll_interval)
            except requests.exceptions.RequestException as e:
                ui_error(f"Error checking job status: {e}")
                return False

    @staticmethod
    def _display_job_summary(data: Dict[str, Any], result: Dict[str, Any]) -> None:
        tc = data.get('taskCount', {})
        print()
        ui_field("Job Number", data.get('jobNumber'))
        ui_field("Tasks", f"{tc.get('completed', 0)} completed / "
                          f"{tc.get('failed', 0)} failed / {tc.get('total', 0)} total")
        ui_field("Exec Time", result.get('executionTime', 'N/A'))

    # ------------------------------------------------------------------ #
    # Step 5: Monitor artifact status                                    #
    # ------------------------------------------------------------------ #
    def check_artifact_status(self, job_id: str, poll_interval: int = 10,
                              max_wait_time: int = 600,
                              expected: Optional[List[str]] = None,
                              grace: int = 120) -> List[str]:
        """
        Wait until all artifacts are completed and return their names.

        Artifacts appear one by one (k6-logs first, k6-reports a bit later),
        so "all listed are completed" is not enough. We also wait until every
        name in `expected` is listed - giving up on missing ones after `grace`
        seconds - and the list is the same on two polls in a row.
        """
        url = f"{self.base_url_status}/v2.0/job/{job_id}/artefacts"
        ui_step(f"Waiting for artifacts (polling every {poll_interval}s) ...")
        expected = set(expected or [])
        start = time.time()
        previous: Optional[List[str]] = None
        while True:
            try:
                response = requests.get(url, headers=self.headers, timeout=30)
                response.raise_for_status()
                artifacts = response.json().get('data', []) or []
                elapsed = int(time.time() - start)
                names = sorted(a.get('name') for a in artifacts if a.get('name'))
                done = artifacts and all(a.get('status') == 'completed' for a in artifacts)
                missing = expected - set(names)
                self._dbg(f"[DEBUG] {elapsed}s {[(a.get('name'), a.get('status')) for a in artifacts]}")
                if done and names == previous and (not missing or elapsed >= grace):
                    ui_ok("Artifacts ready")
                    for a in artifacts:
                        ui_field(a.get('name', 'artifact'), f"{a.get('size') or 0} bytes")
                    if missing:
                        ui_warn(f"Not produced: {', '.join(sorted(missing))}")
                    return names
                previous = names if done else None
                if elapsed > max_wait_time:
                    ui_error(f"Timeout: artifacts not ready within {max_wait_time}s")
                    return names if done else []
                time.sleep(poll_interval)
            except requests.exceptions.RequestException as e:
                ui_error(f"Error checking artifact status: {e}")
                return []

    # ------------------------------------------------------------------ #
    # Step 6: Download artifacts                                         #
    # ------------------------------------------------------------------ #
    def download_artifact(self, job_id: str, artifact_name: str,
                          output_filename: str) -> bool:
        url = f"{self.base_url_status}/v2.0/artefacts/{job_id}/download"
        try:
            ui_step(f"Downloading artifact '{artifact_name}' ...")
            response = requests.get(url, headers=self.headers,
                                    params={"name": artifact_name},
                                    stream=True, timeout=300)
            response.raise_for_status()
            os.makedirs(os.path.dirname(output_filename) or ".", exist_ok=True)
            with open(output_filename, 'wb') as f:
                for chunk in response.iter_content(chunk_size=8192):
                    f.write(chunk)
            ui_ok(f"Downloaded {output_filename} "
                  f"({os.path.getsize(output_filename) / 1024:.1f} KB)")
            return True
        except requests.exceptions.RequestException as e:
            ui_error(f"Error downloading artifact '{artifact_name}': {e}")
            return False


# ---------------------------------------------------------------------- #
# Report helpers                                                         #
# ---------------------------------------------------------------------- #
def extract_zip(zip_path: str, dest_dir: str) -> List[str]:
    """Safely unzip an artifact; return the extracted file paths."""
    files: List[str] = []
    root = os.path.realpath(dest_dir)
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for member in zf.namelist():
                target = os.path.realpath(os.path.join(dest_dir, member))
                if not target.startswith(root + os.sep):
                    continue            # never write outside dest_dir
                zf.extract(member, dest_dir)
                if os.path.isfile(target):
                    files.append(target)
    except zipfile.BadZipFile:
        ui_warn(f"{zip_path} is not a valid zip")
    return files


def print_summary(summary_path: str) -> None:
    """
    Print key numbers from a k6 summary JSON. Handles both formats:
      handleSummary(data)  -> metrics[name].values.{avg,p(95),count,rate,...}
      --summary-export     -> metrics[name].{avg,p(95),count,rate,...}
    """
    try:
        with open(summary_path) as f:
            metrics = json.load(f).get("metrics", {})
    except (OSError, ValueError) as e:
        ui_warn(f"Could not read {summary_path}: {e}")
        return

    def m(name: str, key: str) -> Any:
        node = metrics.get(name) or {}
        return (node.get("values") or node).get(key)

    def ms(v: Any) -> str:
        return f"{v:.1f} ms" if isinstance(v, (int, float)) else "-"

    fail_rate = m("http_req_failed", "rate")
    if fail_rate is None:
        fail_rate = m("http_req_failed", "value")
    checks_pass = m("checks", "passes")
    checks_fail = m("checks", "fails")

    ui_header("k6 Summary")
    ui_field("Requests", f"{m('http_reqs', 'count') or 0} "
                         f"({(m('http_reqs', 'rate') or 0):.2f}/s)")
    ui_field("Failed rate", f"{fail_rate * 100:.2f} %" if fail_rate is not None else "-")
    ui_field("Iterations", m('iterations', 'count') or 0)
    ui_field("Max VUs", m('vus_max', 'max') or m('vus_max', 'value') or "-")
    ui_field("Resp avg", ms(m('http_req_duration', 'avg')))
    ui_field("Resp med", ms(m('http_req_duration', 'med')))
    ui_field("Resp p90", ms(m('http_req_duration', 'p(90)')))
    ui_field("Resp p95", ms(m('http_req_duration', 'p(95)')))
    ui_field("Resp max", ms(m('http_req_duration', 'max')))
    if checks_pass is not None or checks_fail is not None:
        ui_field("Checks", f"{checks_pass or 0} passed / {checks_fail or 0} failed")


# ---------------------------------------------------------------------- #
# CLI                                                                    #
# ---------------------------------------------------------------------- #
def _add_credentials_args(p: argparse.ArgumentParser) -> None:
    p.add_argument('--userName', default=None,
                   help='LambdaTest username (or LAMBDATEST_USERNAME env var)')
    p.add_argument('--accessKey', default=None,
                   help='LambdaTest access key (or LAMBDATEST_ACCESS_KEY env var)')
    p.add_argument('--debug', action='store_true', help='Verbose HTTP output')


def _add_run_args(p: argparse.ArgumentParser) -> None:
    # Load profile (required by the platform)
    p.add_argument('--vus', type=int, required=True,
                   help='Virtual users per script (>= 1)')
    p.add_argument('--duration', type=int, required=True,
                   help='Steady-state duration in seconds (>= 1)')
    p.add_argument('--rampup', type=int, default=None,
                   help='Ramp-up seconds. Omitted -> no ramp (--vus/--duration)')

    # Test inputs
    p.add_argument('--env', nargs='+', default=None, metavar='KEY=VALUE',
                   help='Env vars for the script (read via __ENV.KEY)')
    p.add_argument('--tags', nargs='+', default=None, metavar='KEY=VALUE',
                   help='k6 tags added to every metric (jobId/region reserved)')
    p.add_argument('--k6-args', nargs='+', default=None,
                   help='Extra k6 run args. Load/output flags are rejected; '
                        'e.g. --k6-args=--insecure-skip-tls-verify')

    # Infrastructure
    p.add_argument('--platform', default=None, choices=['azure', 'aws', 'gcp'],
                   help='Optional cloud platform (region is always eastus)')
    p.add_argument('--max-vusers-per-vm', type=int, default=None,
                   help='Max VUs per VM (platform cap 1500). Controls sharding.')
    p.add_argument('--global-timeout', type=int, default=None,
                   help=f'Job timeout in minutes (platform default '
                        f'{DEFAULT_GLOBAL_TIMEOUT_MIN})')
    p.add_argument('--concurrency', type=int, default=1)
    p.add_argument('--job-label', default=None, help='Optional dashboard label')

    # Artifacts / output
    p.add_argument('--extra-artifact', action='append', default=None,
                   metavar='NAME=GLOB[,GLOB]',
                   help='Extra artifact to collect from the node, e.g. '
                        '--extra-artifact "results=out/*.json,out/*.csv". '
                        'Repeatable. k6-logs and k6-reports are always produced.')
    p.add_argument('--no-report-artifact', action='store_true',
                   help='Do not collect the default "k6-report" artifact '
                        '(k6-report-* files written by handleSummary in the script)')
    p.add_argument('--output', default=None,
                   help='Output prefix for downloaded zips, e.g. results/k6run '
                        '(default: results/<job-id>)')
    p.add_argument('--no-download', action='store_true',
                   help='Skip artifact download')
    p.add_argument('--job-poll-interval', type=int, default=10)
    p.add_argument('--artifact-poll-interval', type=int, default=10)


def _resolve_credentials(args) -> tuple:
    username = args.userName or os.environ.get('LAMBDATEST_USERNAME')
    api_key = args.accessKey or os.environ.get('LAMBDATEST_ACCESS_KEY')
    if not username or not api_key:
        ui_error("Credentials required: --userName/--accessKey or "
                 "LAMBDATEST_USERNAME/LAMBDATEST_ACCESS_KEY")
        sys.exit(1)
    return username, api_key


def _parse_extra_artifacts(items: Optional[List[str]]) -> List[Dict[str, Any]]:
    out = []
    for item in items or []:
        if "=" not in item:
            raise ValueError(f"--extra-artifact '{item}' must be NAME=GLOB[,GLOB]")
        name, globs = item.split("=", 1)
        if name.strip() in PLATFORM_ARTIFACTS:
            raise ValueError(f"artifact name '{name.strip()}' is reserved")
        out.append({"name": name.strip(),
                    "path": [g.strip() for g in globs.split(",") if g.strip()]})
    return out


def _run_test(api: HyperExecuteK6API, args, scripts: List[str]) -> None:
    try:
        env = _parse_kv(args.env, "env")
        tags = _parse_kv(args.tags, "tag")
        extra_artifacts = _parse_extra_artifacts(args.extra_artifact)
        if not args.no_report_artifact:
            extra_artifacts.insert(0, dict(DEFAULT_REPORT_ARTIFACT))
    except ValueError as e:
        ui_error(str(e))
        sys.exit(1)
    k6_args = args.k6_args or []

    problems = validate_k6_inputs(scripts, args.vus, args.duration, args.rampup,
                                  args.global_timeout, k6_args, env, tags)
    if problems:
        ui_error("Fix these before triggering:")
        for p in problems:
            print(f"        - {p}")
        sys.exit(1)

    job_id = api.trigger_job(
        scripts=scripts, vus=args.vus, duration=args.duration, rampup=args.rampup,
        platform=args.platform, args=k6_args, env=env, tags=tags,
        max_vusers_per_vm=args.max_vusers_per_vm,
        global_timeout=args.global_timeout, concurrency=args.concurrency,
        job_label=args.job_label, extra_artifacts=extra_artifacts,
    )
    if not job_id:
        sys.exit(1)
    dashboard = f"https://hyperexecute.lambdatest.com/hyperexecute/jobs/{job_id}"
    ui_field("Dashboard", dashboard)

    job_ok = api.check_job_status(job_id, poll_interval=args.job_poll_interval)
    # Even a failed job (e.g. thresholds crossed) usually has reports - try anyway.
    names = api.check_artifact_status(
        job_id, poll_interval=args.artifact_poll_interval,
        expected=list(PLATFORM_ARTIFACTS) + [a["name"] for a in extra_artifacts])

    if args.no_download:
        ui_step("Skipping artifact download (--no-download)")
    elif names:
        prefix = args.output or os.path.join("results", job_id)
        if prefix.endswith('.zip'):
            prefix = prefix[:-4]
        summary = html = None
        # Download every artifact the job produced (k6-logs, k6-reports,
        # k6-report and any --extra-artifact). Platform reports win.
        for name in names:
            zip_path = f"{prefix}_{name}.zip"
            if not api.download_artifact(job_id, name, zip_path):
                continue
            for path in extract_zip(zip_path, f"{prefix}_{name}"):
                base = os.path.basename(path)
                # Keep the best-ranked file (earlier in the tuple wins)
                if base in SUMMARY_FILES and (
                        not summary or SUMMARY_FILES.index(base)
                        < SUMMARY_FILES.index(os.path.basename(summary))):
                    summary = path
                elif base in HTML_REPORTS and (
                        not html or HTML_REPORTS.index(base)
                        < HTML_REPORTS.index(os.path.basename(html))):
                    html = path
        if summary:
            print_summary(summary)
            ui_field("Summary JSON", summary)
        else:
            ui_warn("No summary JSON found; k6-run.log in k6-logs still has "
                    "the text summary.")
        if html:
            ui_field("HTML report", html)
        else:
            ui_warn("No HTML report found (see handleSummary in k6_sample_test.js)")

    ui_header("Done")
    ui_field("Job ID", job_id)
    ui_field("Project ID", api.project_id)
    ui_field("Dashboard", dashboard)
    print("=" * _WIDTH)
    if not job_ok:
        sys.exit(1)


def cmd_create(args) -> None:
    username, api_key = _resolve_credentials(args)
    scripts = [f for f in args.files if f.lower().endswith(SCRIPT_EXTS)]
    script_name = os.path.basename(scripts[0]) if scripts else '<script.js>'

    ui_header("HyperExecute k6  ·  Create Project + Upload Files")
    ui_field("User", username)
    ui_field("Project", f"{args.project_name}  ({K6_PROJECT_TYPE})")
    ui_field("Files", ", ".join(os.path.basename(f) for f in args.files))
    print("-" * _WIDTH)

    api = HyperExecuteK6API(username, api_key, debug=args.debug)
    pid = api.create_project(args.project_name)
    if not pid:
        sys.exit(1)
    if not api.upload_files(args.files):
        sys.exit(1)

    hashes = "#" * _WIDTH
    print("\n" + hashes)
    print("#  PROJECT CREATED  -  copy your Project ID below")
    print("#" + "-" * (_WIDTH - 1))
    print(pid)
    print("#" + "-" * (_WIDTH - 1))
    print("#  python3 hyperexecute_k6_automation.py trigger \\")
    print(f"#    --project-id {pid} --script {script_name} \\")
    print("#    --vus 10 --duration 120 --rampup 30 \\")
    print("#    --env BASE_URL=https://example.com --job-label \"k6-sample\"")
    print(hashes)

    if args.run:
        _run_test(api, args, [os.path.basename(s) for s in scripts])


def cmd_upload(args) -> None:
    """Upload (or re-upload) files to an existing project."""
    username, api_key = _resolve_credentials(args)
    api = HyperExecuteK6API(username, api_key, args.project_id, debug=args.debug)
    if not api.upload_files(args.files):
        sys.exit(1)


def cmd_trigger(args) -> None:
    username, api_key = _resolve_credentials(args)
    project_id = args.project_id or os.environ.get('HYPEREXECUTE_PROJECT_ID')
    if not project_id:
        ui_error("Project ID required: --project-id or HYPEREXECUTE_PROJECT_ID")
        sys.exit(1)

    ui_header("HyperExecute k6  ·  Trigger Test Run")
    ui_field("User", username)
    ui_field("Project ID", project_id)
    ui_field("Script(s)", ", ".join(args.script))
    ui_field("Load", f"{args.vus} VUs, rampup "
                     f"{args.rampup if args.rampup is not None else 0}s, "
                     f"duration {args.duration}s")
    ui_field("Region", K6_REGION + (f" ({args.platform})" if args.platform else ""))
    ui_field("Timeout", f"{args.global_timeout or DEFAULT_GLOBAL_TIMEOUT_MIN} min")
    ui_field("Job Label", args.job_label or "(none)")
    print("-" * _WIDTH)

    api = HyperExecuteK6API(username, api_key, project_id, debug=args.debug)
    _run_test(api, args, args.script)


def main():
    parser = argparse.ArgumentParser(
        description="Automate HyperExecute k6 runs: 'create' (project + upload), "
                    "'upload' (re-upload files) and 'trigger' (run, wait, "
                    "download reports).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:

  export LAMBDATEST_USERNAME=myuser
  export LAMBDATEST_ACCESS_KEY=mykey

  # 1) Create a k6 project and upload the script (+ data files). Prints the ID.
  python3 hyperexecute_k6_automation.py create \\
      --project-name "k6-api-load" --files k6_sample_test.js users.csv

  # 1b) Same, and run immediately
  python3 hyperexecute_k6_automation.py create --run \\
      --project-name "k6-api-load" --files k6_sample_test.js \\
      --vus 10 --duration 120 --rampup 30

  # 2) Run on an existing project
  python3 hyperexecute_k6_automation.py trigger \\
      --project-id <ID> --script k6_sample_test.js \\
      --vus 50 --duration 300 --rampup 60 \\
      --env BASE_URL=https://quickpizza.grafana.com --tags team=qa \\
      --max-vusers-per-vm 500 --global-timeout 30 --job-label k6-nightly \\
      --output results/k6_nightly

  # Re-upload a changed script to the same project
  python3 hyperexecute_k6_automation.py upload --project-id <ID> \\
      --files k6_sample_test.js
""")
    sub = parser.add_subparsers(dest='command', required=True)

    create_p = sub.add_parser('create', help='Create k6 project + upload files')
    create_p.add_argument('--project-name', required=True)
    create_p.add_argument('--files', nargs='+', required=True,
                          help='k6 script(s) (.js/.ts) + data/module files')
    create_p.add_argument('--run', action='store_true',
                          help='Trigger a run right after upload (needs --vus/--duration)')
    _add_credentials_args(create_p)
    # Run args are optional for create; required only with --run
    run_grp = create_p.add_argument_group('run options (with --run)')
    _add_run_args(run_grp)
    for action in run_grp._group_actions:
        action.required = False
    create_p.set_defaults(func=cmd_create)

    upload_p = sub.add_parser('upload', help='Upload files to an existing project')
    upload_p.add_argument('--project-id', required=True)
    upload_p.add_argument('--files', nargs='+', required=True)
    _add_credentials_args(upload_p)
    upload_p.set_defaults(func=cmd_upload)

    trigger_p = sub.add_parser('trigger', help='Run a k6 test on an existing project')
    trigger_p.add_argument('--project-id', default=None,
                           help='Project ID (or HYPEREXECUTE_PROJECT_ID env var)')
    trigger_p.add_argument('--script', nargs='+', required=True,
                           help='Uploaded script name(s). One k6 entry per script.')
    _add_credentials_args(trigger_p)
    _add_run_args(trigger_p)
    trigger_p.set_defaults(func=cmd_trigger)

    args = parser.parse_args()
    if args.command == 'create' and args.run and (args.vus is None or args.duration is None):
        parser.error("create --run needs --vus and --duration")
    args.func(args)


if __name__ == "__main__":
    main()
