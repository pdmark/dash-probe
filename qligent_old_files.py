#!/usr/bin/env python3
"""
qligent_old_files.py
--------------------
Lists all files in the Wasabi 'qligent' bucket whose LastModified date is
older than 2 years and writes them to a CSV file.

Strategy
--------
1. Discovery phase: quickly enumerate all unique 4-letter station call signs
   (e.g. KBAK, WJLA) by sampling the first key under each 2-char prefix.
2. Scan phase: one worker thread per call sign, each paging through its
   station's files independently.
3. Writer thread: a dedicated Queue-based thread handles all CSV writes so
   worker threads never touch the file directly.

Output: qligent_old_files.csv  (Key, SizeBytes, LastModified, StorageClass)

Usage
-----
    # Full scan (discovery + scan)
    python3 qligent_old_files.py

    # Benchmark a single prefix
    python3 qligent_old_files.py --benchmark KBAK

    # Run in the background with logging
    nohup python3 qligent_old_files.py > qligent_scan.log 2>&1 &
"""

import argparse
import boto3
import csv
import queue
import string
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone

import urllib3
from botocore.config import Config

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# ── configuration ─────────────────────────────────────────────────────────────
BUCKET       = "qligent"
ENDPOINT     = "https://s3.us-east-2.wasabisys.com"
PROFILE      = "wasabi"
OUTPUT_FILE  = "qligent_old_files.csv"
VERIFY_SSL   = False
CUTOFF_DAYS  = 730                                                 # default: 2 years
CUTOFF       = datetime.now(timezone.utc) - timedelta(days=CUTOFF_DAYS)
MAX_WORKERS  = 8      # concurrent station workers
TOTAL_KNOWN  = 224_869_950

# 2-char prefixes used during discovery to find all 4-letter call signs
_2CHAR = (
    ["K" + c for c in string.ascii_uppercase]
    + ["W" + c for c in string.ascii_uppercase]
)

# Sentinel to signal the writer thread to stop
_STOP = object()

# ── shared stats ──────────────────────────────────────────────────────────────
_stats_lock = threading.Lock()
_scanned    = 0
_found      = 0
_errors     = 0
_done       = threading.Event()
_start      = time.monotonic()


def _make_client():
    session = boto3.Session(profile_name=PROFILE)
    return session.client(
        "s3",
        endpoint_url=ENDPOINT,
        verify=VERIFY_SSL,
        config=Config(
            retries={"max_attempts": 6, "mode": "adaptive"},
            max_pool_connections=10,
        ),
    )


# ── discovery ─────────────────────────────────────────────────────────────────

def discover_callsigns() -> list[str]:
    """
    Sample the first key under each 2-char prefix to collect all unique
    4-letter station call signs present in the bucket.
    """
    print("Discovering station call signs ...", flush=True)
    client     = _make_client()
    callsigns  = set()

    for prefix in _2CHAR:
        try:
            resp = client.list_objects_v2(Bucket=BUCKET, Prefix=prefix, MaxKeys=1)
            for obj in resp.get("Contents", []):
                # Key format: KBAK.MediaRecorder/... → take first 4 chars
                cs = obj["Key"][:4].upper()
                if cs.isalpha():
                    callsigns.add(cs)
        except Exception as exc:
            print(f"  [WARN] discovery prefix '{prefix}': {exc}", file=sys.stderr)

    # Now enumerate ALL call signs under each discovered prefix more thoroughly
    # by listing with delimiter to get common prefixes
    full_callsigns = set()
    for prefix in _2CHAR:
        try:
            resp = client.list_objects_v2(
                Bucket=BUCKET, Prefix=prefix, Delimiter=".", MaxKeys=1000
            )
            for cp in resp.get("CommonPrefixes", []):
                # CommonPrefix looks like "KBAK."
                cs = cp["Prefix"].rstrip(".")[:4].upper()
                if len(cs) == 4 and cs.isalpha():
                    full_callsigns.add(cs)
        except Exception as exc:
            print(f"  [WARN] discovery prefix '{prefix}': {exc}", file=sys.stderr)

    result = sorted(full_callsigns | callsigns)
    print(f"Found {len(result)} stations: {', '.join(result[:10])}"
          f"{' ...' if len(result) > 10 else ''}")
    return result


# ── writer thread ─────────────────────────────────────────────────────────────

def _writer_thread(q: queue.Queue, filepath: str):
    """
    Dedicated thread that reads rows from the queue and writes to CSV.
    Stops when it receives the _STOP sentinel.
    """
    with open(filepath, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["Key", "SizeBytes", "LastModified", "StorageClass"])
        while True:
            item = q.get()
            if item is _STOP:
                break
            writer.writerows(item)
            fh.flush()


# ── scanner ───────────────────────────────────────────────────────────────────

def scan_callsign(callsign: str, q: queue.Queue) -> tuple[int, int]:
    """Page through all objects for one station, enqueue old-file rows."""
    global _scanned, _found, _errors
    client        = _make_client()
    paginator     = client.get_paginator("list_objects_v2")
    local_scanned = 0
    local_found   = 0
    buffer        = []

    try:
        for page in paginator.paginate(Bucket=BUCKET, Prefix=callsign):
            for obj in page.get("Contents", []):
                local_scanned += 1
                if obj["LastModified"] < CUTOFF:
                    local_found += 1
                    buffer.append([
                        obj["Key"],
                        obj["Size"],
                        obj["LastModified"].strftime("%Y-%m-%dT%H:%M:%SZ"),
                        obj.get("StorageClass", "STANDARD"),
                    ])
            if len(buffer) >= 500:
                q.put(buffer)
                buffer = []
    except Exception as exc:
        with _stats_lock:
            _errors += 1
        print(f"\n[WARN] {callsign}: {exc}", file=sys.stderr)
    finally:
        if buffer:
            q.put(buffer)
        with _stats_lock:
            _scanned += local_scanned
            _found   += local_found

    return local_scanned, local_found


