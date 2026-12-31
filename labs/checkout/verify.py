"""Check both sides of the gate in an isolated drill namespace."""
import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import urlencode

from .bootstrap import TRANSIENT


class TransientReadError(RuntimeError):
    """A read failed before the verifier could evaluate the observation."""


def is_local_namespace(name):
    return re.fullmatch(r"checkout-drill-[0-9a-f]{10}", name) is not None


def namespace():
    return os.environ.get("DRILL_NAMESPACE", "checkout-drill")


def kubectl(*args):
    context = os.environ["DRILL_CONTEXT"]
    ns = namespace()
    isolated = re.fullmatch(r"kind-checkout-drill-[0-9a-f]{10}", context) and ns == "checkout-drill"
    local = context == "kind-gitops-lab" and is_local_namespace(ns)
    if not (isolated or local) or not os.environ.get("KUBECONFIG"):
        raise RuntimeError("Expected an isolated drill context and namespace")
    cmd = ["kubectl", "--context", context, "-n", ns, "--request-timeout=10s", *args]
    try:
        return subprocess.check_output(cmd, text=True, stderr=subprocess.PIPE, timeout=20)
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or "").strip()
        if args[0] == "get" and TRANSIENT.search(detail):
            raise TransientReadError(detail) from error
        if detail:
            print(detail, file=sys.stderr)
        raise
    except subprocess.TimeoutExpired as error:
        if args[0] == "get":
            raise TransientReadError("kubectl get exceeded 20s") from error
        raise


def get(kind):
    return json.loads(kubectl("get", kind, "-o", "json"))


def wait(description, check, timeout=150):
    print(f"Waiting for {description}", flush=True)
    deadline = time.monotonic() + timeout
    retries = 0
    while time.monotonic() < deadline:
        try:
            value = check()
        except TransientReadError as error:
            # Recheck the entire observation, including the stable selector.
            # Never replay a patch or restart the polling deadline.
            delay = 2 ** (retries + 1)
            if retries >= 2 or time.monotonic() + delay >= deadline:
                raise
            retries += 1
            print(f"{description}: {error}. Retrying read {retries}/2 in {delay}s.",
                  file=sys.stderr, flush=True)
            time.sleep(delay)
            continue
        if value:
            return value
        time.sleep(2)
    raise TimeoutError(description)


def probe_code(revision, code):
    query = 'probe_http_status_code{job="checkout",revision="' + revision + '"}'
    url = f"/api/v1/namespaces/{namespace()}/services/prometheus:http/proxy/api/v1/query?"
    response = json.loads(kubectl("get", "--raw", url + urlencode({"query": query})))
    values = response["data"]["result"]
    return bool(values) and all(float(s["value"][1]) == code for s in values)


def stable(expected=None):
    status = get("rollout/demo-api").get("status", {})
    revision = status.get("stableRS")
    if not revision or status.get("availableReplicas", 0) < 2:
        return None
    if expected is None:
        if status.get("phase") != "Healthy" or status.get("currentPodHash") != revision:
            return None
    elif revision != expected or not status.get("abort"):
        return None
    selector = get("service/demo-api")["spec"]["selector"]
    if selector.get("rollouts-pod-template-hash") != revision:
        return None
    if not probe_code(revision, 200):
        return None
    # Exercise the stable Service as well as the individual discovered Pods.
    url = f"/api/v1/namespaces/{namespace()}/services/demo-api:http/proxy/checkout"
    return revision if kubectl("get", "--raw", url).strip() == "checkout" else None


def analysis_for(revision):
    for run in get("analysisruns")["items"]:
        args = {a["name"]: a.get("value") for a in run["spec"].get("args", [])}
        if args.get("revision") == revision:
            return run
    return None


def check_evidence(run, expected_phase, expected_values):
    status = run.get("status", {})
    if status.get("phase") in (None, "", "Pending", "Running"):
        return False
    if status["phase"] != expected_phase:
        raise RuntimeError(f"Unexpected analysis outcome {status}")
    metric, = status["metricResults"]
    # A missing series (-1) or provider error is NOT proof of a 503.
    values = [json.loads(m["value"]) for m in metric["measurements"]]
    if (metric["name"] != "checkout-success" or values != expected_values
            or any(m["phase"] != expected_phase for m in metric["measurements"])):
        raise RuntimeError(f"Unexpected evidence {metric}")
    return True


def release(label, fixture, code, phase, values):
    patch = [
        {"op": "replace", "path": "/spec/template/metadata/labels/release", "value": label},
        {"op": "replace", "path": "/spec/template/spec/containers/0/volumeMounts/0/subPath",
         "value": fixture},
    ]
    kubectl("patch", "rollout/demo-api", "--type=json", "-p", json.dumps(patch))

    def ready_candidate():
        pods = get("pods")["items"]
        for pod in pods:
            labels = pod["metadata"]["labels"]
            if labels.get("release") != label:
                continue
            if any(c["type"] == "Ready" and c["status"] == "True"
                   for c in pod.get("status", {}).get("conditions", [])):
                return labels["rollouts-pod-template-hash"]

    revision = wait(f"{label} Pod to pass readiness", ready_candidate)
    wait(f"Prometheus to observe HTTP {code} on {revision}", lambda: probe_code(revision, code))
    wait(f"{phase} analysis for {revision}",
         lambda: check_evidence(analysis_for(revision) or {}, phase, values))
    print(f"{label} {revision} | Ready | /checkout {code} | {phase} {values}", flush=True)
    return revision


def main():
    first = wait("healthy baseline", stable)
    bad = release("regression", "broken.conf", 503, "Failed", [[0]])
    wait("abort with baseline still serving", lambda: stable(first))
    fix = release("fixed", "ok.conf", 200, "Successful", [[1], [1], [1]])
    wait("fixed revision to become stable", lambda: stable() == fix)
    if len({first, bad, fix}) != 3:
        raise RuntimeError("Expected three different revisions")
    report = f"""## Checkout canary drill

| Revision | Pod | Checkout | Analysis | Stable after decision |
| --- | --- | --- | --- | --- |
| Baseline `{first}` | Ready | 200 | Initial deployment | `{first}` |
| Regression `{bad}` | Ready | 503 | Failed (0) | `{first}` |
| Fix `{fix}` | Ready | 200 | Successful (1, 1, 1) | `{fix}` |
"""
    print(report)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as file:
            file.write(report)


if __name__ == "__main__":
    main()
