#!/usr/bin/env bash
# scripts/processes/metaflow-port-forwards.sh — Metaflow Port Forwards
# Creates port-forwards bound to 0.0.0.0 for external access from laptops.
# Tilt's port-forwards only bind to localhost.
# Launched by devenv process-compose; see devenv.nix processes.metaflow-port-forwards
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$SCRIPT_DIR/../lib/process-helpers.sh"

check_disabled DISABLE_METAFLOW "Metaflow"

banner "METAFLOW PORT FORWARDS - External Access"

# Always set from $HOME — env.KUBECONFIG can't be set in Nix daemon mode
export KUBECONFIG="$HOME/.config/kube/rke2.yaml"

# Signals owns ns/metaflow, including the NodePort. This script only
# forwards the UI. It does not patch Services and it does not remediate
# a crash loop — that is `just metaflow-platform` in the Signals repo.
NS=(-n metaflow)
echo "Waiting for Metaflow pods to be ready..."
MAX_WAIT=300
WAITED=0
while true; do
  if kubectl "${NS[@]}" get pods -l app.kubernetes.io/name=metaflow-service \
       --no-headers 2>/dev/null | grep -q '1/1'; then
    break
  fi
  WAITED=$((WAITED + 5))
  if [ $WAITED -ge $MAX_WAIT ]; then
    echo "ERROR: Metaflow pods not ready in ns/metaflow after ${MAX_WAIT}s"
    echo "  Signals remediates this. In ~/local/src/wxs/signals: just metaflow-platform"
    echo "  Check: kubectl -n metaflow get pods,svc"
    exit 1
  fi
  echo "  Waiting for metaflow-service pod... (${WAITED}s)"
  sleep 5
done
echo "  metaflow-service pod running"

kubectl "${NS[@]}" wait --for=condition=ready pod -l app.kubernetes.io/name=metaflow-ui-static --timeout=120s 2>/dev/null || true
echo "  metaflow-service ready (NodePort :30180 is Signals-owned)"

echo ""
echo "Starting UI port-forwards on 0.0.0.0 for browser access..."
echo "  Metaflow UI:        http://0.0.0.0:3000"
echo "  Metaflow UI API:    http://0.0.0.0:8083"
echo ""

# Run UI port-forwards in parallel, restarting on failure
while true; do
  kubectl "${NS[@]}" port-forward --address 0.0.0.0 svc/metaflow-ui-static 3000:3000 &
  PF1=$!
  kubectl "${NS[@]}" port-forward --address 0.0.0.0 svc/metaflow-ui 8083:8083 &
  PF2=$!

  # Wait for any to exit
  wait -n $PF1 $PF2 2>/dev/null || true
  echo "UI port-forward exited, restarting in 5s..."
  kill $PF1 $PF2 2>/dev/null || true
  sleep 5
done
