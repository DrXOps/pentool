#!/usr/bin/env bash
# ml-gpu-guard.sh — preflight guard before ANY ML training/eval run in WSL.
#
# Why: on 2026-12-18 an auto-resumed classifier run ate the host RAM and the
# DSH harness crashed. This script refuses to start training when the box
# cannot afford it, and prints what to do instead.
#
# Usage:
#   bash pentool/scripts/ml-gpu-guard.sh          # preflight check, exit 0 = ok
#   bash pentool/scripts/ml-gpu-guard.sh --run -- <train command...>
#
# Rules enforced here (defence in depth, on top of the WSL memory cap):
#   1. no second trainer on the same out-dir;
#   2. at least MIN_FREE_MB host RAM free;
#   3. the trainer's own cgroup/memory ceiling is applied via ulimit -v when available;
#   4. every training process runs under `nice` so the host harness wins the CPU.
set -uo pipefail

MIN_FREE_MB="${MIN_FREE_MB:-4000}"
PROJECT_DIR="${PROJECT_DIR:-/mnt/c/Users/DocX/Projects/pentool}"

log()  { printf '[ml-guard] %s\n' "$*"; }
fail() { printf '[ml-guard] FAIL: %s\n' "$*" >&2; exit 1; }

# 1. host free RAM as seen from WSL (/proc/meminfo is the VM's view; the host
#    number is what crashed the harness, so prefer the VM limit check too).
if [[ -r /proc/meminfo ]]; then
  mem_total_kb=$(awk '/^MemTotal:/ {print $2}' /proc/meminfo)
  mem_avail_kb=$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo)
  mem_total_mb=$((mem_total_kb / 1024))
  mem_avail_mb=$((mem_avail_kb / 1024))
  log "WSL mem total=${mem_total_mb}MB available=${mem_avail_mb}MB"
  if (( mem_avail_mb < MIN_FREE_MB )); then
    fail "not enough WSL RAM: ${mem_avail_mb}MB < ${MIN_FREE_MB}MB. Stop other stands/trainers, or lower MIN_FREE_MB."
  fi
else
  log "WARN: /proc/meminfo unavailable, skipping RAM check"
fi

# 2. no competing trainer
running=$(pgrep -fa 'train_classifier\.py' || true)
if [[ -n "$running" ]]; then
  printf '%s\n' "$running"
  fail "a trainer is already running — refuse to start another (single GPU)."
fi

# 3. make sure the VRAM is actually free (nvidia-smi if present)
if command -v nvidia-smi >/dev/null 2>&1; then
  used=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits 2>/dev/null | head -1 || true)
  if [[ -n "${used:-}" ]]; then
    log "GPU memory used: ${used}MB"
    if (( used > 1024 )); then
      fail "GPU already holds ${used}MB — another process is using it."
    fi
  fi
fi

# 4. actual launch mode: --run -- <cmd...>
if [[ "${1:-}" == "--run" ]]; then
  shift
  [[ "${1:-}" == "--" ]] && shift
  (( $# > 0 )) || fail "--run requires a command after --"
  cd "$PROJECT_DIR" || fail "project dir missing: $PROJECT_DIR"
  log "starting under nice: $*"
  # ulimit -v caps address space for the trainer process tree (8519680 KB = 8 GB)
  ( ulimit -v "${ML_ULIMIT_V_KB:-8519680}" 2>/dev/null || true
    exec nice -n 10 "$@" )
  exit $?
fi

log "preflight OK — safe to start training (single GPU, RAM ok)"
