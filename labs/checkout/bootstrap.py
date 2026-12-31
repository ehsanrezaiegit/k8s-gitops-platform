"""Install the pinned Argo bundle in small, retryable stages."""
import os
from pathlib import Path
import re
import subprocess
import sys
import time

TRANSIENT = re.compile(
    r"etcdserver: (request timed out|leader changed|no leader)|"
    r"connection (lost|refused|reset)|was refused|handshake timeout|i/o timeout|"
    r"context deadline exceeded|\bEOF\b|ServiceUnavailable|TooManyRequests",
    re.IGNORECASE,
)


def api_ready(kube, required=3):
    deadline = time.monotonic() + 120
    consecutive = 0
    while time.monotonic() < deadline:
        probe = subprocess.run(kube + ["--request-timeout=5s", "get", "--raw=/readyz"],
                               stdout=subprocess.DEVNULL)
        consecutive = consecutive + 1 if probe.returncode == 0 else 0
        if consecutive >= required:
            return
        time.sleep(4)
    raise SystemExit("API server did not sustain readiness within 120s")


def apply(kube, manifest, *options):
    """Retry only declarative setup writes. Never retry a canary decision."""
    cmd = kube + ["--request-timeout=45s", "apply", "--server-side", *options, "-f", "-"]
    for attempt in range(1, 4):
        result = subprocess.run(cmd, text=True, input=manifest, stderr=subprocess.PIPE)
        if result.stderr:
            print(result.stderr, file=sys.stderr, end="")
        if result.returncode == 0:
            return
        if attempt == 3 or not TRANSIENT.search(result.stderr):
            raise SystemExit(result.returncode)
        print(f"Transient API failure. Waiting for readiness before attempt {attempt + 1}/3.",
              flush=True)
        time.sleep(5 * attempt)
        api_ready(kube)


def split_bundle(bundle):
    # The checksum-pinned release uses top-level document separators.
    # Preserve the original YAML, including indented schema examples.
    crds, rest = [], []
    for doc in re.split(r"^---[ \t]*$", bundle, flags=re.MULTILINE):
        if doc.strip():
            target = crds if re.search(r"^kind: CustomResourceDefinition$", doc, re.M) else rest
            target.append(doc)
    if len(crds) != 4 or not rest:
        raise SystemExit("Unexpected Argo release layout")
    return crds, "\n---\n".join(rest)


def main():
    context = os.environ["DRILL_CONTEXT"]
    if not re.fullmatch(r"kind-checkout-drill-[0-9a-f]{10}", context) or not os.getenv("KUBECONFIG"):
        raise SystemExit("Run via make drill with an isolated kubeconfig")
    kube = ["kubectl", "--context", context]
    crds, controller = split_bundle(Path(sys.argv[1]).read_text(encoding="utf-8"))
    print("Waiting for three consecutive successful API readiness checks", flush=True)
    api_ready(kube)
    for name in ("argo-rollouts", "checkout-drill"):
        apply(kube, f"apiVersion: v1\nkind: Namespace\nmetadata:\n  name: {name}\n")
    for number, crd in enumerate(crds, start=1):
        print(f"Installing Argo CRD {number}/{len(crds)}", flush=True)
        apply(kube, crd)
        api_ready(kube, required=2)
    apply(kube, controller, "-n", "argo-rollouts")


if __name__ == "__main__":
    main()
