#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
for tool in kind docker kubectl python3 curl sha256sum timeout; do
  command -v "$tool" >/dev/null || { echo "Missing dependency: $tool" >&2; exit 1; }
done
docker info >/dev/null
tmp=$(mktemp -d)
cluster="checkout-drill-$(python3 -c 'import secrets; print(secrets.token_hex(5))')"
export KUBECONFIG="$tmp/config"
export DRILL_CONTEXT="kind-$cluster"
export DRILL_NAMESPACE=checkout-drill
created=false
stage=download

diagnostics() {
  local node="$cluster-control-plane"
  local -a inspect=(timeout 12s kubectl --context "$DRILL_CONTEXT" --request-timeout=5s)
  echo "Drill failed during $stage. Temporary node diagnostics follow."
  # These snapshots also work when the Kubernetes API is unreachable.
  timeout 8s docker stats --no-stream --format 'CPU {{.CPUPerc}} memory {{.MemUsage}} block I/O {{.BlockIO}}' "$node"
  timeout 8s docker exec "$node" sh -c '
    grep -E "MemAvailable|SwapFree" /proc/meminfo
    df -h /var/lib/etcd
    for f in /sys/fs/cgroup/memory.events /proc/pressure/cpu /proc/pressure/memory /proc/pressure/io; do
      if test -r "$f"; then echo "$f"; cat "$f"; fi
    done
    crictl ps -a --name "^(etcd|kube-apiserver)$" | head -10
  '
  "${inspect[@]}" get --raw='/readyz?verbose'
  "${inspect[@]}" -n kube-system get pods -o wide
  if [[ "$stage" == bootstrap ]]; then
    "${inspect[@]}" -n argo-rollouts get pods,events
  else
    "${inspect[@]}" -n checkout-drill get pods,svc,rs,rollouts,analysisruns -o wide
    "${inspect[@]}" -n checkout-drill get analysisruns -o yaml
    "${inspect[@]}" -n checkout-drill logs deployment/checkout-observer -c prometheus --tail=40
    "${inspect[@]}" -n checkout-drill get events --sort-by=.lastTimestamp | tail -25
    "${inspect[@]}" -n argo-rollouts logs deployment/argo-rollouts --tail=30
  fi
}

cleanup() {
  result=$?
  set +e
  if [[ "$created" == true ]]; then
    if [[ "$result" != 0 ]]; then diagnostics; fi
    kind delete cluster --name "$cluster" --kubeconfig "$KUBECONFIG" || result=1
  fi
  rm -rf -- "$tmp"
  exit "$result"
}
trap cleanup EXIT
curl -fsSL --retry 3 --max-time 90 https://github.com/argoproj/argo-rollouts/releases/download/v1.9.0/install.yaml -o "$tmp/argo.yaml"
echo "6d23b368a668065958124c5670d7c94d8656034fe1b48f6af73b7aecaceea674  $tmp/argo.yaml" | sha256sum --check
stage=bootstrap
kind create cluster --config kind-single.yaml --name "$cluster" --kubeconfig "$KUBECONFIG" --wait 300s
created=true
[[ "$(kubectl config current-context)" == "$DRILL_CONTEXT" ]]
python3 labs/checkout/bootstrap.py "$tmp/argo.yaml"
kubectl wait --for=condition=Established crd/rollouts.argoproj.io crd/analysistemplates.argoproj.io --timeout=90s
kubectl -n argo-rollouts rollout status deployment/argo-rollouts --timeout=300s
stage=monitoring
kubectl -n checkout-drill apply -k labs/checkout
kubectl -n checkout-drill rollout status deployment/checkout-observer --timeout=300s
stage=verification
python3 -B -m labs.checkout.verify
