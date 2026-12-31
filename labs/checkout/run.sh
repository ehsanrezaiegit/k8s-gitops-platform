#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
for tool in kind docker kubectl python3 curl sha256sum; do
  command -v "$tool" >/dev/null || { echo "Missing dependency: $tool" >&2; exit 1; }
done
docker info >/dev/null
tmp=$(mktemp -d)
cluster="checkout-drill-$(python3 -c 'import secrets; print(secrets.token_hex(5))')"
export KUBECONFIG="$tmp/config"
export DRILL_CONTEXT="kind-$cluster"
created=false

cleanup() {
  result=$?
  set +e
  if [[ "$created" == true ]]; then
    if [[ "$result" != 0 ]]; then
      kubectl --context "$DRILL_CONTEXT" -n checkout-drill get pods,svc,rs,rollouts,analysisruns -o wide
      kubectl --context "$DRILL_CONTEXT" -n checkout-drill get analysisruns -o yaml
      kubectl --context "$DRILL_CONTEXT" -n checkout-drill logs deployment/checkout-observer -c prometheus --tail=40
      kubectl --context "$DRILL_CONTEXT" -n checkout-drill get events --sort-by=.lastTimestamp | tail -25
      kubectl --context "$DRILL_CONTEXT" -n argo-rollouts logs deployment/argo-rollouts --tail=30
    fi
    kind delete cluster --name "$cluster" --kubeconfig "$KUBECONFIG" || result=1
  fi
  rm -rf -- "$tmp"
  exit "$result"
}
trap cleanup EXIT
curl -fsSL --retry 3 --max-time 90 https://github.com/argoproj/argo-rollouts/releases/download/v1.9.0/install.yaml -o "$tmp/argo.yaml"
echo "6d23b368a668065958124c5670d7c94d8656034fe1b48f6af73b7aecaceea674  $tmp/argo.yaml" | sha256sum --check
kind create cluster --config kind-single.yaml --name "$cluster" --kubeconfig "$KUBECONFIG" --wait 120s
created=true
[[ "$(kubectl config current-context)" == "$DRILL_CONTEXT" ]]
kubectl create namespace argo-rollouts
kubectl -n argo-rollouts apply --server-side -f "$tmp/argo.yaml"
kubectl wait --for=condition=Established crd/rollouts.argoproj.io crd/analysistemplates.argoproj.io --timeout=90s
kubectl -n argo-rollouts rollout status deployment/argo-rollouts --timeout=180s
kubectl create namespace checkout-drill
kubectl -n checkout-drill apply -k labs/checkout
kubectl -n checkout-drill rollout status deployment/checkout-observer --timeout=180s
python3 labs/checkout/verify.py
