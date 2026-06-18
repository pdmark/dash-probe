#!/usr/bin/env zsh
# qligent_auto_continue.sh
# Waits for qligent_old_files.py scan to finish, then runs:
#   Step 3 — prep workspace
#   Step 4 — list stations
#   Step 6 — full deletion via qligent_run_all.sh

PYTHON=/Users/mrperkins/qligent_venv/bin/python3
DELETE_SCRIPT=/Users/mrperkins/qligent_delete.py
RUN_ALL=/Users/mrperkins/qligent_run_all.sh
SCAN_LOG=~/qligent_scan_2026-06-16.log
SCAN_PID=9895
LOG=~/qligent_auto_continue.log

exec > >(tee -a "$LOG") 2>&1

echo "======================================================"
echo "  qligent_auto_continue.sh started $(date -u)"
echo "  Waiting for scan PID $SCAN_PID to finish ..."
echo "======================================================"

# ── Step 2: Wait for scan ──────────────────────────────────────────────────────
while kill -0 $SCAN_PID 2>/dev/null; do
  # Print latest scan progress line every 5 minutes
  sleep 300
  echo "[$(date -u +%H:%Mz)] Scan still running — $(tail -1 $SCAN_LOG)"
done

echo ""
echo "======================================================"
echo "  Scan complete — $(date -u)"
echo "  Last scan log line: $(tail -1 $SCAN_LOG)"
echo "======================================================"

# Verify the CSV was actually written
if [[ ! -f ~/qligent_old_files.csv ]]; then
  echo "[ERROR] qligent_old_files.csv not found — scan may have failed. Aborting."
  echo "  Check: $SCAN_LOG"
  exit 1
fi
CSV_SIZE=$(du -sh ~/qligent_old_files.csv | cut -f1)
echo "  CSV size: $CSV_SIZE"

# ── Step 3: Prep workspace ─────────────────────────────────────────────────────
echo ""
echo "======================================================"
echo "  Step 3 — Prepping workspace $(date -u)"
echo "======================================================"
rm -rf ~/qligent_delete_workspace/
$PYTHON $DELETE_SCRIPT --prep-only
if [[ $? -ne 0 ]]; then
  echo "[ERROR] Prep step failed. Aborting."
  exit 1
fi

# ── Step 4: List stations ──────────────────────────────────────────────────────
echo ""
echo "======================================================"
echo "  Step 4 — Station list $(date -u)"
echo "======================================================"
$PYTHON $DELETE_SCRIPT --list

# ── Step 6: Full deletion ──────────────────────────────────────────────────────
echo ""
echo "======================================================"
echo "  Step 6 — Starting full deletion $(date -u)"
echo "  (logs also saved to ~/qligent_run_*.log)"
echo "======================================================"
$RUN_ALL

echo ""
echo "======================================================"
echo "  All steps complete — $(date -u)"
echo "  Run Step 7 to verify: python3 qligent_delete.py --list"
echo "======================================================"
