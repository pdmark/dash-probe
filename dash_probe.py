#!/usr/bin/env python3
# Usage:  python3 dash_probe.py <manifest_url>
#         python3 dash_probe.py --batch <streams.txt>
#
# Batch file format (one entry per line, tab or space separated):
#   STATION_NAME  <manifest_url>

import sys
import re
import subprocess
import datetime
import urllib.request
from urllib.parse import urlparse

# ── helpers ──────────────────────────────────────────────────────────────────

def fmt(ts):
    """Convert a Unix timestamp to a readable UTC time string."""
    return datetime.datetime.fromtimestamp(
        ts, datetime.timezone.utc
    ).strftime("%H:%M:%S.%f")[:-3] + "Z"

def now_utc():
    return datetime.datetime.now(datetime.timezone.utc)

def probe(url):
    """
    Fetch a URL with curl and return (http_code, bytes_downloaded, rtt_seconds).
    Uses -o /dev/null to discard the body — we only care about the response code
    and timing, not the segment content itself.
    """
    r = subprocess.run(
        ["curl", "-s", "-o", "/dev/null",
         "-w", "%{http_code} %{size_download} %{time_total}",
         "--max-time", "5", url],
        capture_output=True, text=True,
    )
    parts = r.stdout.strip().split()
    return parts[0], parts[1], parts[2]

def row(label, url, beyond=False):
    """
    Probe a single URL and return a formatted result line.
    beyond=True uses a neutral icon (○) so the result is reported as a
    measurement only — interpretation is left to the reader.
    """
    code, size, rtt = probe(url)
    icon = "✓" if code == "200" else ("○" if beyond else "✗")
    return f"  {label:<28} {icon} {code:<6} {size+' B':<10} {rtt}s"

def g(pattern, src):
    """Return the first regex capture group, or None if no match."""
    m = re.search(pattern, src)
    return m.group(1) if m else None

# ── manifest fetch & parse ────────────────────────────────────────────────────

