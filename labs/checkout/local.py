"""Run the drill in a new namespace on the existing local kind gitops-lab."""
import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile

from . import cache, verify

CLUSTER = "gitops-lab"
CONTEXT = f"kind-{CLUSTER}"


def kube(*args, data=None, timeout=30):
    return subprocess.check_output(
        ["kubectl", "--context", CONTEXT, f"--request-timeout={timeout}s", *args],
        input=data, text=True, timeout=timeout + 10,
    )


def preflight():
    kube("get", "--raw=/readyz")
    kube("get", "node", f"{CLUSTER}-control-plane", "-o", "name")
    kube("get", "crd", "rollouts.argoproj.io", "analysistemplates.argoproj.io",
         "analysisruns.argoproj.io", "-o", "name")
    kube("-n", "argo-rollouts", "rollout", "status", "deployment/argo-rollouts",
         "--timeout=60s", timeout=75)


def render(namespace):
    # The namespace also appears inside prometheus.yml, the RoleBinding and Argo's URL.
    manifest = subprocess.check_output(["kubectl", "kustomize", "labs/checkout"], text=True)
    for reference in ("[checkout-drill]", "namespace: checkout-drill", "prometheus.checkout-drill.svc"):
        if reference not in manifest:
            raise RuntimeError(f"Missing namespace reference in the drill overlay: {reference}")
    return manifest.replace("checkout-drill", namespace)


def cleanup(namespace, uid):
    if not verify.is_local_namespace(namespace) or not uid:
        raise RuntimeError("Cannot establish ownership of the temporary namespace")
    # Kubernetes must reject deletion if the name now belongs to another namespace.
    options = {"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": {"uid": uid}}
    print(f"Removing temporary namespace {namespace} (UID {uid})", flush=True)
    kube("delete", f"--raw=/api/v1/namespaces/{namespace}", "-f", "-", data=json.dumps(options))
    kube("wait", "--for=delete", f"namespace/{namespace}", "--timeout=120s", timeout=140)


def run(cached=False):
    print(f"Checking existing {CONTEXT} and Argo Rollouts", flush=True)
    preflight()
    namespace = "checkout-drill-" + secrets.token_hex(5)
    manifest = render(namespace)
    if cached:
        manifest = cache.prepare(manifest)
    print(f"Creating temporary namespace {namespace}", flush=True)
    # A name collision must stop the run before the cleanup block.
    uid = kube("create", "namespace", namespace, "-o", "jsonpath={.metadata.uid}").strip()
    if not uid:
        raise RuntimeError(f"Missing UID for {namespace}")
    try:
        os.environ.update(DRILL_CONTEXT=CONTEXT, DRILL_NAMESPACE=namespace)
        print(kube("-n", namespace, "create", "-f", "-", data=manifest, timeout=90), flush=True)
        print(kube("-n", namespace, "rollout", "status", "deployment/checkout-observer",
                   "--timeout=240s", timeout=260), flush=True)
        verify.main()
    except (Exception, KeyboardInterrupt):
        for kind in ("pods,rollouts,analysisruns", "events"):
            try:
                print(kube("-n", namespace, "get", kind, timeout=10), file=sys.stderr)
            except subprocess.SubprocessError:
                print(f"Could not retrieve {kind} for {namespace}", file=sys.stderr)
        raise
    finally:
        cleanup(namespace, uid)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cached", action="store_true", help="Stage monitoring images from host Docker")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / "config"
        with config.open("xb") as output:
            subprocess.run(["kind", "get", "kubeconfig", "--name", CLUSTER],
                           stdout=output, check=True, timeout=30)
        os.environ["KUBECONFIG"] = str(config)
        run(cached=args.cached)


if __name__ == "__main__":
    main()
