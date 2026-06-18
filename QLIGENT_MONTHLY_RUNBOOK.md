# Qligent Wasabi Bucket — Monthly Cleanup Runbook

Deletes all files older than 2 years from the `qligent` bucket on Wasabi (us-east-2).
Run once a month. Each run takes ~2-4 days depending on how many new files have aged past 2 years.

---

## Prerequisites

- Mac with AWS credentials for the `wasabi` profile (`~/.aws/config`)
- Scripts located in `~/`:
  - `qligent_old_files.py` — bucket scanner (generates CSV)
  - `qligent_delete.py` — station-by-station deletion engine
  - `qligent_run_all.sh` — automated batch runner
  - `qligent_s3_prep.py` — **direct S3 prep (no CSV required)** ← preferred

---

## Step 1 — Refresh the Python environment

Run this once at the start of each month (if the venv was cleaned up):

```bash
python3 -m venv ~/qligent_venv
~/qligent_venv/bin/pip install boto3 --quiet
```

---

## Quick path (no CSV scan)

Skips Steps 1–5. Queries S3 directly, builds workspace, and starts deletion in one command.
Runtime: ~3–4 hours total.

```bash
~/qligent_venv/bin/python3 ~/qligent_s3_prep.py --delete | tee ~/qligent_run_$(date +%Y-%m).log
```

**Use this when:** the monthly scan is inconvenient, the CSV was lost, or you want a faster start.

---

## Step 2 — Scan the bucket

Scans all stations and writes files older than 2 years to a CSV.
Runtime: ~2–3 hours.

```bash
~/qligent_venv/bin/python3 ~/qligent_old_files.py
```

Output: `~/qligent_old_files.csv` (~14 GB, 76M+ rows last run)

---

## Step 3 — Prep the workspace

Splits the CSV into per-station key files. One-time per scan run (~5 min).
**Always run this after a fresh scan — it resets the workspace.**

```bash
rm -rf ~/qligent_delete_workspace/
~/qligent_venv/bin/python3 ~/qligent_delete.py --prep-only
```

---

## Step 4 — Review what will be deleted

```bash
~/qligent_venv/bin/python3 ~/qligent_delete.py --list
```

---

## Step 5 — (Optional) Dry-run a station

Pick any station to preview before committing:

```bash
~/qligent_venv/bin/python3 ~/qligent_delete.py --dry-run --station KBAK
```

---

## Step 6 — Run the full deletion

Processes all stations sequentially, unattended. Leave running overnight or over several days.

```bash
~/qligent_run_all.sh
```

**Notes:**
- Uses 8 parallel workers with shuffled keys (random-order deletion avoids Wasabi throttling)
- Progress is saved — safe to Ctrl+C and resume by re-running the same command
- All output is printed to the terminal; use `| tee ~/qligent_run.log` to also save a log

To log output:
```bash
~/qligent_run_all.sh | tee ~/qligent_run_$(date +%Y-%m).log
```

---

## Step 7 — Verify and report

After the script prints `All stations complete!`:

```bash
# Check final status
~/qligent_venv/bin/python3 ~/qligent_delete.py --list | tail -3

# Generate final report
~/qligent_venv/bin/python3 - << 'EOF'
import json
from pathlib import Path
from datetime import datetime, timezone

progress = json.loads((Path.home() / "qligent_delete_workspace/progress.json").read_text())
meta     = json.loads((Path.home() / "qligent_delete_workspace/meta.json").read_text())
meta_low = {k.lower(): v for k, v in meta.items()}

def human(b):
    for u in ("B","KB","MB","GB","TB","PB"):
        if b < 1024: return f"{b:.2f} {u}"
        b /= 1024

td = tb = te = err = 0
for k, p in progress.items():
    if p.get("status") != "complete": continue
    m = meta_low.get(k.lower(), {})
    td += p.get("deleted", 0); tb += m.get("bytes", 0)
    te += p.get("elapsed_s", 0); err += p.get("errors", 0)

print(f"Stations  : {len([p for p in progress.values() if p.get('status')=='complete'])}/{len(meta)}")
print(f"Deleted   : {td:,} files")
print(f"Freed     : {human(tb)}")
print(f"Errors    : {err}")
print(f"Runtime   : {te/3600:.1f} hours")
EOF
```

---

## Step 8 — Archive logs and clean up

```bash
tar -czf ~/qligent_cleanup_$(date +%Y-%m).tar.gz \
  -C ~ \
  qligent_delete_workspace/progress.json \
  qligent_delete_workspace/meta.json \
  qligent_delete_workspace/*_deleted.log \
  2>/dev/null

rm ~/qligent_old_files.csv
rm -rf ~/qligent_delete_workspace/
```

---

## Tips

| Situation | Action |
|---|---|
| Script slows to <50 obj/s | Stop, wait a few hours, restart — Wasabi rate limit resets |
| Station interrupted mid-run | Re-run `qligent_run_all.sh` — it resumes automatically |
| Want to delete a single station | `python3 qligent_delete.py --station KBAK --yes` |
| Check a station before deleting | `python3 qligent_delete.py --dry-run --station KBAK` |
| Clean up leftover folder placeholders | `python3 qligent_delete.py --cleanup-only --station KBAK` |

---

## Monthly schedule suggestion

| Day | Task |
|---|---|
| Day 1 morning | Run Quick path OR Step 2 (scan) |
| Day 1–2 | Deletion runs unattended (~3–4 hours via quick path) |
| Day 2–3 | Steps 7–8 (verify, archive, clean up) |

## Run history

| Month | Files Deleted | Storage Freed | Errors | Runtime |
|---|---|---|---|---|
| 2026-06 (Jun 8) | 76,961,648 | 3.64 PB | 0 | 100.9 h |
| 2026-06 (Jun 18) | 2,908,846 | 173.35 TB | 0 | 3.6 h |

**Next scheduled run: 2026-07-02**

---

*Scripts: `qligent_old_files.py`, `qligent_delete.py`, `qligent_run_all.sh`*
*Bucket: `qligent` · Endpoint: `https://s3.us-east-2.wasabisys.com` · Profile: `wasabi`*
