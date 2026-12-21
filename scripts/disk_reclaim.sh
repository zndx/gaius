#!/usr/bin/env bash
# One reclaim of the root disk: Nix store GC and the uv download cache.
# Airflow schedules the repeat (gaius_disk_reclaim). The commands run on
# this host. A pod cannot see /nix or the user uv cache.
set -euo pipefail

nix_gc=""
for c in \
  /nix/var/nix/profiles/default/bin/nix-collect-garbage \
  "$(command -v nix-collect-garbage || true)"
do
  if [ -n "$c" ] && [ -x "$c" ]; then
    nix_gc="$c"
    break
  fi
done
if [ -z "$nix_gc" ]; then
  echo "ERROR: nix-collect-garbage not found" >&2
  exit 1
fi
# sudo's PATH does not include the Nix profile. Pass the absolute binary.
if sudo -n true >/dev/null 2>&1; then
  sudo -n "$nix_gc" -d
else
  "$nix_gc" -d
fi

uv_bin=""
for c in \
  "${UV:-}" \
  "$HOME/.local/bin/uv" \
  "$(dirname "$0")/../.devenv/profile/bin/uv"
do
  if [ -n "$c" ] && [ -x "$c" ]; then
    uv_bin="$c"
    break
  fi
done
if [ -z "$uv_bin" ]; then
  uv_bin="$(command -v uv || true)"
fi
if [ -z "$uv_bin" ]; then
  echo "ERROR: uv not on PATH" >&2
  exit 1
fi
"$uv_bin" cache clean
echo "disk reclaim ok"
df -h / | awk 'NR==2 {print}'
