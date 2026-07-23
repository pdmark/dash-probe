#!/usr/bin/env python3
"""Inspect live DASH timing and probe segments that should be available.

Usage:
    python3 dash_probe.py <manifest_url>
    python3 dash_probe.py --batch <streams.txt>

Batch format:
    STATION NAME    http://example/manifest.mpd
"""

import datetime
import email.utils
import math
import re
import subprocess
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from urllib.parse import urljoin


def fmt(ts):
    """Convert a Unix timestamp to a readable UTC time string."""
    return datetime.datetime.fromtimestamp(
        ts, datetime.timezone.utc
    ).strftime("%H:%M:%S.%f")[:-3] + "Z"


def parse_datetime(value):
    """Parse an ISO-8601 timestamp and require an explicit timezone."""
    if not value:
        raise ValueError("missing date/time")
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    parsed = datetime.datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError(f"timestamp has no timezone: {value}")
    return parsed.timestamp()


def parse_duration(value, default=None):
    """Parse the day/time portion of an ISO-8601 duration."""
    if value is None:
        return default
    if not value.strip():
        return default
    match = re.fullmatch(
        r"P(?:(?P<days>[0-9.]+)D)?"
        r"(?:T(?:(?P<hours>[0-9.]+)H)?"
        r"(?:(?P<minutes>[0-9.]+)M)?"
        r"(?:(?P<seconds>[0-9.]+)S)?)?",
        value,
    )
    if not match:
        raise ValueError(f"unsupported ISO-8601 duration: {value}")
    values = {
        name: float(match.group(name) or 0)
        for name in ("days", "hours", "minutes", "seconds")
    }
    return (
        values["days"] * 86400
        + values["hours"] * 3600
        + values["minutes"] * 60
        + values["seconds"]
    )


def child(element, name):
    """Find a direct child while ignoring the XML namespace."""
    if element is None:
        return None
    for item in element:
        if item.tag.rsplit("}", 1)[-1] == name:
            return item
    return None


def children(element, name):
    """Find direct children while ignoring the XML namespace."""
    if element is None:
        return []
    return [
        item for item in element
        if item.tag.rsplit("}", 1)[-1] == name
    ]


def inherited_attr(elements, name, default=None):
    """Return an attribute using child-over-parent inheritance."""
    for element in reversed(elements):
        if element is not None and name in element.attrib:
            return element.attrib[name]
    return default


def element_base_url(parent_url, element):
    base = child(element, "BaseURL")
    if base is None or not (base.text or "").strip():
        return parent_url
    return urljoin(parent_url, base.text.strip())


def fetch_mpd(url):
    """Fetch an MPD plus timing metadata needed for clock comparison."""
    request = urllib.request.Request(
        url, headers={"User-Agent": "dash-probe/2.0"}
    )
    started = time.time()
    with urllib.request.urlopen(request, timeout=10) as response:
        body = response.read().decode("utf-8")
        headers = dict(response.headers.items())
        final_url = response.geturl()
    finished = time.time()
    return {
        "body": body,
        "headers": headers,
        "url": final_url,
        "started": started,
        "finished": finished,
        "midpoint": (started + finished) / 2,
        "rtt": finished - started,
    }


