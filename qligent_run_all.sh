#!/usr/bin/env zsh
# qligent_run_all.sh
# Runs all remaining pending stations sequentially, unattended.
# Picks up where it left off — already-completed stations are skipped.
# Usage: ./qligent_run_all.sh [--days N]
#        nohup ./qligent_run_all.sh &   (logs auto-saved to ~/qligent_run_YYYY-MM-DD.log)

PYTHON=/Users/mrperkins/qligent_venv/bin/python3
SCRIPT=/Users/mrperkins/qligent_delete.py
DAYS_ARG=""     # e.g. "--days 730"  — pass through to qligent_delete.py
LOG_FILE=~/qligent_run_$(date +%Y-%m-%d).log

# Parse optional --days argument
for arg in "$@"; do
  if [[ "$arg" == --days=* ]]; then
    DAYS_ARG="--days ${arg#--days=}"
  elif [[ "$arg" == "--days" ]]; then
    shift
    DAYS_ARG="--days $1"
  fi
done

# Auto-tee all output (stdout + stderr) to a dated log file
exec > >(tee -a "$LOG_FILE") 2>&1

echo "===== qligent_run_all.sh started $(date -u) ====="
echo "  Log  : $LOG_FILE"
echo "  Args : ${DAYS_ARG:-'(default: --days 730)'}"

SESSION_STATIONS=0
SESSION_START=$(date +%s)

while true; do
  # Get next pending station (largest first)
  STATION=$($PYTHON -c "
import json
from pathlib import Path

p = Path.home() / 'qligent_delete_workspace/progress.json'
progress  = json.loads(p.read_text()) if p.exists() else {}
meta      = json.loads((Path.home() / 'qligent_delete_workspace/meta.json').read_text())
done_lower = {k.lower() for k, v in progress.items() if v.get('status') == 'complete'}

stations = [s for s, m in sorted(meta.items(), key=lambda x: -x[1]['bytes'])
            if s.lower() not in done_lower]
print(stations[0] if stations else '')
")

  if [[ -z "$STATION" ]]; then
    ELAPSED=$(( $(date +%s) - SESSION_START ))
    echo ""
    echo "===== All stations complete! $(date -u) ====="
    echo "  Stations this session : $SESSION_STATIONS"
    echo "  Session elapsed       : $(( ELAPSED / 3600 ))h $(( (ELAPSED % 3600) / 60 ))m"
    break
  fi

  echo ""
  echo "----- Starting $STATION  $(date -u) -----"
  $PYTHON $SCRIPT --station "$STATION" --yes $DAYS_ARG
  STATUS=$?
  SESSION_STATIONS=$(( SESSION_STATIONS + 1 ))

  if [[ $STATUS -ne 0 ]]; then
    echo "[WARN] $STATION exited with code $STATUS — continuing to next station"
  fi
done