def fetch_mpd(url):
    """Download the MPD manifest and return it as a string."""
    req = urllib.request.Request(url, headers={"User-Agent": "dash-probe/1.0"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.read().decode()

def adaptation_sets(mpd):
    """Split the MPD into individual AdaptationSet XML blocks."""
    return re.findall(r'<AdaptationSet\b.*?</AdaptationSet>', mpd, re.DOTALL)

def parse_track(block):
    """
    Extract all relevant fields from a single AdaptationSet block.

    Key fields explained:
      timescale  - ticks per second for this track's clock (video=15360, audio=48000)
      pto        - presentationTimeOffset: added to segment $Time$ values to anchor
                   them to the period timeline
      first_t    - $Time$ value of the first segment in the SegmentTimeline
      seg_d      - duration of each segment in ticks
      seg_r      - repeat count; total segments in window = seg_r + 1
      media      - URL template; $Time%09d$ is replaced with the segment timestamp
      init       - initialization segment filename (contains codec/track metadata)
    """
    return dict(
        mime      = g(r'mimeType="([^"]+)"', block),
        lang      = g(r'\blang="([^"]+)"', block),
        base_url  = g(r'<BaseURL>([^<]+)</BaseURL>', block),
        timescale = int(g(r'timescale="(\d+)"', block) or 0),
        pto       = int(g(r'presentationTimeOffset="(\d+)"', block) or 0),
        media     = g(r'\bmedia="([^"]+)"', block),
        init      = g(r'initialization="([^"]+)"', block),
        first_t   = int(g(r'<S t="(\d+)"', block) or 0),
        seg_d     = int(g(r'<S t="\d+" d="(\d+)"', block) or 0),
        seg_r     = int(g(r'<S [^/]*r="(\d+)"', block) or 0),
    )

def parse_mpd(mpd):
    """
    Parse top-level MPD fields and all AdaptationSets.

    Key fields explained:
      utc_val   - the server's current wall-clock time embedded via UTCTiming;
                  players use this to synchronize their clock with the origin
      period_s  - Period start in seconds since Unix epoch (availabilityStartTime
                  is 1970-01-01, so this equals the PT...S value directly)
      spd       - suggestedPresentationDelay: how far behind the live edge a
                  player should buffer before starting playback
      latency   - a server-embedded comment reporting channel encode latency;
                  negative values mean segments are timestamped ahead of the
                  wall clock, which can cause players to request unavailable segments
    """
    publish_time = g(r'publishTime="([^"]+)"', mpd)
    utc_val      = g(r'<UTCTiming[^>]+value="([^"]+)"', mpd)
    latency      = g(r'Channel latencies:\s*([^-][^\n]+?)\s*-*>', mpd)
    period_s     = float(g(r'<Period[^>]+start="PT([0-9.]+)S"', mpd))
    spd          = float(g(r'suggestedPresentationDelay="PT([0-9.]+)S"', mpd) or 3.0)

    tracks = [parse_track(b) for b in adaptation_sets(mpd)]
    video  = next((t for t in tracks if t["mime"] == "video/mp4"), None)
    # Build a dict keyed by language code so audio tracks are easy to iterate
    audio  = {t["lang"]: t for t in tracks if t["mime"] == "audio/mp4"}

    if not video:
        raise ValueError("No video AdaptationSet found in manifest")
    if not audio:
        raise ValueError("No audio AdaptationSets found in manifest")

    return dict(
        publish_time = publish_time,
        utc_val      = utc_val,
        latency      = latency.strip() if latency else "N/A",
        period_s     = period_s,
        spd          = spd,
        video        = video,
        audio        = audio,
    )

def seg_url(base_origin, base_path, tpl, t):
    """
    Build a fully qualified segment URL by substituting the $Time%09d$ template
    token with the zero-padded segment timestamp.
    """
    return f"{base_origin}{base_path}{tpl.replace('$Time%09d$', f'{t:09d}')}"

def init_url(base_origin, base_path, init_tpl):
    """Build a fully qualified init segment URL."""
    return f"{base_origin}{base_path}{init_tpl}"

# ── main ──────────────────────────────────────────────────────────────────────

def batch_run(filepath):
    """
    Read a file of STATION_NAME <url> pairs and run the full probe on each.
    Lines beginning with # are treated as comments and skipped.
    Prints a compact summary table across all streams after all probes complete.
    """
    entries = []
    try:
        with open(filepath) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                # Split on the first whitespace — station name may not contain spaces
                parts = line.split(None, 1)
                if len(parts) != 2:
                    print(f"  Skipping malformed line: {line}")
                    continue
                entries.append((parts[0], parts[1]))
    except FileNotFoundError:
        print(f"✗ File not found: {filepath}")
        sys.exit(1)

    if not entries:
        print("✗ No valid entries found in batch file.")
        sys.exit(1)

    summary = []   # collect (station, utc_val, latency, overall_status) per stream

    for station, url in entries:
        print(f"\n{'═'*62}")
        print(f"  {station}")
        run(url, station_label=station)

    print(f"\n{'═'*62}")
    print(f"  Batch complete — {len(entries)} streams checked")
    print(f"{'═'*62}\n")


def run(manifest_url, station_label=None):
    # Derive the scheme+host so segment URLs can be built from relative BaseURL paths
    parsed      = urlparse(manifest_url)
    base_origin = f"{parsed.scheme}://{parsed.netloc}"

    if not station_label:
        print(f"\nDASH Stream Health Probe")
        print(f"{'─'*62}")
    print(f"  URL : {manifest_url}")

    # Step 1: fetch the manifest. Timestamps must be used immediately — at
    # sub-second segment durations the rolling on-disk window expires quickly.
    try:
        mpd = fetch_mpd(manifest_url)
    except Exception as e:
        print(f"\n  ✗ Failed to fetch manifest: {e}")
        if not station_label:
            sys.exit(1)
        return

    fetch_ts = now_utc().strftime("%H:%M:%S.%f")[:-3] + "Z"

    # Step 2: parse manifest fields and track metadata
    try:
        p = parse_mpd(mpd)
    except Exception as e:
        print(f"\n  ✗ Failed to parse manifest: {e}")
        if not station_label:
            sys.exit(1)
        return

    v        = p["video"]
    utc_unix = datetime.datetime.fromisoformat(p["utc_val"]).timestamp()

    # Step 3: compute live edge timing
    # live_edge  = server clock - suggestedPresentationDelay
    #              This is the wall-clock time a player targets for playback.
    # v_last     = $Time$ value of the final segment listed in the manifest.
    # last_end   = wall-clock time when that final segment finishes playing.
    #              If last_end > UTCTiming the packager is running ahead of the
    #              clock (negative latency), which can cause player stalls.
    # n_live     = index of the segment that covers the live edge timestamp.
    # live_t     = $Time$ value for that segment, used to build the probe URL.
    live_edge = utc_unix - p["spd"]
    v_last    = v["first_t"] + v["seg_r"] * v["seg_d"]
    last_end  = (v_last - v["pto"]) / v["timescale"] + p["period_s"] + v["seg_d"] / v["timescale"]
    n_live    = int(((live_edge - p["period_s"]) * v["timescale"] + v["pto"] - v["first_t"]) / v["seg_d"])
    live_t    = v["first_t"] + n_live * v["seg_d"]

    print(f"\n  Manifest fetched   {fetch_ts}")
    print(f"  publishTime        {p['publish_time']}")
    print(f"  UTCTiming          {p['utc_val']}")
    print(f"  Channel latency    {p['latency']}")
    print(f"  Period start       {fmt(p['period_s'])}")
    print(f"  Live edge          {fmt(live_edge)}  (segment n={n_live} of {v['seg_r']})")
    print(f"  Last seg ends      {fmt(last_end)}  ({(last_end - utc_unix)*1000:+.0f}ms vs UTCTiming)")
    print(f"  Audio tracks       {', '.join(p['audio'].keys())}")

    # Step 4: build probe list
    # Probes cover: live edge, one segment ahead, last segment in manifest,
    # one segment beyond the manifest (tests whether origin is running ahead),
    # and init segments for all tracks.
    # Separate beyond-MPD URL so it gets neutral labeling
    beyond_url = seg_url(base_origin, v["base_url"], v["media"], v_last + v["seg_d"])

    probes = [
        ("Video  live edge",          seg_url(base_origin, v["base_url"], v["media"], live_t),        False),
        ("Video  live edge+1",        seg_url(base_origin, v["base_url"], v["media"], live_t + v["seg_d"]), False),
        ("Video  last in MPD",        seg_url(base_origin, v["base_url"], v["media"], v_last),         False),
        ("Video  forward buffer",     beyond_url,                                                      True),
        ("Init   video",              init_url(base_origin, v["base_url"], v["init"]),                 False),
    ]
    for lang, a in p["audio"].items():
        probes.append((f"Audio  {lang} first", seg_url(base_origin, a["base_url"], a["media"], a["first_t"]), False))
        probes.append((f"Init   audio {lang}", init_url(base_origin, a["base_url"], a["init"]),              False))

    # Step 5: probe all segments immediately while timestamps are still fresh
    print(f"\n  {'Probe':<28} {'Status':<8} {'Bytes':<10} RTT")
    print(f"  {'─'*58}")

    all_ok = True
    for label, url, beyond in probes:
        line = row(label, url, beyond=beyond)
        print(line)
        # Beyond-MPD not available is expected in some cases — don't mark stream degraded for it
        if "✗" in line and not beyond:
            all_ok = False

    print(f"\n  Probes completed   {now_utc().strftime('%H:%M:%S.%f')[:-3]}Z")
    print(f"  Overall status     {'✓ HEALTHY' if all_ok else '✗ NEEDS ATTENTION'}")
    if not station_label:
        print(f"{'─'*62}\n")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--batch":
        batch_run(sys.argv[2])
    elif len(sys.argv) == 2:
        run(sys.argv[1])
    else:
        print("Usage: python3 dash_probe.py <manifest_url>")
        print("       python3 dash_probe.py --batch <streams.txt>")
        sys.exit(1)
