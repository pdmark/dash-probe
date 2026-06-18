#!/usr/bin/env python3
"""
qligent_s3_prep.py
------------------
Builds the deletion workspace directly from S3 — no CSV required.
For each station with files older than 2 years, writes a keys_STATION.txt
file and updates meta.json, then optionally launches qligent_run_all.sh.

Usage:
    python3 qligent_s3_prep.py              # prep only
    python3 qligent_s3_prep.py --delete     # prep then start batch deletion
    python3 qligent_s3_prep.py --station KBAK  # single station only
"""

import argparse
import boto3
import json
import os
import subprocess
import sys
import threading
import time
import urllib3
from botocore.config import Config
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path

urllib3.disable_warnings()

# ── config ────────────────────────────────────────────────────────────────────
BUCKET       = "qligent"
ENDPOINT     = "https://s3.us-east-2.wasabisys.com"
PROFILE      = "wasabi"
CUTOFF_DAYS  = 730
CUTOFF       = datetime.now(timezone.utc) - timedelta(days=CUTOFF_DAYS)
WORKSPACE    = Path.home() / "qligent_delete_workspace"
WORKERS      = 12   # parallel station scanners
RUN_ALL      = Path.home() / "qligent_run_all.sh"

# ── shared stats ──────────────────────────────────────────────────────────────
_lock          = threading.Lock()
_stations_done = 0
_stations_skip = 0
_total_keys    = 0
_total_bytes   = 0
_start         = time.monotonic()


def make_client():
    session = boto3.Session(profile_name=PROFILE)
    return session.client(
        "s3", endpoint_url=ENDPOINT, verify=False,
        config=Config(retries={"max_attempts": 6, "mode": "adaptive"},
                      max_pool_connections=16),
    )


def human(b):
    for u in ("B", "KB", "MB", "GB", "TB", "PB"):
        if b < 1024:
            return f"{b:.2f} {u}"
        b /= 1024


def get_all_prefixes(client) -> list[str]:
    resp = client.list_objects_v2(Bucket=BUCKET, Delimiter="/", MaxKeys=1000)
    return [p["Prefix"] for p in resp.get("CommonPrefixes", [])]


def prep_station(prefix: str) -> tuple[str, int, int]:
    """Query S3 for one station, write key file. Returns (station, count, bytes)."""
    global _stations_done, _stations_skip, _total_keys, _total_bytes

    station   = prefix.split(".")[0]
    keys_file = WORKSPACE / f"keys_{station}.txt"
    client    = make_client()
    paginator = client.get_paginator("list_objects_v2")
    keys      = []
    nbytes    = 0

    try:
        for page in paginator.paginate(Bucket=BUCKET, Prefix=prefix):
            for obj in page.get("Contents", []):
                if obj["Size"] > 0 and obj["LastModified"] < CUTOFF:
                    keys.append(obj["Key"])
                    nbytes += obj["Size"]
    except Exception as exc:
        print(f"\n  [WARN] {station}: {exc}", file=sys.stderr)
        return station, 0, 0

    with _lock:
        if keys:
            keys_file.write_text("\n".join(keys) + "\n")
            _stations_done += 1
            _total_keys    += len(keys)
            _total_bytes   += nbytes
        else:
            _stations_skip += 1

    return station, len(keys), nbytes


def progress_loop(total: int, done_event: threading.Event):
    while not done_event.wait(timeout=15):
        elapsed = time.monotonic() - _start
        rate    = _stations_done / elapsed if elapsed else 0
        eta     = ((total - _stations_done - _stations_skip) / rate / 60) if rate else 0
        print(
            f"\r  {_stations_done + _stations_skip:>3}/{total} stations  "
            f"keys={_total_keys:>9,}  "
            f"{human(_total_bytes):>10}  "
            f"ETA {eta:.0f}m",
            end="", flush=True,
        )


def main():
    global CUTOFF, CUTOFF_DAYS
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--delete",  action="store_true",
                        help="After prep, automatically start batch deletion")
    parser.add_argument("--station", metavar="CALLSIGN",
                        help="Prep a single station only")
    parser.add_argument("--days",    type=int, default=CUTOFF_DAYS,
                        help=f"Cutoff age in days (default: {CUTOFF_DAYS})")
    args = parser.parse_args()

    CUTOFF_DAYS = args.days
    CUTOFF = datetime.now(timezone.utc) - timedelta(days=CUTOFF_DAYS)

    WORKSPACE.mkdir(exist_ok=True)
    client = make_client()

    if args.station:
        prefixes = [f"{args.station}.MediaRecorder/"]
    else:
        prefixes = get_all_prefixes(client)

    print("=" * 68)
    print(f"  qligent_s3_prep.py")
    print(f"  Bucket   : {BUCKET}")
    print(f"  Cutoff   : {CUTOFF.strftime('%Y-%m-%d')}  (files older than {CUTOFF_DAYS} days)")
    print(f"  Stations : {len(prefixes)}")
    print(f"  Workers  : {WORKERS}")
    print(f"  Workspace: {WORKSPACE}")
    print("=" * 68)

    done_event = threading.Event()
    threading.Thread(target=progress_loop, args=(len(prefixes), done_event),
                     daemon=True).start()

    meta      = {}
    results   = []

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(prep_station, p): p for p in prefixes}
        for fut in as_completed(futures):
            station, count, nbytes = fut.result()
            if count > 0:
                meta[station] = {"count": count, "bytes": nbytes}
                results.append((nbytes, station, count))

    done_event.set()
    elapsed = time.monotonic() - _start

    # Write meta.json
    (WORKSPACE / "meta.json").write_text(json.dumps(meta, indent=2))

    # Preserve existing progress so already-done stations are skipped
    progress_file = WORKSPACE / "progress.json"
    if not progress_file.exists():
        progress_file.write_text("{}")

    results.sort(reverse=True)

    print(f"\n\n{'=' * 68}")
    print(f"  Prep complete — {elapsed/60:.1f} min")
    print(f"  Stations with old files : {len(results)}")
    print(f"  Stations already clean  : {_stations_skip}")
    print(f"  Total keys to delete    : {_total_keys:,}")
    print(f"  Total size              : {human(_total_bytes)}")
    print(f"{'=' * 68}")

    print(f"\n{'Station':<28} {'Files':>10} {'Size':>14}")
    print("-" * 55)
    for nbytes, station, count in results[:20]:
        print(f"  {station:<26} {count:>10,} {human(nbytes):>14}")
    if len(results) > 20:
        print(f"  ... and {len(results) - 20} more stations")
    print("-" * 55)

    if args.delete:
        print(f"\nStarting batch deletion via {RUN_ALL} ...\n")
        os.execv("/usr/bin/env", ["/usr/bin/env", "zsh", str(RUN_ALL)])
    else:
        print(f"\nWorkspace ready. To start deletion run:")
        print(f"  {RUN_ALL}")


if __name__ == "__main__":
    main()