def resolve_utc_timing(utc_element, manifest_url):
    """Resolve common DASH UTCTiming schemes."""
    if utc_element is None:
        return None, "missing", None

    scheme = utc_element.attrib.get("schemeIdUri", "")
    value = utc_element.attrib.get("value", "")
    try:
        if ":direct:" in scheme:
            return parse_datetime(value), "direct", None

        if ":http-iso:" in scheme or ":http-xsdate:" in scheme:
            request = urllib.request.Request(
                urljoin(manifest_url, value),
                headers={"User-Agent": "dash-probe/2.0"},
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                timestamp = response.read().decode("utf-8").strip()
            return parse_datetime(timestamp), scheme.rsplit(":", 2)[-2], None

        if ":http-head:" in scheme:
            request = urllib.request.Request(
                urljoin(manifest_url, value),
                method="HEAD",
                headers={"User-Agent": "dash-probe/2.0"},
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                date_value = response.headers.get("Date")
            if not date_value:
                raise ValueError("HTTP time response has no Date header")
            return (
                email.utils.parsedate_to_datetime(date_value).timestamp(),
                "http-head",
                None,
            )
    except Exception as error:
        return None, scheme or "unknown", str(error)

    return None, scheme or "unknown", "unsupported UTCTiming scheme"


def expand_timeline(timeline, reference_tick, limit=20000):
    """Expand SegmentTimeline entries, including multiple S elements and r=-1."""
    entries = children(timeline, "S")
    segments = []
    cursor = None

    for index, entry in enumerate(entries):
        duration = int(entry.attrib.get("d", "0"))
        if duration <= 0:
            raise ValueError("SegmentTimeline S element has no positive duration")

        start = int(entry.attrib["t"]) if "t" in entry.attrib else cursor
        if start is None:
            raise ValueError("first SegmentTimeline S element has no t")

        repeat = int(entry.attrib.get("r", "0"))
        if repeat >= 0:
            count = repeat + 1
        else:
            next_start = None
            if index + 1 < len(entries) and "t" in entries[index + 1].attrib:
                next_start = int(entries[index + 1].attrib["t"])
            boundary = next_start if next_start is not None else reference_tick
            count = max(0, math.ceil((boundary - start) / duration))

        if len(segments) + count > limit:
            raise ValueError(
                f"SegmentTimeline expands beyond safety limit ({limit} entries)"
            )

        for repeat_index in range(count):
            segment_start = start + repeat_index * duration
            segments.append({"t": segment_start, "d": duration})
        cursor = start + count * duration

    return segments


def substitute_template(template, track, segment_time):
    """Substitute common SegmentTemplate identifiers."""
    sentinel = "\0DOLLAR\0"
    value = template.replace("$$", sentinel)
    value = value.replace("$RepresentationID$", track["representation_id"])
    value = value.replace("$Bandwidth$", track["bandwidth"])

    def replace_time(match):
        width = int(match.group(1) or 0)
        return f"{segment_time:0{width}d}" if width else str(segment_time)

    value = re.sub(r"\$Time(?:%0(\d+)d)?\$", replace_time, value)
    return value.replace(sentinel, "$")


def parse_track(
    adaptation,
    representation,
    manifest_url,
    period,
    period_start,
    reference_time,
):
    adaptation_template = child(adaptation, "SegmentTemplate")
    representation_template = child(representation, "SegmentTemplate")
    templates = [adaptation_template, representation_template]
    template = (
        representation_template
        if representation_template is not None
        else adaptation_template
    )
    if template is None:
        return None

    timescale = int(inherited_attr(templates, "timescale", "1"))
    pto = int(inherited_attr(templates, "presentationTimeOffset", "0"))
    media = inherited_attr(templates, "media")
    initialization = inherited_attr(templates, "initialization")
    if not media or "$Time" not in media:
        return None

    availability_offset_raw = inherited_attr(
        templates, "availabilityTimeOffset", "0"
    )
    availability_offset = (
        math.inf
        if availability_offset_raw.upper() == "INF"
        else float(availability_offset_raw)
    )
    availability_complete = (
        inherited_attr(templates, "availabilityTimeComplete", "true").lower()
        != "false"
    )

    timeline = child(template, "SegmentTimeline")
    if timeline is None and adaptation_template is not None:
        timeline = child(adaptation_template, "SegmentTimeline")
    if timeline is None:
        return None

    reference_tick = int(
        (reference_time - period_start) * timescale + pto
    )
    expanded = expand_timeline(timeline, reference_tick)

    base_url = element_base_url(manifest_url, period)
    base_url = element_base_url(base_url, adaptation)
    base_url = element_base_url(base_url, representation)

    track = {
        "mime": representation.attrib.get(
            "mimeType", adaptation.attrib.get("mimeType")
        ),
        "content_type": adaptation.attrib.get("contentType"),
        "lang": adaptation.attrib.get("lang"),
        "base_url": base_url,
        "timescale": timescale,
        "pto": pto,
        "media": media,
        "initialization": initialization,
        "availability_offset": availability_offset,
        "availability_complete": availability_complete,
        "representation_id": representation.attrib.get("id", ""),
        "bandwidth": representation.attrib.get("bandwidth", ""),
        "segments": expanded,
    }

    for segment in track["segments"]:
        segment["start"] = (
            period_start + (segment["t"] - pto) / timescale
        )
        segment["end"] = segment["start"] + segment["d"] / timescale
        segment["available_at"] = (
            -math.inf
            if math.isinf(availability_offset)
            else segment["end"] - availability_offset
        )

    return track


def parse_mpd(fetch):
    """Parse MPD timing, the latest usable Period, and its media tracks."""
    mpd_text = fetch["body"]
    root = ET.fromstring(mpd_text)

    availability_start = parse_datetime(
        root.attrib.get("availabilityStartTime")
    )
    try:
        publish_time = parse_datetime(root.attrib.get("publishTime"))
    except ValueError:
        publish_time = None
    spd = parse_duration(
        root.attrib.get("suggestedPresentationDelay"), default=3.0
    )

    # Try each UTCTiming element in order until one resolves successfully.
    utc_unix, utc_source, utc_error = None, "missing", None
    for utc_element in children(root, "UTCTiming"):
        utc_unix, utc_source, utc_error = resolve_utc_timing(
            utc_element, fetch["url"]
        )
        if utc_unix is not None:
            break
    reference_time = utc_unix if utc_unix is not None else publish_time
    if reference_time is None:
        raise ValueError(
            "no usable clock reference: UTCTiming failed and publishTime is absent"
        )

    latency_match = re.search(
        r"Channel latencies:\s*(.*?)\s*-->", mpd_text
    )
    latency = latency_match.group(1).strip() if latency_match else "N/A"

    periods = children(root, "Period")
    selected = None
    selected_tracks = []
    selected_start = None

    for period in reversed(periods):
        period_offset = parse_duration(period.attrib.get("start"), default=0)
        period_start = availability_start + period_offset
        tracks = []
        for adaptation in children(period, "AdaptationSet"):
            for representation in children(adaptation, "Representation"):
                track = parse_track(
                    adaptation,
                    representation,
                    fetch["url"],
                    period,
                    period_start,
                    reference_time,
                )
                if track and track["segments"]:
                    tracks.append(track)
        if any(track["mime"] == "video/mp4" for track in tracks):
            selected = period
            selected_tracks = tracks
            selected_start = period_start
            break

    if selected is None:
        raise ValueError("no supported video SegmentTimeline found")

    video = next(
        track for track in selected_tracks if track["mime"] == "video/mp4"
    )
    audio = [
        track for track in selected_tracks if track["mime"] == "audio/mp4"
    ]

    return {
        "availability_start": availability_start,
        "publish_time": publish_time,
        "publish_time_text": root.attrib.get("publishTime"),
        "utc_unix": utc_unix,
        "utc_source": utc_source,
        "utc_error": utc_error,
        "reference_time": reference_time,
        "latency": latency,
        "period_start": selected_start,
        "period_id": selected.attrib.get("id", ""),
        "spd": spd,
        "video": video,
        "audio": audio,
    }


def segment_url(track, segment):
    media = substitute_template(track["media"], track, segment["t"])
    return urljoin(track["base_url"], media)


def initialization_url(track):
    if not track["initialization"]:
        return None
    initialization = substitute_template(
        track["initialization"], track, 0
    )
    return urljoin(track["base_url"], initialization)


def segment_covering(track, timestamp):
    for segment in track["segments"]:
        if segment["start"] <= timestamp < segment["end"]:
            return segment
    return None


def next_segment(track, segment):
    if segment is None:
        return None
    try:
        index = track["segments"].index(segment)
    except ValueError:
        return None
    if index + 1 >= len(track["segments"]):
        return None
    return track["segments"][index + 1]


def newest_requestable(track, timestamp):
    candidates = [
        segment for segment in track["segments"]
        if segment["available_at"] <= timestamp
    ]
    return candidates[-1] if candidates else None


def probe(url):
    """Fetch a URL with curl and return structured HTTP diagnostics."""
    result = subprocess.run(
        [
            "curl",
            "-sS",
            "-L",
            "-o",
            "/dev/null",
            "-w",
            "%{http_code} %{size_download} %{time_total} %{content_type}",
            "--connect-timeout",
            "3",
            "--max-time",
            "7",
            url,
        ],
        capture_output=True,
        text=True,
    )
    parts = result.stdout.strip().split(maxsplit=3)
    if len(parts) < 3:
        return {
            "ok": False,
            "code": "ERR",
            "size": "0",
            "rtt": "-",
            "content_type": "",
            "error": result.stderr.strip() or "curl returned no result",
        }

    code, size, rtt = parts[:3]
    content_type = parts[3] if len(parts) == 4 else ""
    return {
        "ok": code.isdigit() and 200 <= int(code) < 300,
        "code": code,
        "size": size,
        "rtt": rtt,
        "content_type": content_type,
        "error": result.stderr.strip(),
    }


def probe_row(label, url, required):
    result = probe(url)
    icon = "✓" if result["ok"] else ("✗" if required else "○")
    line = (
        f"  {label:<31} {icon} {result['code']:<6} "
        f"{result['size'] + ' B':<11} {result['rtt']}s"
    )
    if result["error"]:
        line += f"  {result['error']}"
    return line, result["ok"] or not required


def parse_http_date(value):
    if not value:
        return None
    try:
        return email.utils.parsedate_to_datetime(value).timestamp()
    except (TypeError, ValueError):
        return None


def run(manifest_url, station_label=None):
    """Run one complete MPD timing and segment-availability check."""
    if not station_label:
        print("\nDASH Stream Health Probe")
        print("─" * 72)
    print(f"  URL : {manifest_url}")

    try:
        fetch = fetch_mpd(manifest_url)
        parsed = parse_mpd(fetch)
    except Exception as error:
        print(f"\n  ✗ Failed to inspect manifest: {error}")
        return False

    reference_time = parsed["reference_time"]
    target_time = reference_time - parsed["spd"]
    video = parsed["video"]
    target_segment = segment_covering(video, target_time)
    target_next = next_segment(video, target_segment)
    requestable = newest_requestable(video, reference_time)
    announced = video["segments"][-1]

    http_date = parse_http_date(fetch["headers"].get("Date"))
    local_midpoint = fetch["midpoint"]
    direct_offset = (
        parsed["utc_unix"] - local_midpoint
        if parsed["utc_unix"] is not None
        else None
    )
    http_offset = (
        http_date - local_midpoint if http_date is not None else None
    )
    publish_offset = (
        parsed["publish_time"] - local_midpoint
        if parsed["publish_time"] is not None
        else None
    )

    print(f"\n  Manifest fetched     {fmt(fetch['finished'])}")
    print(
        f"  Request duration     {fetch['rtt'] * 1000:.0f} ms "
        f"(clock uncertainty at least ±{fetch['rtt'] * 500:.0f} ms)"
    )
    print(f"  publishTime          {parsed['publish_time_text']}")
    if parsed["utc_unix"] is not None:
        print(
            f"  UTCTiming            {fmt(parsed['utc_unix'])} "
            f"({parsed['utc_source']}, {direct_offset * 1000:+.0f} ms "
            f"vs local midpoint)"
        )
    else:
        print(
            f"  UTCTiming            unavailable "
            f"({parsed['utc_source']}: {parsed['utc_error']})"
        )
    if http_date is not None:
        print(
            f"  HTTP Date            {fmt(http_date)} "
            f"({http_offset * 1000:+.0f} ms vs local midpoint; "
            "header is second-resolution)"
        )
    if publish_offset is not None:
        print(
            f"  publish/local delta  {publish_offset * 1000:+.0f} ms"
        )
    print(f"  Channel latency      {parsed['latency']}")
    print(f"  Period start         {fmt(parsed['period_start'])}")
    print(
        f"  Playback target      {fmt(target_time)} "
        f"({parsed['spd']:.3f}s suggested delay)"
    )
    print(
        f"  Newest announced     {fmt(announced['start'])}–"
        f"{fmt(announced['end'])} "
        f"(ends {(announced['end'] - reference_time) * 1000:+.0f} ms "
        "vs MPD clock)"
    )
    if requestable:
        availability_mode = (
            "partial/chunked allowed"
            if not video["availability_complete"]
            else "complete response expected"
        )
        print(
            f"  Newest requestable   {fmt(requestable['start'])} "
            f"({availability_mode})"
        )
    print(
        f"  Audio tracks         "
        f"{', '.join(track['lang'] or 'und' for track in parsed['audio']) or 'none'}"
    )

    warnings = []
    notes = []
    clock_threshold = max(0.5, fetch["rtt"])
    if direct_offset is not None and abs(direct_offset) > clock_threshold:
        warnings.append(
            f"MPD clock differs from this host by approximately "
            f"{direct_offset * 1000:+.0f} ms"
        )
    channel_latencies = [
        float(value)
        for value in re.findall(
            r"([+-]?\d+(?:\.\d+)?)\s*ms", parsed["latency"]
        )
    ]
    if channel_latencies and min(channel_latencies) <= -300:
        warnings.append(
            f"manifest reports channel latency as low as "
            f"{min(channel_latencies):.0f} ms; verify encoder/packager "
            "clock alignment"
        )
    if len(channel_latencies) > 1:
        spread = max(channel_latencies) - min(channel_latencies)
        if spread > 500:
            warnings.append(
                f"channel latency spread of {spread:.0f} ms across channels; "
                "packager timestamps may not be synchronized"
            )
    if announced["available_at"] > reference_time:
        notes.append(
            "newest segment is announced before its calculated availability "
            f"({(announced['available_at'] - reference_time) * 1000:.0f} ms early)"
        )

    probes = []

    # This helper intentionally appends to the probe list owned by this run.
    def add_segment(label, track, segment, required):
        if segment is not None:
            probes.append(
                (label, segment_url(track, segment), required)
            )

    add_segment("Video playback target", video, target_segment, True)
    add_segment("Video target +1", video, target_next, True)
    add_segment("Video newest requestable", video, requestable, True)
    add_segment(
        "Video newest announced",
        video,
        announced,
        announced["available_at"] <= reference_time,
    )

    if len(video["segments"]) >= 2:
        last_duration = video["segments"][-1]["d"]
        forward = {
            "t": announced["t"] + last_duration,
            "d": last_duration,
        }
        # Label must stay stable — any comparison or batch script should
        # match on the substring "forward buffer" rather than the full
        # padded line to remain format-independent.
        add_segment("Video forward buffer", video, forward, False)

    video_init = initialization_url(video)
    if video_init:
        probes.append(("Init video", video_init, True))

    for audio in parsed["audio"]:
        label = audio["lang"] or "und"
        audio_target = segment_covering(audio, target_time)
        add_segment(f"Audio {label} playback target", audio, audio_target, True)
        audio_init = initialization_url(audio)
        if audio_init:
            probes.append((f"Init audio {label}", audio_init, True))

    # Do not request an identical URL repeatedly under different diagnostic names.
    unique_probes = []
    seen_urls = set()
    for item in probes:
        if item[1] not in seen_urls:
            unique_probes.append(item)
            seen_urls.add(item[1])

    print(f"\n  {'Probe':<31} {'Status':<8} {'Bytes':<11} RTT")
    print("  " + "─" * 65)
    all_ok = True
    for label, url, required in unique_probes:
        line, okay = probe_row(label, url, required)
        print(line)
        all_ok = all_ok and okay

    if warnings:
        print("\n  Timing warnings")
        for warning in warnings:
            print(f"  ⚠ {warning}")
    if notes:
        print("\n  Timing notes")
        for note in notes:
            print(f"  • {note}")

    print(f"\n  Probes completed     {fmt(time.time())}")
    print(
        f"  Segment health       "
        f"{'✓ HEALTHY' if all_ok else '✗ NEEDS ATTENTION'}"
    )
    print(
        f"  Timing assessment    "
        f"{'⚠ REVIEW WARNINGS' if warnings else '✓ NO LARGE OFFSET DETECTED'}"
    )
    if not station_label:
        print("─" * 72 + "\n")
    return all_ok


def batch_run(filepath):
    """Run all station/URL entries and print a real summary."""
    entries = []
    try:
        with open(filepath, encoding="utf-8") as source:
            for raw_line in source:
                line = raw_line.strip()
                if not line or line.startswith("#"):
                    continue
                match = re.match(r"^(.*?)\s+(https?://\S+)$", line)
                if not match:
                    print(f"  Skipping malformed line: {line}")
                    continue
                station = match.group(1).strip()
                entries.append((station, match.group(2)))
    except FileNotFoundError:
        print(f"✗ File not found: {filepath}")
        return 1

    if not entries:
        print("✗ No valid entries found in batch file.")
        return 1

    summary = []
    for station, url in entries:
        print(f"\n{'═' * 72}")
        print(f"  {station}")
        summary.append((station, run(url, station_label=station)))

    print(f"\n{'═' * 72}")
    print("  Batch summary")
    print(f"{'═' * 72}")
    for station, healthy in summary:
        print(f"  {station:<42} {'✓ HEALTHY' if healthy else '✗ NEEDS ATTENTION'}")
    print(f"\n  Batch complete — {len(entries)} streams checked\n")
    return 0 if all(healthy for _, healthy in summary) else 2


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--batch":
        return batch_run(sys.argv[2])
    if len(sys.argv) == 2:
        return 0 if run(sys.argv[1]) else 2
    print("Usage: python3 dash_probe.py <manifest_url>")
    print("       python3 dash_probe.py --batch <streams.txt>")
    return 1


if __name__ == "__main__":
    sys.exit(main())