# ── progress ──────────────────────────────────────────────────────────────────

def _progress_loop():
    while not _done.wait(timeout=10):
        elapsed = time.monotonic() - _start
        rate    = _scanned / elapsed if elapsed else 0
        pct     = _scanned / TOTAL_KNOWN * 100
        eta_h   = ((TOTAL_KNOWN - _scanned) / rate / 3600) if rate > 0 else 0
        print(
            f"\r  {pct:5.1f}%  "
            f"scanned={_scanned:>13,}  "
            f"old={_found:>9,}  "
            f"{rate:>8,.0f} obj/s  "
            f"ETA {eta_h:.1f}h  "
            f"elapsed {elapsed/3600:.2f}h  "
            f"errors={_errors}",
            end="", flush=True,
        )


# ── benchmark ─────────────────────────────────────────────────────────────────

def benchmark_prefix(prefix: str, max_pages: int = 20):
    client    = _make_client()
    paginator = client.get_paginator("list_objects_v2")
    scanned   = 0
    pages     = 0
    t0        = time.monotonic()

    print(f"Benchmarking prefix='{prefix}' (up to {max_pages} pages × 1,000 objects) ...")
    try:
        for page in paginator.paginate(Bucket=BUCKET, Prefix=prefix,
                                       PaginationConfig={"MaxItems": max_pages * 1000}):
            pages   += 1
            scanned += len(page.get("Contents", []))
            elapsed  = time.monotonic() - t0
            print(f"  page {pages:>3}  objects={scanned:>6,}  "
                  f"elapsed={elapsed:.2f}s  "
                  f"pages/s={pages/elapsed:.2f}  "
                  f"obj/s={scanned/elapsed:,.0f}")
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return

    elapsed     = time.monotonic() - t0
    pages_per_s = pages / elapsed if elapsed else 0
    obj_per_s   = scanned / elapsed if elapsed else 0
    total_pages = TOTAL_KNOWN / 1000
    est_serial_h   = total_pages / pages_per_s / 3600 if pages_per_s else 0
    est_parallel_h = est_serial_h / MAX_WORKERS

    print()
    print("=" * 55)
    print(f"  Pages scanned : {pages:,}  ({scanned:,} objects)")
    print(f"  Elapsed       : {elapsed:.2f}s")
    print(f"  Throughput    : {pages_per_s:.2f} pages/s  ({obj_per_s:,.0f} obj/s)")
    print(f"  Est. serial   : ~{est_serial_h:.1f} h")
    print(f"  Est. parallel : ~{est_parallel_h*60:.0f} min ({MAX_WORKERS} workers)")
    print("=" * 55)


# ── main ──────────────────────────────────────────────────────────────────────

def full_scan():
    callsigns = discover_callsigns()
    if not callsigns:
        print("[ERROR] No call signs found. Check credentials and bucket access.",
              file=sys.stderr)
        sys.exit(1)

    print("=" * 70)
    print(f"  Bucket    : {BUCKET}")
    print(f"  Endpoint  : {ENDPOINT}")
    print(f"  Cutoff    : {CUTOFF.strftime('%Y-%m-%d')}  (files older than this date)")
    print(f"  Stations  : {len(callsigns)}")
    print(f"  Workers   : {MAX_WORKERS}")
    print(f"  Output    : {OUTPUT_FILE}")
    print("=" * 70)

    write_q: queue.Queue = queue.Queue(maxsize=200)
    writer_th = threading.Thread(target=_writer_thread, args=(write_q, OUTPUT_FILE),
                                 daemon=False)
    writer_th.start()

    threading.Thread(target=_progress_loop, daemon=True).start()

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {pool.submit(scan_callsign, cs, write_q): cs for cs in callsigns}
        for fut in as_completed(futures):
            cs = futures[fut]
            try:
                fut.result()
            except Exception as exc:
                print(f"\n[ERROR] {cs}: {exc}", file=sys.stderr)

    write_q.put(_STOP)
    writer_th.join()
    _done.set()

    elapsed = time.monotonic() - _start
    print(f"\n\n{'=' * 70}")
    print(f"  Finished in   : {elapsed/3600:.2f} h  ({elapsed/60:.1f} min)")
    print(f"  Total scanned : {_scanned:,}")
    print(f"  Files > 2 yrs : {_found:,}")
    print(f"  Errors        : {_errors}")
    print(f"  Output saved  : {OUTPUT_FILE}")
    print("=" * 70)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--benchmark", metavar="PREFIX",
                        help="Benchmark a single call sign prefix (e.g. --benchmark KBAK)")
    parser.add_argument("--pages", type=int, default=20,
                        help="Pages to fetch in benchmark mode (default: 20)")
    parser.add_argument("--days", type=int, default=730,
                        help="Delete files older than this many days (default: 730 = 2 years)")
    args = parser.parse_args()

    global CUTOFF, CUTOFF_DAYS
    CUTOFF_DAYS = args.days
    CUTOFF = datetime.now(timezone.utc) - timedelta(days=CUTOFF_DAYS)

    if args.benchmark:
        benchmark_prefix(args.benchmark, max_pages=args.pages)
    else:
        full_scan()


if __name__ == "__main__":
    main()
