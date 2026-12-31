# Kubernetes GitOps platform

**Can a release pass Kubernetes readiness and still break checkout?** This lab deploys a real NGINX canary that answers `200` on `/` and `503` on `/checkout`. Argo Rollouts uses revision-specific Prometheus data to decide whether it can become stable.

[View the first successful run](https://github.com/ehsanrezaiegit/k8s-gitops-platform/actions/runs/53030628783) · [Inspect the gate](labs/checkout/analysis.yaml) · [Browse the drill](labs/checkout/)

## Recorded result

| Revision | Pod | Checkout | Analysis | Stable after decision |
| --- | --- | --- | --- | --- |
| Baseline `6fb779897c` | Ready | 200 | Initial deployment | `6fb779897c` |
| Regression `78bcb7677b` | Ready | 503 | Failed (0) | `6fb779897c` |
| Fix `6548c495d` | Ready | 200 | Successful (1, 1, 1) | `6548c495d` |

These hashes come from [run #1](https://github.com/ehsanrezaiegit/k8s-gitops-platform/actions/runs/53030628783/job/164205874150). Each run discovers its own revisions. The [verifier](labs/checkout/verify.py) checks readiness, the observed HTTP status, the AnalysisRun measurements and the stable revision. It also calls the stable Service directly. An infrastructure error cannot pass as a detected regression.

```mermaid
flowchart TD
    A["New demo-api revision"] --> B["One Ready canary"]
    B --> C["Blackbox Exporter probes /checkout"]
    C --> D["Prometheus records success by Pod template hash"]
    D --> E{"Three passing measurements?"}
    E -->|Yes| F["Promote the candidate"]
    E -->|No| G["Block promotion and retain stable"]
```

## Run it

Use Linux or WSL2 with Docker running, kind, kubectl, Make, Python 3, Bash, curl, timeout and sha256sum. Run this command from the repository root.

```bash
make drill
```

The first run downloads container images and a checksum-verified Argo Rollouts manifest. The runner creates a temporary kubeconfig and a uniquely named single-node kind cluster, then deletes that cluster on exit. It leaves the existing GitOps cluster alone. Use `make test` for offline verifier tests or `make rules` for the Prometheus fixtures with Docker.

### Reuse an existing kind cluster on WSL2

If you already run **gitops-lab** with a healthy cluster-wide Argo Rollouts controller in the `argo-rollouts` namespace, run this from the same directory.

```bash
make drill-local
```

This opt-in path uses `kind get kubeconfig --name gitops-lab` in a temporary directory. It checks the node, API, CRDs and Rollouts controller before creating a random `checkout-drill-<suffix>` namespace. Only the drill workloads, namespaced RBAC, synthetic probes and Prometheus run there. All modes use the same gate and HTTP checks. Existing admission policies still apply.

The runner requests deletion of only its new namespace, with the original namespace UID as an API precondition. A creation conflict stops the run. The controller and cluster stay up. A hard interruption or loss of API connectivity can leave the temporary namespace behind. Review the printed name and UID before any manual cleanup.

CI runs each mode on its own hosted runner. The existing-cluster job compares namespace names and UIDs before and after the drill and checks the controller again. It uses a fresh lab without Argo CD or Kyverno.

### If the kind node times out pulling monitoring images

Use the host Docker cache for a single-node, Linux AMD64 `gitops-lab` with Docker 28+ and containerd 2.x in kind.

```bash
make drill-cached
```

This runs the same tests and existing-cluster drill. Before creating the namespace it checks both observer images with the node runtime. For missing images it checks the host Docker cache by digest. Prometheus still needs Docker Hub or a configured mirror on the first run. Docker exports the AMD64 variant, and the runner imports it into the node's `k8s.io` containerd namespace. A platform manifest digest may differ from the multi-platform index. The runner uses the digest from the import and requires the node runtime to resolve that exact reference.

Only the rendered Prometheus and Blackbox Exporter containers get `imagePullPolicy: Never`. The source manifests, admission policies, registry settings and NGINX image stay unchanged. Image caches persist after namespace cleanup. The host still needs network access for missing images, including the Docker image that runs promtool.

### When Docker Hub times out on Blackbox Exporter

If the pinned Blackbox image is missing, `make drill-cached` obtains the [v0.28.0 Linux AMD64 release](https://github.com/prometheus/blackbox_exporter/releases/download/v0.28.0/blackbox_exporter-0.28.0.linux-amd64.tar.gz) from the upstream GitHub project. It checks the archive against the SHA-256 in [exporter.py](labs/checkout/exporter.py) before building a minimal [scratch image](labs/checkout/Dockerfile.blackbox) locally with networking disabled. The local image has its own digest and contains the official binary, configuration and notices. This HTTP-only drill needs no external CA bundle.

The verified archive is cached under `~/.cache/checkout-drill/`. To use a previously downloaded copy, run

```bash
BLACKBOX_ARCHIVE="$HOME/Downloads/blackbox_exporter-0.28.0.linux-amd64.tar.gz" make drill-cached
```

The same checksum check applies to local files. The temporary namespace is created only after both observer images have been verified in kind.

### Diagnosing startup issues

In isolated mode, the runner allows five minutes for the kind node to become Ready. It then requires three consecutive successful `/readyz` checks before installation. It applies the Argo CRDs individually, checking API readiness between writes. For transient connection or etcd errors, it makes up to three attempts per setup write. These retries never change an AnalysisRun decision.

To keep the diagnostics after the temporary cluster is removed, run in Bash with `set -o pipefail` and `make drill 2>&1 | tee "$HOME/canary-drill.log"`. If setup fails, look for the **first** error and the node diagnostics. Check memory pressure, disk space and control-plane restarts. On resource-constrained systems, check `free -h` and `docker stats --no-stream` before retrying.

### If a verification read times out

A WSL2 run of `make drill-cached` reproduced the three decisions above. On a repeat run, the API proxy timed out querying Prometheus during the baseline check, before any candidate was submitted. For transient `kubectl get` failures the verifier now repeats the entire observation up to twice per polling stage, after 2 and 4 seconds, within the original polling window. It rechecks the stable selector when verifying service continuity. Persistent errors stop the drill. Rollout patches run once, and the verifier never retries an Argo decision or treats a timeout as a measurement.

### How the decision works

- **Isolate the candidate.** The [lab overlay](labs/checkout/drill-patch.yaml) reuses the [demo-api base](apps/demo-api/base/) and passes the latest Pod template hash to an inline analysis. Prometheus discovers ready demo-api Pods only in the drill namespace. Stable responses cannot improve the candidate's score.
- **Check the data.** The [recording rule](labs/checkout/rules.yml) takes a 20-second average of binary HTTP probe results collected every two seconds. It requires at least eight samples, a fresh probe and a working scrape. Missing data returns a sentinel of `-1` at the gate. Multiple results also block promotion.
- **Make a decision.** After a 30-second warm-up, Argo checks every five seconds. Each of three checks must reach 99%. With roughly ten probes per window, even one failed probe matters. These windows overlap. This is a short synthetic release check, distinct from a long-term user-facing availability SLO.
- **Recover.** An abort leaves the old revision stable. The drill submits a third, corrected Pod template and verifies that it becomes stable. In GitOps, correct or revert the desired state in Git. Argo Rollouts does not rewrite the repository.

## GitOps design and boundaries

The [ApplicationSet](platform/argocd/demo-api-appset.yaml) watches `main` and reconciles two Kustomize overlays. Both target namespaces must already exist.

| Application | Namespace | Source |
| --- | --- | --- |
| demo-api-dev | `workloads` | [dev](apps/demo-api/overlays/dev/) |
| demo-api-staging | `workloads-staging` | [staging](apps/demo-api/overlays/staging/) |

The monitoring images and promtool are pinned by digest. The shared workload runs as UID 101 on port 8080 with a digest-pinned image, resource limits and a readiness probe. [Kyverno](platform/policies/kyverno-strict-baseline.yaml) checks Pod admission. The [default-deny policy](platform/policies/workloads-default-deny.yaml) targets `workloads` only and depends on a NetworkPolicy-capable CNI.

The default `make drill` uses a separate cluster with Argo Rollouts, Prometheus and Blackbox Exporter. It does not install Argo CD or Kyverno or change either live overlay. The two replicas model a 50% **replica** split during analysis. Exact HTTP traffic weighting requires a traffic router. Checkout is a controlled HTTP fixture. No customer traffic or real payments are involved.

## Investigate a failed check

| Observation | First place to look |
| --- | --- |
| Ready Pod, HTTP 503, measurement `[0]` | The checkout handler or a dependency. This is the intended failure in the regression step. |
| Measurement `[-1]` | Pod discovery, revision labels, scrape health and sample count |
| AnalysisRun `Error` | Controller access to the Prometheus Service and the PromQL response |
| Correct analysis, unexpected stable revision | Rollout status and the Service's `rollouts-pod-template-hash` selector |
