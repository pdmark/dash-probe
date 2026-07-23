#!/usr/bin/env python3
"""
DASH Multi-Proxy (async, scaled)
================================

A single-process, single-port async proxy designed for **hundreds of DASH
feeds**.  Client requests are routed by stream ID to the correct upstream:

    http://<host>:<port>/proxy/<stream-id>/<upstream-path>

Features:
  * One aiohttp ClientSession with a large shared connection pool.
  * Per-stream concurrency semaphores so one slow upstream can't starve
    the event loop for the others.
  * Manifest (`.mpd`) caching with configurable TTL + singleflight
    coalescing so N concurrent clients cause exactly 1 upstream fetch.
  * Automatic MPD `<BaseURL>` rewriting: absolute BaseURLs are replaced
    with a proxy-relative URL so every child request flows through us.
  * Streaming `StreamResponse` for segments (no body buffering).
  * Client-disconnect aware (ConnectionResetError / CancelledError are
    expected and not logged as errors).
  * Stable, URL-safe stream IDs derived from the upstream URL hash.
  * Dynamic `proxyUrl` built from `request.host` so remote viewers work.
  * `/_config` and `/_stats` endpoints for the wall UI and monitoring.
  * Optional `uvloop` for a ~2x event-loop speedup when available.

Usage::

    python3 DASH_proxy_scale.py
    python3 DASH_proxy_scale.py --streams dash_streams.txt --port 8765 \\
                                --manifest-ttl 2 --per-stream-limit 50
"""
from __future__ import annotations

# ---------------------------------------------------------------------------
# Self-bootstrap: on first run, create a private venv with aiohttp installed
# and re-exec under it.  Keeps deployment to a single .py + the streams .txt.
# ---------------------------------------------------------------------------
import os
import subprocess
import sys
from pathlib import Path

_VENV_DIR = Path.home() / ".venvs" / "dashproxy"
_VENV_PY = _VENV_DIR / ("Scripts" if os.name == "nt" else "bin") / (
    "python.exe" if os.name == "nt" else "python"
)


# Packages installed into the private venv.  On Windows we also install
# ``windows-curses`` so the ``--top`` TUI works (stdlib ``curses`` is
# Unix-only).
_BOOTSTRAP_PACKAGES = ["aiohttp"]
if os.name == "nt":
    _BOOTSTRAP_PACKAGES.append("windows-curses")


def _venv_has(packages: list[str]) -> bool:
    """Return True iff every package in ``packages`` imports successfully
    inside the venv interpreter."""
    if not _VENV_PY.exists():
        return False
    check = ";".join(f"import {p.replace('-', '_')}" for p in packages)
    try:
        subprocess.check_call(
            [str(_VENV_PY), "-c", check],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return True
    except subprocess.CalledProcessError:
        return False


def _bootstrap() -> None:
    # Running as a PyInstaller-frozen exe: dependencies are already
    # bundled into the binary, and we must NOT try to create/re-exec a
    # venv (sys.executable is the exe itself).
    if getattr(sys, "frozen", False):
        return
    # --top mode uses only stdlib (urllib, curses).  On Unix we can skip
    # the bootstrap entirely; on Windows we still need `windows-curses`
    # installed, so we fall through.
    if "--top" in sys.argv and os.name != "nt":
        return
    # Already running under our venv?  Check sys.prefix, not the executable
    # path — venv pythons are symlinks back to the system python, so
    # resolving them would incorrectly match and skip the re-exec.
    try:
        in_our_venv = Path(sys.prefix).resolve() == _VENV_DIR.resolve()
    except OSError:
        in_our_venv = False
    if in_our_venv:
        return
    # Required packages already importable in the current interpreter?  Fine.
    try:
        for pkg in _BOOTSTRAP_PACKAGES:
            __import__(pkg.replace("-", "_"))
        return
    except ImportError:
        pass
    # Create the venv if it's not there, or install missing packages.
    need_install = not _venv_has(_BOOTSTRAP_PACKAGES)
    if not _VENV_PY.exists():
        print(f"[bootstrap] creating venv at {_VENV_DIR} ...", file=sys.stderr)
        _VENV_DIR.parent.mkdir(parents=True, exist_ok=True)
        subprocess.check_call([sys.executable, "-m", "venv", str(_VENV_DIR)])
    if need_install:
        print(f"[bootstrap] installing {', '.join(_BOOTSTRAP_PACKAGES)} ...",
              file=sys.stderr)
        subprocess.check_call([
            str(_VENV_PY), "-m", "pip", "install",
            "--quiet", "--upgrade", "pip", *_BOOTSTRAP_PACKAGES,
        ])
    # Re-exec under the venv interpreter so its site-packages take over.
    # On Windows, os.execv spawns a new process but orphans stdio handles
    # in some terminals; using subprocess.run + sys.exit is reliable on
    # both platforms.
    if os.name == "nt":
        r = subprocess.run(
            [str(_VENV_PY), os.path.abspath(__file__), *sys.argv[1:]]
        )
        sys.exit(r.returncode)
    os.execv(str(_VENV_PY),
             [str(_VENV_PY), os.path.abspath(__file__), *sys.argv[1:]])


_bootstrap()

# ---------------------------------------------------------------------------
# Regular imports (safe: we're now running under an interpreter that has aiohttp).
# The imports below are intentionally deferred until after _bootstrap() has
# ensured the venv is available, so the E402 (module-level import not at top
# of file) warnings are expected and suppressed locally.
# ---------------------------------------------------------------------------
import argparse  # noqa: E402
import asyncio  # noqa: E402
import curses  # noqa: E402
import hashlib  # noqa: E402
import ipaddress  # noqa: E402
import json  # noqa: E402
import logging  # noqa: E402
import re  # noqa: E402
import signal  # noqa: E402
import time  # noqa: E402
import urllib.error  # noqa: E402
import urllib.request  # noqa: E402
import xml.etree.ElementTree as ET  # noqa: E402
from collections import OrderedDict  # noqa: E402
from typing import Any  # noqa: E402
from urllib.parse import urljoin, urlparse  # noqa: E402

try:  # noqa: E402
    import resource  # POSIX only
except ImportError:
    resource = None  # type: ignore[assignment]

import aiohttp  # noqa: E402
from aiohttp import web  # noqa: E402

# ---------------------------------------------------------------------------
# Defaults (all overridable via CLI)
# ---------------------------------------------------------------------------

DEFAULT_PORT = 8765
DEFAULT_BIND = "0.0.0.0"
DEFAULT_STREAMS_FILE = "dash_streams.txt"
DEFAULT_MANIFEST_TTL = 2.0          # seconds
DEFAULT_PER_STREAM_LIMIT = 50       # concurrent upstream reqs per stream
DEFAULT_POOL_LIMIT = 2000           # total concurrent upstream sockets
DEFAULT_POOL_LIMIT_PER_HOST = 200
DEFAULT_CHUNK_SIZE = 64 * 1024
DEFAULT_MANIFEST_CACHE_MAX = 1024   # bounded LRU size
DEFAULT_TIMEOUT_CONNECT = 5
DEFAULT_TIMEOUT_SOCK_READ = 15
DEFAULT_PREFLIGHT_TIMEOUT = 3.0      # per-URL reachability check timeout

# Request headers we forward upstream.  Accept-Encoding intentionally omitted:
# we don't decode gzip, and forwarding it mangles MPD parsing.
FORWARDED_REQUEST_HEADERS = (
    "Range", "Accept", "User-Agent", "If-None-Match", "If-Modified-Since",
)

# Response headers we forward back to the client.  Content-Length is
# intentionally omitted: we stream via chunked transfer and forwarding a
# mismatched length silently truncates.
FORWARDED_RESPONSE_HEADERS = (
    "Content-Type", "Content-Range", "Accept-Ranges",
    "Last-Modified", "ETag", "Cache-Control",
)

MEDIA_CONTENT_TYPE_PREFIXES = (
    "video/", "audio/", "application/dash+xml",
    "application/mp4", "video/iso.segment",
)

log = logging.getLogger("dash_proxy")

# ---------------------------------------------------------------------------
# Stream configuration
# ---------------------------------------------------------------------------

def _stable_id(url: str) -> str:
    """8-hex-char stable ID derived from the upstream URL."""
    return hashlib.blake2s(url.encode("utf-8"), digest_size=4).hexdigest()


# Closed numeric IP range with version: (lo_int, hi_int, ip_version).  Ints
# are used because integer comparisons are ~10x faster than ip_address
# comparisons in the hot path (per-request ACL check); the version is
# carried separately because ``int(ipaddress.IPv6Address('::1')) == 1``
# collides with the IPv4 representation of 0.0.0.1.
IPRange = tuple[int, int, int]


def _parse_allow_value(value: str) -> list[IPRange]:
    """Parse one ``allow`` directive value into a list of
    ``(lo_int, hi_int, version)`` ranges.

    Accepts (comma-separated within a single directive):
      * Single IPv4/IPv6:        ``213.57.115.26``
      * CIDR:                    ``213.57.115.0/24``
      * Full range:              ``213.57.115.26-213.57.115.28``
      * Last-octet shorthand:    ``213.57.115.26-28``  (IPv4 only)

    Raises ``ValueError`` on bad input so the caller can log it.
    """
    out: list[IPRange] = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        if "/" in part:
            net = ipaddress.ip_network(part, strict=False)
            out.append((int(net.network_address),
                       int(net.broadcast_address),
                       net.version))
            continue
        if "-" in part:
            lo_s, hi_s = (s.strip() for s in part.split("-", 1))
            lo_addr = ipaddress.ip_address(lo_s)
            # Last-octet shorthand: "213.57.115.26-28" => high IP is
            # 213.57.115.28.  Only valid for IPv4.
            if "." not in hi_s and lo_addr.version == 4:
                hi_s = ".".join(lo_s.split(".")[:3] + [hi_s])
            hi_addr = ipaddress.ip_address(hi_s)
            if int(hi_addr) < int(lo_addr):
                raise ValueError(f"range end < start: {part}")
            if hi_addr.version != lo_addr.version:
                raise ValueError(f"mixed IPv4/IPv6 in range: {part}")
            out.append((int(lo_addr), int(hi_addr), lo_addr.version))
            continue
        ip = ipaddress.ip_address(part)
        out.append((int(ip), int(ip), ip.version))
    return out


def parse_streams(path: str) -> tuple[list[dict[str, str]], list[IPRange]]:
    """Parse a ``dash_streams.txt`` file.

    Returns ``(streams, allow_ranges)``.

    Stream lines look like::

        Label | http://upstream-host/path/manifest.mpd?params

    Directive lines (no ``|``) start with a keyword.  Currently supported:

        allow 213.57.115.26-28
        allow 192.168.1.0/24, 10.0.0.5
        allow: 127.0.0.1

    Multiple ``allow`` lines accumulate.  When at least one ``allow`` is
    present, only client IPs matching one of the ranges may use
    ``/proxy/<id>/...`` endpoints; everyone else gets HTTP 403.  When no
    ``allow`` directive is present, no ACL is applied (default).
    """
    streams: list[dict[str, str]] = []
    allow_ranges: list[IPRange] = []
    try:
        f = open(path, encoding="utf-8")
    except FileNotFoundError:
        log.error("streams file not found: %s", path)
        sys.exit(1)

    seen_ids: set[str] = set()
    with f:
        for lineno, raw in enumerate(f, 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue

            if "|" in line:
                label, url = (s.strip() for s in line.split("|", 1))
            else:
                # No '|':  could be a directive (`allow ...`) or a stream
                # entry that uses the alternative "Label - http://..."
                # form (the streams file mixes both separators).
                head, _, rest = line.partition(" ")
                kw = head.lower().rstrip(":")
                rest_dir = rest.strip()
                if kw == "allow":
                    try:
                        allow_ranges.extend(_parse_allow_value(rest_dir))
                    except ValueError as exc:
                        log.warning("line %d: bad allow directive %r (%s)",
                                    lineno, rest_dir, exc)
                    continue

                # Locate the URL by scheme prefix; whatever sits to the
                # left of it (stripped of trailing dashes / colons /
                # whitespace) becomes the label.  Robust against URLs
                # whose path contains '-' since we anchor on the scheme.
                url_idx = -1
                for scheme in ("http://", "https://"):
                    i = line.find(scheme)
                    if i > 0 and (url_idx < 0 or i < url_idx):
                        url_idx = i
                if url_idx <= 0:
                    log.warning("line %d skipped (no '|' and no URL): %r",
                                lineno, line)
                    continue
                label = line[:url_idx].rstrip(" \t-|:")
                url = line[url_idx:].strip()
            if not url:
                continue
            p = urlparse(url)
            if not p.scheme or not p.netloc:
                log.warning("line %d skipped (invalid URL): %r", lineno, url)
                continue
            sid = _stable_id(url)
            if sid in seen_ids:
                log.warning("line %d: duplicate stream URL, reusing id %s", lineno, sid)
                continue
            seen_ids.add(sid)
            # Detect embedded host:port at the start of the manifest
            # path (relay URLs like
            # http://relay:7082/packager:7080/.../manifest.mpd).
            # Segment URLs from the MPD reference that inner origin,
            # so resolve non-host-port paths against it instead of
            # the relay's base_url.
            _stripped = p.path.lstrip("/")
            _hp = re.match(r'^([^/]+:[0-9]{1,5})/', _stripped)
            segment_base = (f"{p.scheme}://{_hp.group(1)}"
                            if _hp else f"{p.scheme}://{p.netloc}")
            streams.append({
                "id": sid,
                "label": label,
                "upstream": url,
                "base_url": f"{p.scheme}://{p.netloc}",
                "segment_base": segment_base,
                "manifest_path": p.path + (f"?{p.query}" if p.query else ""),
            })
    return streams, allow_ranges


# ---------------------------------------------------------------------------
# MPD BaseURL rewriting
# ---------------------------------------------------------------------------

def _rewrite_url_for_proxy(url: str, proxy_prefix: str) -> str | None:
    """Transform a URL so that, when resolved against an origin, it routes
    through the proxy.  Returns ``None`` if ``url`` needs no rewriting
    (i.e. it is a relative path that will correctly resolve against the
    proxy-hosted manifest URL).

    ``proxy_prefix`` is the base URL prefix that maps to the upstream root,
    e.g. ``"http://wall:8765/proxy/ab12cd34/"``.
    """
    if not url:
        return None
    # Absolute: http(s)://origin/path?q  -> proxy_prefix + /path?q
    if url.startswith("http://") or url.startswith("https://"):
        p = urlparse(url)
        tail = (p.path or "/")
        if p.query:
            tail += "?" + p.query
        return proxy_prefix.rstrip("/") + tail
    # Scheme-relative: //origin/path -> treat like absolute
    if url.startswith("//"):
        p = urlparse("http:" + url)
        tail = (p.path or "/")
        if p.query:
            tail += "?" + p.query
        return proxy_prefix.rstrip("/") + tail
    # Server-relative: /path -> proxy_prefix_path + /path
    # dash.js resolves these against the manifest URL's *authority only*,
    # which would strip our /proxy/<id>/ path prefix, so we must prepend it.
    if url.startswith("/"):
        return proxy_prefix.rstrip("/") + url
    # Plain relative — resolves against the manifest URL (already proxy-hosted).
    return None


def _rewrite_mpd_base_urls(
    body: bytes, proxy_prefix: str,
) -> tuple[bytes, float | None]:
    """Rewrite absolute, scheme-relative, and server-relative URLs inside an
    MPD so that every child request resolves back through the proxy.

    Specifically rewrites:
      * ``<BaseURL>`` element text
      * ``<SegmentTemplate media="...">`` and ``initialization="..."`` attrs
      * ``<SegmentURL media="...">`` attrs

    Also injects a ``presentationTimeOffset`` on every text AdaptationSet's
    ``<SegmentTemplate>`` so that the text track's Unix-epoch segment timeline
    aligns with the video track's arbitrary media time base.  Returns the
    rewritten body and the offset (in seconds) so the segment-serving path
    can apply the same correction to TTML cue ``begin`` / ``end`` values.

    ``mediaRange`` on ``<SegmentURL>`` is deliberately not rewritten
    because it holds a byte range, not a URL.

    Relative paths are left alone because they resolve against the manifest
    URL (which is already proxy-hosted).

    On parse errors, returns ``(body, None)`` unchanged.
    """
    try:
        tree = ET.ElementTree(ET.fromstring(body))
    except ET.ParseError:
        return body, None

    root = tree.getroot()
    # MPDs always live in the DASH namespace; derive it from the root tag.
    ns = ""
    if root.tag.startswith("{"):
        ns = root.tag[1:].split("}", 1)[0]
        ET.register_namespace("", ns)

    def tag(name: str) -> str:
        return f"{{{ns}}}{name}" if ns else name

    rewritten = False

    # <BaseURL>...</BaseURL> — text content.
    for el in root.iter(tag("BaseURL")):
        text = (el.text or "").strip()
        new = _rewrite_url_for_proxy(text, proxy_prefix)
        if new is not None:
            el.text = new
            rewritten = True

    # URL-carrying attributes on segment definition elements.
    _ATTR_TARGETS = (
        ("SegmentTemplate", ("media", "initialization")),
        ("SegmentURL",      ("media",)),
    )
    for elem_name, attrs in _ATTR_TARGETS:
        for el in root.iter(tag(elem_name)):
            for attr in attrs:
                val = el.get(attr)
                if not val:
                    continue
                new = _rewrite_url_for_proxy(val, proxy_prefix)
                if new is not None:
                    el.set(attr, new)
                    rewritten = True

    # Align text AdaptationSet media timeline with the video track via PTO.
    # See _compute_text_video_offset_seconds for the math.
    delta = _compute_text_video_offset_seconds(root, ns)
    if delta is not None and _add_text_pto(root, ns, delta):
        rewritten = True

    if not rewritten:
        return body, delta
    return ET.tostring(tree.getroot(), xml_declaration=True, encoding="utf-8"), delta


# ---------------------------------------------------------------------------
# Caption (TTML) timestamp alignment
#
# This stream's upstream emits captions as separate TTML AdaptationSets whose
# segment timeline `t=` values and `<p begin/end>` cue times are encoded in
# Unix-epoch units, while the video track uses a media time base offset by
# `presentationTimeOffset`.  No standard player aligns the two.  These
# helpers compute the offset (text Unix - video media) and patch both:
#   1. the manifest's text AdaptationSet (presentationTimeOffset is added so
#      text media time computations match video), and
#   2. each TTML segment body served through the proxy (cue begin/end values
#      are subtracted by the same offset to land on media time).
# ---------------------------------------------------------------------------

def _latest_segment_t(adp, tag) -> int | None:
    """Return the largest ``t`` (after expanding ``r="N"`` repeats) found in
    any ``<S>`` under ``<SegmentTimeline>`` inside ``adp``."""
    last = None
    for st in adp.iter(tag("SegmentTemplate")):
        cur = None
        for stl in st.iter(tag("SegmentTimeline")):
            for s in stl.iter(tag("S")):
                t = s.get("t")
                try:
                    d = int(s.get("d", "0"))
                    r = int(s.get("r", "0"))
                except ValueError:
                    continue
                if t is not None:
                    try:
                        cur = int(t) + r * d
                    except ValueError:
                        continue
                elif cur is not None and d:
                    cur = cur + d * (r + 1)
            if cur is not None and (last is None or cur > last):
                last = cur
    return last


def _compute_text_video_offset_seconds(root, ns) -> float | None:
    """Return ``text_unix_seconds - video_media_seconds`` at the live edge,
    or ``None`` if both timelines aren't present and parseable.

    Used as the offset to subtract from text track timestamps so that the
    text track's media timeline coincides with the video's.
    """
    def tag(name: str) -> str:
        return f"{{{ns}}}{name}" if ns else name

    video_pto = video_ts = video_t = None
    text_ts = None
    text_t = None
    for adp in root.iter(tag("AdaptationSet")):
        ct = adp.get("contentType", "") or ""
        mt = adp.get("mimeType", "") or ""
        if ct == "video" and video_t is None:
            for st in adp.iter(tag("SegmentTemplate")):
                try:
                    video_pto = int(st.get("presentationTimeOffset", "0"))
                    video_ts = int(st.get("timescale", "1"))
                except ValueError:
                    continue
                break
            video_t = _latest_segment_t(adp, tag)
        elif (ct == "text" or mt.startswith("application/ttml")) and text_t is None:
            for st in adp.iter(tag("SegmentTemplate")):
                try:
                    text_ts = int(st.get("timescale", "1000"))
                except ValueError:
                    text_ts = 1000
                break
            text_t = _latest_segment_t(adp, tag)

    if (video_pto is None or not video_ts or video_t is None
            or text_t is None or not text_ts):
        return None
    video_media_s = (video_t - video_pto) / video_ts
    text_unix_s = text_t / text_ts
    return text_unix_s - video_media_s


def _add_text_pto(root, ns, offset_seconds: float) -> bool:
    """Set ``presentationTimeOffset`` on every text AdaptationSet's
    ``<SegmentTemplate>`` so that ``(t - PTO) / timescale`` yields a media
    time on the video's timeline.  Returns True if any element was modified.
    """
    def tag(name: str) -> str:
        return f"{{{ns}}}{name}" if ns else name

    rewritten = False
    for adp in root.iter(tag("AdaptationSet")):
        ct = adp.get("contentType", "") or ""
        mt = adp.get("mimeType", "") or ""
        if ct != "text" and not mt.startswith("application/ttml"):
            continue
        for st in adp.iter(tag("SegmentTemplate")):
            try:
                ts = int(st.get("timescale", "1000"))
            except ValueError:
                ts = 1000
            pto_units = int(round(offset_seconds * ts))
            st.set("presentationTimeOffset", str(pto_units))
            rewritten = True
    return rewritten


# Matches a path segment that encodes an upstream host:port, e.g.
# "216.49.8.165:7080/probe_id/...".  The ATSC packager embeds these in
# absolute TTML URLs.  urljoin() treats leading digits as a relative path
# rather than a host, doubling the address.  Used in handle_proxy to
# reconstruct target_url directly instead of via urljoin.
_HOST_PORT_PATH_RE = re.compile(r'^[^/]+:[0-9]{1,5}/')

# Matches `begin="1234567890.135s"` / `end="..."` attributes in TTML bodies.
_TTML_TIME_RE = re.compile(rb'(begin|end)="([\d.]+)s"')

# Matches the ``ttp:timeBase="media"`` attribute on the TTML root element,
# tolerating either quote style and whitespace around the ``=``.
_TTML_TIMEBASE_MEDIA_RE = re.compile(
    rb'(\bttp:timeBase\s*=\s*)(["\'])media\2'
)
# Detects whether the TTML body already has a ``ttp:clockMode`` attribute.
_TTML_CLOCKMODE_RE = re.compile(rb'\bttp:clockMode\s*=\s*["\']')


def _rewrite_ttml_cue_times(body: bytes, offset_seconds: float) -> bytes:
    """Subtract ``offset_seconds`` from every ``begin="X.Ys"`` /
    ``end="X.Ys"`` attribute in a TTML body, converting Unix-epoch cue times
    to media time.  Other content is left untouched.

    Currently unused on the live serving path (see
    :func:`_rewrite_ttml_to_clock_mode` for the active quick fix); kept so
    the media-time variant can be re-enabled if a downstream player turns
    out to need it.
    """
    def repl(m: re.Match[bytes]) -> bytes:
        try:
            v = float(m.group(2))
        except ValueError:
            return m.group(0)
        new = v - offset_seconds
        # Use 3 decimals — millisecond precision is fine for caption cues
        # and avoids float-formatting churn on the wire.
        return b'%s="%.3fs"' % (m.group(1), new)
    return _TTML_TIME_RE.sub(repl, body)


def _rewrite_ttml_to_clock_mode(body: bytes) -> bytes:
    """Rewrite ``ttp:timeBase="media"`` to ``ttp:timeBase="clock"`` on the
    TTML root and inject ``ttp:clockMode="local"`` when absent.

    The upstream packager emits caption ``begin`` / ``end`` values as Unix
    epoch seconds while declaring ``ttp:timeBase="media"`` — a TTML2 /
    IMSC1 spec violation that prevents standard players from rendering the
    cues against the video media timeline.  Players that support
    clock-mode TTML will, with these two attributes, interpret the
    Unix-epoch values as wall-clock times instead, which is approximately
    correct at the live edge.

    This is the *quick fix* path: rather than rewriting every cue's
    timestamp arithmetic into media time (which still leaves the TTML
    self-inconsistent), we change the TTML's declared time base so the
    upstream's existing Unix-epoch values become semantically valid for
    clock-mode-capable renderers.

    Returns the body unchanged if no ``ttp:timeBase="media"`` attribute is
    present (e.g. on a future packager build that emits conformant TTML).
    """
    new_body, count = _TTML_TIMEBASE_MEDIA_RE.subn(
        rb'\1\2clock\2', body, count=1,
    )
    if not count:
        return body
    if _TTML_CLOCKMODE_RE.search(new_body):
        return new_body
    # Insert ``ttp:clockMode="local"`` immediately after the freshly
    # rewritten ``ttp:timeBase="clock"`` attribute.  Re-finding the exact
    # attribute span yields an unambiguous insertion point regardless of
    # source whitespace or quote style.
    m = re.search(rb'\bttp:timeBase\s*=\s*(["\'])clock\1', new_body)
    if m is None:
        return new_body
    insert_at = m.end()
    return new_body[:insert_at] + b' ttp:clockMode="local"' + new_body[insert_at:]


# ---------------------------------------------------------------------------
# The proxy
# ---------------------------------------------------------------------------

# Short negative-caching TTL for failed manifest fetches (prevents the
# thundering-herd-on-retry problem: after a single upstream failure, all
# waiting coroutines would otherwise race to become the new fetch winner).
NEGATIVE_CACHE_TTL = 0.25  # seconds


class DashProxy:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.streams: dict[str, dict[str, Any]] = {}
        # Client-IP allow-list parsed from `allow` directives in the streams
        # file.  Empty list = no ACL (everyone allowed, historical default).
        self.acl: list[IPRange] = []
        self.session: aiohttp.ClientSession | None = None
        # Bounded LRU cache: url -> (expires_at, status, headers_dict, body)
        self.manifest_cache: OrderedDict[str, tuple[float, int, dict, bytes]] = OrderedDict()
        # Rewrite result cache:
        #   (url, proxy_prefix) -> (expires_at, body, ttml_offset_seconds_or_None)
        # Keyed by proxy_prefix so the same MPD served to clients reaching us
        # via different hostnames each gets a correctly-addressed response.
        # ttml_offset_seconds is the value to subtract from TTML cue
        # begin/end attributes to align text time with video media time.
        self.rewritten_cache: OrderedDict[
            tuple[str, str], tuple[float, bytes, float | None]
        ] = OrderedDict()
        # Singleflight: url -> asyncio.Event (set when the in-flight fetch completes)
        self.in_flight: dict[str, asyncio.Event] = {}
        # Lock guarding reloads of self.streams from parse_streams.
        self._streams_lock = asyncio.Lock()
        # Global metrics
        self.stats = {
            "manifest_hits": 0,
            "manifest_misses": 0,
            "manifest_coalesced": 0,
            "segment_requests": 0,
            "upstream_errors": 0,
            "client_disconnects": 0,
            "reloads": 0,
            "acl_denied": 0,
        }

    # -- Lifecycle ---------------------------------------------------------

    async def setup(self) -> None:
        # Pre-check the streams file before we build the ClientSession so a
        # missing file doesn't leave a dangling session behind when we
        # sys.exit() out of parse_streams.  The session has to exist before
        # _load_streams() because the preflight reachability check runs
        # against it.
        if not os.path.isfile(self.args.streams):
            log.error("streams file not found: %s", self.args.streams)
            sys.exit(1)

        connector = aiohttp.TCPConnector(
            limit=self.args.pool_limit,
            limit_per_host=self.args.pool_limit_per_host,
            enable_cleanup_closed=True,
        )
        timeout = aiohttp.ClientTimeout(
            total=None,
            connect=self.args.connect_timeout,
            sock_connect=self.args.connect_timeout,
            sock_read=self.args.sock_read_timeout,
        )
        self.session = aiohttp.ClientSession(connector=connector, timeout=timeout)

        await self._load_streams()

    async def _preflight_check(
        self,
        streams: list[dict[str, str]],
    ) -> list[dict[str, str]]:
        """Concurrent reachability check against each parsed upstream URL.

        Issues a HEAD (falling back to GET on 405 Method Not Allowed) with
        a short, dedicated timeout.  Streams whose manifests respond with
        HTTP 200 are kept; everything else (404, 5xx, timeout, connection
        refused, DNS failure, ...) is logged as a warning and dropped.
        Run before populating ``self.streams`` so we never serve a route
        whose origin we already know is dead.

        Disabled with ``--no-preflight``.
        """
        if not streams or self.args.no_preflight:
            return streams

        assert self.session is not None
        timeout = aiohttp.ClientTimeout(
            total=self.args.preflight_timeout,
            connect=self.args.preflight_timeout,
            sock_connect=self.args.preflight_timeout,
            sock_read=self.args.preflight_timeout,
        )

        total = len(streams)
        # Width-padded counter so the live log lines align as we go.
        idx_w = len(str(total))

        async def _check(
            s: dict[str, str],
        ) -> tuple[dict[str, str], bool, str]:
            url = s["upstream"]
            try:
                async with self.session.head(
                    url, timeout=timeout, allow_redirects=True,
                ) as r:
                    if r.status == 200:
                        return s, True, "200"
                    # Some origins reject HEAD; retry once with GET so we
                    # don't drop streams just because of method support.
                    if r.status in (405, 501):
                        async with self.session.get(
                            url, timeout=timeout, allow_redirects=True,
                        ) as r2:
                            return s, r2.status == 200, f"GET {r2.status}"
                    return s, False, f"HTTP {r.status}"
            except asyncio.TimeoutError:
                return s, False, "timeout"
            except aiohttp.ClientError as exc:
                return s, False, f"{type(exc).__name__}: {exc}"
            except Exception as exc:  # noqa: BLE001
                return s, False, f"{type(exc).__name__}: {exc}"

        log.info("preflight: checking %d upstream URL(s) (timeout=%.1fs)",
                 total, self.args.preflight_timeout)

        # Run all checks concurrently and log each result as it completes
        # (rather than waiting for the whole batch) so the user sees live
        # progress on startup / SIGHUP reload.
        tasks = [asyncio.create_task(_check(s)) for s in streams]
        ok_results: list[tuple[dict[str, str], str]] = []
        bad_results: list[tuple[dict[str, str], str]] = []
        done_n = 0
        for fut in asyncio.as_completed(tasks):
            s, ok, why = await fut
            done_n += 1
            mark = "\u2713 OK  " if ok else "\u2717 FAIL"
            log.info("preflight [%*d/%d] %s  %-25s %-6s  %s",
                     idx_w, done_n, total, mark,
                     s["label"][:25], why, s["upstream"])
            if ok:
                ok_results.append((s, why))
            else:
                bad_results.append((s, why))

        # One-line tally only \u2014 no trailing OK/FAIL bulk listings,
        # since the per-stream lines above already show every result live
        # while the check runs.
        log.info("preflight summary: %d OK / %d failed (of %d total)",
                 len(ok_results), len(bad_results), total)

        return [s for s, _ in ok_results]

    async def _load_streams(self) -> None:
        """Load or reload the streams file.  Keeps existing semaphores for
        streams whose IDs are unchanged so in-flight requests aren't starved."""
        async with self._streams_lock:
            parsed, allow_ranges = parse_streams(self.args.streams)
            self.acl = allow_ranges
            parsed = await self._preflight_check(parsed)
            new: dict[str, dict[str, Any]] = {}
            for s in parsed:
                existing = self.streams.get(s["id"])
                if existing is not None:
                    # Preserve in-flight semaphore and per-stream stats.
                    s["sem"] = existing["sem"]
                    s["stats"] = existing["stats"]
                else:
                    s["sem"] = asyncio.Semaphore(self.args.per_stream_limit)
                    s["stats"] = {
                        "requests": 0,
                        "errors": 0,
                        "manifest_hits": 0,
                        "manifest_misses": 0,
                        "last_error": None,
                        "last_status": None,
                    }
                new[s["id"]] = s
            self.streams = new

    async def reload(self) -> None:
        """Re-read the streams file (triggered via SIGHUP)."""
        log.info("reloading streams from %s", self.args.streams)
        await self._load_streams()
        # Drop cached manifests / rewrites belonging to removed streams.
        # Simpler and safer than trying to purge selectively.
        self.manifest_cache.clear()
        self.rewritten_cache.clear()
        self.stats["reloads"] += 1
        log.info("reload complete: %d streams", len(self.streams))

    async def close(self) -> None:
        if self.session is not None:
            await self.session.close()

    # -- HTTP handlers -----------------------------------------------------

    def _cors_headers(self) -> dict[str, str]:
        return {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS",
            "Access-Control-Allow-Headers": "*",
            "Access-Control-Expose-Headers": "*",
        }

    def _client_allowed(self, request: web.Request) -> bool:
        """Check the client IP against the allow-list parsed from the streams
        file.  Returns True when no ACL is configured (open by default).

        Uses ``request.remote`` — the direct peer's IP.  If you put the proxy
        behind a reverse proxy / load balancer that rewrites this, you'll
        want to either restore the real client IP at that layer or extend
        this to honour ``X-Forwarded-For`` (not done by default because
        trusting that header without authenticating the upstream proxy is
        a footgun).
        """
        if not self.acl:
            return True
        remote = request.remote
        if not remote:
            return False
        try:
            ip = ipaddress.ip_address(remote)
        except ValueError:
            return False
        ip_int = int(ip)
        ip_ver = ip.version
        return any(
            v == ip_ver and lo <= ip_int <= hi
            for lo, hi, v in self.acl
        )

    def _public_host(self, request: web.Request) -> str:
        """Return the host[:port] to advertise to clients.

        Priority:
          1. ``--advertise-host`` CLI flag (accepts ``host`` or ``host:port``;
             if no port is given, ``--port`` is appended).
          2. ``request.host`` — whatever the client used to reach us.  This
             is the historical behaviour and still the correct default when
             clients connect directly.
        """
        adv = getattr(self.args, "advertise_host", None)
        if not adv:
            return request.host
        # Allow "host" or "host:port".  Bare IPv6 without brackets is
        # rejected — users should pass "[2001:db8::1]" or "[2001:db8::1]:8765".
        if ":" in adv and not adv.startswith("["):
            # host:port form
            return adv
        return f"{adv}:{self.args.port}"

    async def handle_passthrough(self, request: web.Request) -> web.Response:
        """Handle the /<host>:<port>/<path> URL pattern that the ATSC packager
        embeds directly in TTML SegmentTemplate ``media`` attributes.

        The packager at port 7080 generates absolute TTML URLs of the form
        ``http://<proxy-host>:<proxy-port>/<upstream-host>:<upstream-port>/<path>``.
        When ``dash_proxy.py`` is running as that proxy, this route intercepts
        those requests, fetches from the real upstream, adds CORS headers, and
        applies ``_rewrite_ttml_to_clock_mode`` for caption segments.

        Security note: only http is used for upstream; this should be deployed
        in a trusted LAN environment alongside the packager.
        """
        if request.method == "OPTIONS":
            return web.Response(status=204, headers=self._cors_headers())
        if request.method not in ("GET", "HEAD"):
            return web.Response(status=405, text="method not allowed",
                                headers=self._cors_headers())

        upstream = request.match_info["upstream"]   # e.g. "216.49.8.165:7080"
        path = request.match_info.get("path", "")
        qs = request.query_string
        target_url = f"http://{upstream}/{path}"
        if qs:
            target_url += f"?{qs}"

        try:
            assert self.session is not None
            async with self.session.get(target_url) as upstream_resp:
                body = await upstream_resp.read()
                out_headers = self._cors_headers()
                for h in FORWARDED_RESPONSE_HEADERS:
                    if h in upstream_resp.headers:
                        out_headers[h] = upstream_resp.headers[h]

                # TTML caption segments: flip timeBase media→clock so
                # clock-mode-capable players render Unix-epoch cue times.
                if upstream_resp.status == 200 and body and "subtitles.xml" in path:
                    try:
                        body = _rewrite_ttml_to_clock_mode(body)
                    except Exception:
                        log.exception("passthrough TTML rewrite failed: %s", target_url)

                out_headers["Content-Length"] = str(len(body))
                return web.Response(
                    status=upstream_resp.status, body=body, headers=out_headers,
                )
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            return web.Response(status=504, text="upstream timeout",
                                headers=self._cors_headers())
        except Exception as exc:  # noqa: BLE001
            log.exception("passthrough error %s", target_url)
            return web.Response(status=502, text=f"passthrough error: {exc}",
                                headers=self._cors_headers())

    async def handle_config(self, request: web.Request) -> web.Response:
        # Build proxy URLs from --advertise-host if set, else from the
        # actual request host so remote viewers work.
        scheme = request.scheme
        host = self._public_host(request)
        payload = {
            "streams": [
                {
                    "id": s["id"],
                    "label": s["label"],
                    "upstream": s["upstream"],
                    "proxyUrl": f"{scheme}://{host}/proxy/{s['id']}{s['manifest_path']}",
                }
                for s in self.streams.values()
            ],
        }
        return web.json_response(payload, headers=self._cors_headers())

    def _check_stats_auth(self, request: web.Request) -> bool:
        """Enforce --stats-key if set.  Accepts either ``?key=...`` query
        parameter or ``Authorization: Bearer <key>`` header."""
        key = self.args.stats_key
        if not key:
            return True
        presented = request.query.get("key")
        if not presented:
            auth = request.headers.get("Authorization", "")
            if auth.startswith("Bearer "):
                presented = auth[len("Bearer "):].strip()
        return presented == key

    async def handle_stats(self, request: web.Request) -> web.Response:
        if not self._check_stats_auth(request):
            return web.Response(
                status=401, text="unauthorized",
                headers=self._cors_headers(),
            )
        payload = {
            **self.stats,
            "streams": len(self.streams),
            "manifest_cache_entries": len(self.manifest_cache),
            "rewritten_cache_entries": len(self.rewritten_cache),
            "in_flight_manifests": len(self.in_flight),
            "per_stream": {
                sid: {
                    "label": s["label"],
                    **s["stats"],
                }
                for sid, s in self.streams.items()
            },
        }
        return web.json_response(payload, headers=self._cors_headers())

    async def handle_proxy(self, request: web.Request) -> web.StreamResponse:
        if request.method == "OPTIONS":
            return web.Response(status=204, headers=self._cors_headers())
        if request.method not in ("GET", "HEAD"):
            return web.Response(status=405, text="method not allowed",
                                headers=self._cors_headers())

        # Client-IP allow-list (from `allow` directives in dash_streams.txt).
        # Applied to /proxy/<id>/* only — .mpd manifests AND segment fetches.
        # /_config and /_stats remain open (the latter is gated by
        # --stats-key); HTML tools are also unrestricted so an allowed
        # client can still load them.
        if not self._client_allowed(request):
            self.stats["acl_denied"] += 1
            log.warning("acl: denied %s -> %s", request.remote, request.path)
            return web.Response(status=403, text="forbidden",
                                headers=self._cors_headers())

        stream_id = request.match_info["id"]
        path = request.match_info.get("path", "")
        stream = self.streams.get(stream_id)
        if stream is None:
            return web.Response(status=404, text="unknown stream id",
                                headers=self._cors_headers())

        stream["stats"]["requests"] += 1

        # Empty path: redirect to the known manifest path for this stream.
        if not path:
            raise web.HTTPFound(
                location=f"/proxy/{stream_id}{stream['manifest_path']}",
                headers=self._cors_headers(),
            )

        # Defend against path traversal: a crafted request like
        # /proxy/<id>/../etc/passwd would otherwise resolve via urljoin to
        # http://origin/etc/passwd, letting a client reach arbitrary paths
        # on the upstream through us.
        if ".." in path.split("/"):
            return web.Response(status=400, text="invalid path",
                                headers=self._cors_headers())

        # If the path encodes an upstream host:port (e.g. the packager
        # embeds "216.49.8.165:7080/probe_id/..."), reconstruct the URL
        # directly.  urljoin() treats leading digits as a relative path and
        # appends after base_url, doubling the address to
        # "…:7080/216.49.8.165:7080/…" which always 404s.
        if _HOST_PORT_PATH_RE.match(path):
            target_url = f"http://{path}"
        else:
            target_url = urljoin(stream["segment_base"] + "/", path.lstrip("/"))
        if request.query_string:
            target_url += f"?{request.query_string}"

        if path.endswith(".mpd"):
            return await self._proxy_manifest(request, stream, target_url)
        return await self._proxy_segment(request, stream, target_url)

    # -- Manifest path (cached + singleflight + BaseURL rewrite) ----------

    async def _proxy_manifest(
        self,
        request: web.Request,
        stream: dict[str, Any],
        target_url: str,
    ) -> web.Response:
        status, headers, body = await self._get_manifest_coalesced(stream, target_url)

        out_headers = self._cors_headers()
        for h in FORWARDED_RESPONSE_HEADERS:
            if h in headers:
                out_headers[h] = headers[h]

        # HEAD: send headers only (skip the rewrite cost entirely).  The
        # explicit Content-Length reflects the body size we *would* return.
        # Cache-Control is still set to our own TTL for consistency with
        # the GET path so clients revalidate on the same schedule.
        if request.method == "HEAD":
            if status == 200:
                out_headers["Cache-Control"] = (
                    f"public, max-age={max(1, int(self.args.manifest_ttl))}"
                )
            out_headers["Content-Length"] = str(len(body))
            return web.Response(status=status, headers=out_headers)

        # Only rewrite on a normal 200.  A 206 Partial Content, 304 Not
        # Modified, or error body must be passed through untouched — rewriting
        # would invalidate byte ranges and corrupt conditional responses.
        # (FORWARDED_RESPONSE_HEADERS drops Content-Length for the streaming
        # segment path; the manifest path is buffered so we set it explicitly
        # after any rewrite.)
        if status == 200 and body:
            proxy_prefix = f"{request.scheme}://{request.host}/proxy/{stream['id']}/"
            rewritten = self._get_rewritten(stream, target_url, proxy_prefix, body)
            # Replace upstream Cache-Control with something coherent with our
            # own TTL (2 s by default).  Avoids upstream 'no-cache' confusing
            # clients about our actual caching behaviour.
            out_headers["Cache-Control"] = (
                f"public, max-age={max(1, int(self.args.manifest_ttl))}"
            )
            out_headers["Content-Length"] = str(len(rewritten))
            return web.Response(status=status, body=rewritten, headers=out_headers)

        out_headers["Content-Length"] = str(len(body))
        return web.Response(status=status, body=body, headers=out_headers)

    def _get_rewritten(
        self, stream: dict[str, Any],
        target_url: str, proxy_prefix: str, body: bytes,
    ) -> bytes:
        """Return the rewritten MPD body, serving from the rewrite cache when
        possible.  Keyed by ``(target_url, proxy_prefix)`` so requests arriving
        via different client-visible hostnames each get correct URLs.

        Side effect: stores the TTML alignment offset (in seconds) on
        ``stream['ttml_offset_seconds']`` so the segment-serving path can
        apply the same correction to TTML cue begin/end attributes.
        """
        key = (target_url, proxy_prefix)
        now = time.monotonic()
        cached = self.rewritten_cache.get(key)
        if cached is not None and cached[0] > now:
            self.rewritten_cache.move_to_end(key)
            _, rewritten, ttml_offset = cached
            if ttml_offset is not None:
                stream["ttml_offset_seconds"] = ttml_offset
            return rewritten
        try:
            rewritten, ttml_offset = _rewrite_mpd_base_urls(body, proxy_prefix)
        except Exception:
            log.exception("MPD rewrite failed for %s; serving original",
                          target_url)
            rewritten, ttml_offset = body, None
        if ttml_offset is not None:
            stream["ttml_offset_seconds"] = ttml_offset
        self.rewritten_cache[key] = (
            now + self.args.manifest_ttl, rewritten, ttml_offset,
        )
        self.rewritten_cache.move_to_end(key)
        while len(self.rewritten_cache) > self.args.manifest_cache_max:
            self.rewritten_cache.popitem(last=False)
        return rewritten

    async def _get_manifest_coalesced(
        self,
        stream: dict[str, Any],
        url: str,
    ) -> tuple[int, dict[str, str], bytes]:
        """Fetch an MPD with singleflight coalescing.

        On upstream failure, a short negative-cache entry is recorded so
        waiters don't stampede the origin with simultaneous retries.
        """
        # Retry in a bounded loop: if we wake from a singleflight wait and
        # the cache entry is still absent (e.g. winner crashed), we try to
        # join the *next* in-flight event rather than all becoming new
        # winners simultaneously.
        for _ in range(3):
            now = time.monotonic()
            cached = self.manifest_cache.get(url)
            if cached is not None and cached[0] > now:
                self.manifest_cache.move_to_end(url)
                self.stats["manifest_hits"] += 1
                stream["stats"]["manifest_hits"] += 1
                return cached[1], cached[2], cached[3]

            event = self.in_flight.get(url)
            if event is not None:
                self.stats["manifest_coalesced"] += 1
                await event.wait()
                continue  # re-check cache / next in-flight event

            # We are the winner.
            event = asyncio.Event()
            self.in_flight[url] = event
            self.stats["manifest_misses"] += 1
            stream["stats"]["manifest_misses"] += 1
            try:
                async with stream["sem"]:
                    assert self.session is not None
                    async with self.session.get(url) as resp:
                        body = await resp.read()
                        hdrs = dict(resp.headers)
                        stream["stats"]["last_status"] = resp.status
                        ttl = (self.args.manifest_ttl if resp.status == 200
                               else NEGATIVE_CACHE_TTL)
                        self.manifest_cache[url] = (
                            time.monotonic() + ttl, resp.status, hdrs, body,
                        )
                        self.manifest_cache.move_to_end(url)
                        while len(self.manifest_cache) > self.args.manifest_cache_max:
                            self.manifest_cache.popitem(last=False)
                        return resp.status, hdrs, body
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.stats["upstream_errors"] += 1
                stream["stats"]["errors"] += 1
                stream["stats"]["last_error"] = str(exc)
                # Negative-cache the failure so waiters fail fast and don't
                # stampede the origin on retry.
                self.manifest_cache[url] = (
                    time.monotonic() + NEGATIVE_CACHE_TTL, 502, {}, b"",
                )
                raise
            finally:
                self.in_flight.pop(url, None)
                event.set()

        # Shouldn't reach here except pathologically — surface an error.
        raise RuntimeError(f"manifest fetch retried too many times: {url}")

    # -- Segment path (straight streaming) ---------------------------------

    async def _proxy_segment(
        self,
        request: web.Request,
        stream: dict[str, Any],
        target_url: str,
    ) -> web.StreamResponse:
        """Proxy a non-manifest (segment / subtitle / init) request.

        Streams the upstream body straight into the client response in
        fixed-size chunks, never buffering the whole segment in memory.
        Handles client disconnects (seek / channel change / tab close) as
        a normal event rather than an error.
        """
        self.stats["segment_requests"] += 1

        # TTML caption segments need rewriting because the upstream
        # packager emits cue begin/end as Unix-epoch seconds under
        # ``ttp:timeBase="media"``, which no standard player aligns to
        # video media time.  Quick-fix path flips the TTML declaration to
        # ``ttp:timeBase="clock"`` + ``ttp:clockMode="local"`` so
        # clock-mode-capable renderers interpret the existing Unix-epoch
        # values as wall-clock times.  The presence of an offset (computed
        # at MPD-rewrite time) is the "this stream has the broken TTML"
        # signal that gates the rewrite.
        ttml_offset = stream.get("ttml_offset_seconds")
        if (ttml_offset is not None
                and request.method != "HEAD"
                and "subtitles.xml" in request.path):
            return await self._proxy_ttml(request, stream, target_url, ttml_offset)

        req_headers = {
            h: request.headers[h]
            for h in FORWARDED_REQUEST_HEADERS
            if h in request.headers
        }

        method = request.method  # GET or HEAD

        try:
            async with stream["sem"]:
                assert self.session is not None
                async with self.session.request(
                    method, target_url, headers=req_headers,
                ) as upstream:
                    stream["stats"]["last_status"] = upstream.status
                    out_headers = self._cors_headers()
                    for h in FORWARDED_RESPONSE_HEADERS:
                        if h in upstream.headers:
                            out_headers[h] = upstream.headers[h]

                    # Advertise range support for media even if upstream omits it.
                    ct = upstream.headers.get("Content-Type", "")
                    if ("Accept-Ranges" not in out_headers
                            and ct.startswith(MEDIA_CONTENT_TYPE_PREFIXES)):
                        out_headers["Accept-Ranges"] = "bytes"

                    response = web.StreamResponse(
                        status=upstream.status, headers=out_headers,
                    )
                    # Cover prepare(), the streaming loop, and write_eof()
                    # under one client-disconnect handler.  Client can drop
                    # at any of these points (seek / channel change / tab
                    # close) and aiohttp will raise ConnectionResetError
                    # ("Cannot write to closing transport") from any of them.
                    try:
                        await response.prepare(request)
                        if method == "HEAD":
                            await response.write_eof()
                        else:
                            async for chunk in upstream.content.iter_chunked(
                                self.args.chunk_size,
                            ):
                                await response.write(chunk)
                            await response.write_eof()
                    except asyncio.CancelledError:
                        # Propagate cancellation on server shutdown; we must
                        # NOT swallow it or the event loop can't exit cleanly.
                        raise
                    except (ConnectionResetError,
                            aiohttp.ClientConnectionError):
                        # Normal client disconnect (seek / channel change).
                        self.stats["client_disconnects"] += 1
                    return response

        except asyncio.CancelledError:
            raise
        except (ConnectionResetError, aiohttp.ClientConnectionError):
            # Client dropped before we even got to response handling.
            self.stats["client_disconnects"] += 1
            return web.Response(status=499, headers=self._cors_headers())
        except aiohttp.ClientResponseError as exc:
            self.stats["upstream_errors"] += 1
            stream["stats"]["errors"] += 1
            stream["stats"]["last_error"] = str(exc)
            return web.Response(
                status=exc.status, text=str(exc),
                headers=self._cors_headers(),
            )
        except asyncio.TimeoutError:
            self.stats["upstream_errors"] += 1
            stream["stats"]["errors"] += 1
            stream["stats"]["last_error"] = "upstream timeout"
            return web.Response(
                status=504, text="upstream timeout",
                headers=self._cors_headers(),
            )
        except Exception as exc:  # noqa: BLE001
            self.stats["upstream_errors"] += 1
            stream["stats"]["errors"] += 1
            stream["stats"]["last_error"] = str(exc)
            # Use log.exception to capture a traceback for unknown faults —
            # makes root-cause analysis possible without reproducing.
            log.exception("proxy error %s", target_url)
            return web.Response(
                status=502, text=f"proxy error: {exc}",
                headers=self._cors_headers(),
            )

    async def _proxy_ttml(
        self,
        request: web.Request,
        stream: dict[str, Any],
        target_url: str,
        ttml_offset_seconds: float,  # noqa: ARG002 - retained for symmetry / future use
    ) -> web.Response:
        """Fetch a TTML caption segment from upstream, flip its declared
        time base from ``media`` to ``clock`` (adding ``clockMode="local"``
        when missing), and serve the result as a regular (buffered)
        response.

        Buffered rather than streamed because the body is small (typically
        a few KB per 2-second segment) and we need to mutate it in place
        before sending.  The ``ttml_offset_seconds`` argument is unused on
        the active path but retained so the previous media-time cue
        rewrite can be reinstated without changing the call signature.
        """
        req_headers = {
            h: request.headers[h]
            for h in FORWARDED_REQUEST_HEADERS
            if h in request.headers
        }
        try:
            async with stream["sem"]:
                assert self.session is not None
                async with self.session.get(
                    target_url, headers=req_headers,
                ) as upstream:
                    body = await upstream.read()
                    stream["stats"]["last_status"] = upstream.status
                    out_headers = self._cors_headers()
                    for h in FORWARDED_RESPONSE_HEADERS:
                        if h in upstream.headers:
                            out_headers[h] = upstream.headers[h]
                    if upstream.status == 200 and body:
                        try:
                            body = _rewrite_ttml_to_clock_mode(body)
                        except Exception:
                            log.exception(
                                "TTML rewrite failed for %s; serving original",
                                target_url,
                            )
                    out_headers["Content-Length"] = str(len(body))
                    return web.Response(
                        status=upstream.status, body=body, headers=out_headers,
                    )
        except asyncio.CancelledError:
            raise
        except (ConnectionResetError, aiohttp.ClientConnectionError):
            self.stats["client_disconnects"] += 1
            return web.Response(status=499, headers=self._cors_headers())
        except aiohttp.ClientResponseError as exc:
            self.stats["upstream_errors"] += 1
            stream["stats"]["errors"] += 1
            stream["stats"]["last_error"] = str(exc)
            return web.Response(
                status=exc.status, text=str(exc),
                headers=self._cors_headers(),
            )
        except asyncio.TimeoutError:
            self.stats["upstream_errors"] += 1
            stream["stats"]["errors"] += 1
            stream["stats"]["last_error"] = "upstream timeout (ttml)"
            return web.Response(
                status=504, text="upstream timeout",
                headers=self._cors_headers(),
            )
        except Exception as exc:  # noqa: BLE001
            self.stats["upstream_errors"] += 1
            stream["stats"]["errors"] += 1
            stream["stats"]["last_error"] = str(exc)
            log.exception("ttml proxy error %s", target_url)
            return web.Response(
                status=502, text=f"ttml proxy error: {exc}",
                headers=self._cors_headers(),
            )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="DASH multi-proxy (async, scaled)")
    p.add_argument("--streams", default=DEFAULT_STREAMS_FILE)
    p.add_argument("--port", type=int, default=DEFAULT_PORT)
    p.add_argument("--bind", default=DEFAULT_BIND,
                   help="Local interface to listen on "
                        "(0.0.0.0 = all interfaces; default)")
    p.add_argument("--advertise-host", default=None,
                   help="Host/IP to advertise to clients in /_config "
                        "proxyUrls and the startup banner. Accepts 'host' "
                        "or 'host:port'. If omitted, request.host is used "
                        "(whatever hostname the client connected to).")
    p.add_argument("--manifest-ttl", type=float, default=DEFAULT_MANIFEST_TTL,
                   help="Seconds to cache MPDs")
    p.add_argument("--manifest-cache-max", type=int,
                   default=DEFAULT_MANIFEST_CACHE_MAX,
                   help="Max entries in manifest LRU")
    p.add_argument("--per-stream-limit", type=int,
                   default=DEFAULT_PER_STREAM_LIMIT,
                   help="Max concurrent upstream requests per stream")
    p.add_argument("--pool-limit", type=int, default=DEFAULT_POOL_LIMIT,
                   help="Global aiohttp connector limit")
    p.add_argument("--pool-limit-per-host", type=int,
                   default=DEFAULT_POOL_LIMIT_PER_HOST)
    p.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE)
    p.add_argument("--connect-timeout", type=float,
                   default=DEFAULT_TIMEOUT_CONNECT)
    p.add_argument("--sock-read-timeout", type=float,
                   default=DEFAULT_TIMEOUT_SOCK_READ)
    p.add_argument("--preflight-timeout", type=float,
                   default=DEFAULT_PREFLIGHT_TIMEOUT,
                   help="Per-URL HTTP timeout for the startup/reload "
                        "reachability check (seconds)")
    p.add_argument("--no-preflight", action="store_true",
                   help="Skip the upstream reachability check at "
                        "startup/reload (load all parsed streams).")
    p.add_argument("--nofile", type=int, default=8192,
                   help="Attempt to raise RLIMIT_NOFILE to this value")
    p.add_argument("--access-log", action="store_true",
                   help="Enable per-request access logging (off by default)")
    p.add_argument("--stats-every", type=float, default=10.0,
                   help="Log a one-line stats summary every N seconds "
                        "(default 10, set 0 to disable)")
    p.add_argument("--stats-key", default=None,
                   help="If set, /_stats requires ?key=... or "
                        "`Authorization: Bearer <key>`")
    p.add_argument("-v", "--verbose", action="store_true")
    p.add_argument("--top", nargs="?", const="",
                   help="Run live stats TUI against a running proxy "
                        "(default: http://127.0.0.1:<port>). Press 'q' to quit.")
    p.add_argument("--top-interval", type=float, default=1.0,
                   help="Refresh interval for --top (seconds)")
    return p


def _raise_fd_limit(target: int) -> None:
    # Windows has no equivalent of RLIMIT_NOFILE (the CRT cap is 8192 and
    # winsock connections aren't counted against it).  Silently skip.
    if resource is None:
        return
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft >= target:
            log.info("RLIMIT_NOFILE already %d (target %d)", soft, target)
            return
        new_soft = min(target, hard)
        resource.setrlimit(resource.RLIMIT_NOFILE, (new_soft, hard))
        final_soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
        log.info("raised RLIMIT_NOFILE: soft %d -> %d (hard %d)",
                 soft, final_soft, hard)
        if final_soft < target:
            log.warning("RLIMIT_NOFILE capped at hard limit %d (< target %d)",
                        final_soft, target)
    except (ValueError, OSError) as exc:
        log.warning("could not raise RLIMIT_NOFILE: %s", exc)


def _maybe_install_uvloop() -> None:
    try:
        import uvloop  # type: ignore
        asyncio.set_event_loop_policy(uvloop.EventLoopPolicy())
        log.info("using uvloop event loop")
    except ImportError:
        pass


def _iprange_str(lo: int, hi: int, version: int) -> str:
    """Pretty-print an IP range for the banner.

    Single IP -> "1.2.3.4"; same /24 collapses to "1.2.3.4-5" shorthand.
    """
    cls = ipaddress.IPv4Address if version == 4 else ipaddress.IPv6Address
    lo_a = cls(lo)
    hi_a = cls(hi)
    if lo == hi:
        return str(lo_a)
    if version == 4:
        lo_octets = str(lo_a).split(".")
        hi_octets = str(hi_a).split(".")
        if lo_octets[:3] == hi_octets[:3]:
            return f"{lo_a}-{hi_octets[3]}"
    return f"{lo_a}-{hi_a}"


def _banner_host(args: argparse.Namespace) -> str:
    """Choose the host[:port] shown in banner URLs.

    Priority:
      1. ``--advertise-host`` (appending ``--port`` if no port given).
      2. ``--bind`` if it's a concrete interface (not 0.0.0.0 / :: / *).
      3. ``127.0.0.1`` fallback so the printed URLs are actually clickable.
    """
    adv = args.advertise_host
    if adv:
        if ":" in adv and not adv.startswith("["):
            return adv
        return f"{adv}:{args.port}"
    bind = args.bind
    if bind in ("0.0.0.0", "::", "*", ""):
        return f"127.0.0.1:{args.port}"
    return f"{bind}:{args.port}"


def _print_banner(args: argparse.Namespace, proxy: "DashProxy") -> None:
    """Print a human-readable banner after startup."""
    base = f"http://{_banner_host(args)}"
    listen = f"{args.bind}:{args.port}"
    upstream_bases = sorted({s["base_url"] for s in proxy.streams.values()})

    lines: list[str] = ["  DASH multi-proxy", ""]
    for up in upstream_bases:
        lines.append(f"  {base}/proxy/<id>  ->  {up}")
    if proxy.acl:
        acl_str = ", ".join(
            _iprange_str(lo, hi, v) for lo, hi, v in proxy.acl
        )
    else:
        acl_str = "(open \u2014 no `allow` directives in streams file)"
    lines += [
        "",
        f"  Listen:  {listen}",
        f"  Advertise: {args.advertise_host or '(request.host)'}",
        f"  Config:  {base}/_config",
        f"  Stats:   {base}/_stats",
        f"  Streams: {len(proxy.streams)} loaded",
        f"  ACL:     {acl_str}",
        f"  Timeout: {args.sock_read_timeout}s (read) / {args.connect_timeout}s (connect)",
        "  Ctrl-C to stop",
    ]
    width = max(len(line) for line in lines) + 2
    bar = "+" + "-" * width + "+"
    print()
    print(bar)
    for line in lines:
        print("|" + line + " " * max(0, width - len(line)) + "|")
    print(bar)
    print()

    label_width = max((len(s["label"]) for s in proxy.streams.values()), default=0)
    for s in proxy.streams.values():
        manifest = s["manifest_path"].split("?", 1)[0]
        print(f"  {s['label']:<{label_width}}  {base}/proxy/{s['id']}{manifest}")
    print()


async def _stats_ticker(proxy: "DashProxy", interval: float) -> None:
    """Periodically log a compact stats summary line.  Rates are deltas
    since the previous tick so the numbers reflect recent traffic, not
    lifetime totals."""
    prev: dict[str, int] = {}
    prev_t = 0.0
    try:
        while True:
            await asyncio.sleep(interval)
            now = time.monotonic()
            dt = (now - prev_t) if prev_t else 0.0
            s = proxy.stats

            def _rate(key: str) -> str:
                if not dt:
                    return "-"
                r = (s[key] - prev.get(key, s[key])) / dt
                return f"{r:.1f}/s"

            log.info(
                "stats  streams=%d  mpd hit=%d(%s) miss=%d(%s) coa=%d(%s)  "
                "seg=%d(%s)  err=%d  disc=%d  cache=%d  inflight=%d",
                len(proxy.streams),
                s["manifest_hits"],       _rate("manifest_hits"),
                s["manifest_misses"],     _rate("manifest_misses"),
                s["manifest_coalesced"],  _rate("manifest_coalesced"),
                s["segment_requests"],    _rate("segment_requests"),
                s["upstream_errors"],
                s["client_disconnects"],
                len(proxy.manifest_cache),
                len(proxy.in_flight),
            )
            prev = dict(s)
            prev_t = now
    except asyncio.CancelledError:
        raise


async def _run(args: argparse.Namespace) -> None:
    proxy = DashProxy(args)
    await proxy.setup()

    async def _wrap_cors_endpoint(request: web.Request,
                                  handler) -> web.Response:
        """Serve CORS preflight and GET/HEAD for /_config and /_stats."""
        if request.method == "OPTIONS":
            return web.Response(status=204, headers=proxy._cors_headers())
        if request.method not in ("GET", "HEAD"):
            return web.Response(status=405, headers=proxy._cors_headers())
        return await handler(request)

    @web.middleware
    async def _log_client_ip(request: web.Request, handler):
        """DEBUG: log every incoming request's source IP, method, path,
        and response status.  Helps diagnose ACL / connectivity issues by
        showing exactly what IP the proxy sees for each connection
        (regardless of whether the request is later allowed, denied, 404'd,
        etc.).  Also logs the X-Forwarded-For header when present so you
        can spot reverse-proxy / NAT situations.
        """
        remote = request.remote or "-"
        xff = request.headers.get("X-Forwarded-For")
        xff_str = f" xff={xff}" if xff else ""
        peer_port = ""
        try:
            peer = request.transport.get_extra_info("peername") if request.transport else None
            if peer and len(peer) >= 2:
                peer_port = f":{peer[1]}"
        except Exception:
            pass
        try:
            response = await handler(request)
            status = getattr(response, "status", "?")
            log.info("req  src=%s%s%s  %s %s  -> %s",
                     remote, peer_port, xff_str,
                     request.method, request.path_qs, status)
            return response
        except web.HTTPException as exc:
            log.info("req  src=%s%s%s  %s %s  -> %s (HTTPException)",
                     remote, peer_port, xff_str,
                     request.method, request.path_qs, exc.status)
            raise
        except Exception:
            log.exception("req  src=%s%s%s  %s %s  -> 500 (unhandled)",
                          remote, peer_port, xff_str,
                          request.method, request.path_qs)
            raise

    app = web.Application(middlewares=[_log_client_ip])
    app.router.add_route(
        "*", "/_config",
        lambda r: _wrap_cors_endpoint(r, proxy.handle_config),
    )
    app.router.add_route(
        "*", "/_stats",
        lambda r: _wrap_cors_endpoint(r, proxy.handle_stats),
    )
    app.router.add_route("*", "/proxy/{id}/{path:.*}", proxy.handle_proxy)

    # Passthrough handler for the packager's /<host>:<port>/<path> TTML URL
    # pattern.  Registered AFTER /proxy/ so it never shadows that route.
    app.router.add_route(
        "*",
        "/{upstream:[^/]+:[0-9]+}/{path:.*}",
        proxy.handle_passthrough,
    )

    # Serve the HTML monitoring tools from the same directory as this script.
    # When frozen with PyInstaller, __file__ points inside the bundle, but
    # the HTML files live next to the exe (they are user-editable assets),
    # so we resolve from sys.executable in that case.
    # .txt files are excluded intentionally — dash_streams.txt contains
    # internal host addresses and should not be browser-readable.
    if getattr(sys, "frozen", False):
        _base_dir = os.path.dirname(os.path.abspath(sys.executable))
    else:
        _base_dir = os.path.dirname(os.path.abspath(__file__))

    async def _serve_static(request: web.Request) -> web.Response:
        filename = request.match_info.get("filename", "dash_wall.html")
        if not filename:
            filename = "dash_wall.html"
        # Path traversal guard — reject anything with directory separators
        if ".." in filename or "/" in filename or "\\" in filename:
            return web.Response(status=403, text="forbidden",
                                headers=proxy._cors_headers())
        if not filename.endswith(".html"):
            return web.Response(status=403, text="forbidden",
                                headers=proxy._cors_headers())
        filepath = os.path.realpath(os.path.join(_base_dir, filename))
        if not filepath.startswith(_base_dir + os.sep):
            return web.Response(status=403, text="forbidden",
                                headers=proxy._cors_headers())
        if not os.path.isfile(filepath):
            return web.Response(status=404, text=f"not found: {filename}",
                                headers=proxy._cors_headers())
        with open(filepath, "rb") as fh:
            body = fh.read()
        headers = {**proxy._cors_headers(),
                   "Content-Type": "text/html; charset=utf-8"}
        return web.Response(body=body, headers=headers)

    async def _serve_root(request: web.Request) -> web.Response:
        request.match_info["filename"] = "dash_wall.html"
        return await _serve_static(request)

    app.router.add_get("/", _serve_root)
    app.router.add_get(r"/{filename:.+\.html}", _serve_static)

    runner = web.AppRunner(
        app, access_log=(log if args.access_log else None),
    )
    await runner.setup()
    site = web.TCPSite(runner, args.bind, args.port)
    try:
        await site.start()
    except OSError as exc:
        # Port bind failure (e.g. another proxy already running).  Clean up
        # the aiohttp session we pre-created so we don't get
        # "Unclosed client session" warnings on the way out.
        await runner.cleanup()
        await proxy.close()
        # errno 48 = macOS EADDRINUSE, 98 = Linux, 10048 = Windows WSAEADDRINUSE.
        if (exc.errno in (48, 98, 10048)
                or "address already in use" in str(exc).lower()
                or "only one usage of each socket address" in str(exc).lower()):
            if os.name == "nt":
                hint = (
                    f'find it with:  netstat -ano ^| findstr :{args.port}'
                    f'   then:  taskkill /PID <pid> /F'
                )
            else:
                hint = f"stop it with:  kill $(lsof -ti :{args.port})"
            log.error("port %d is already in use on %s \u2014 is another "
                      "dash_proxy running?  %s",
                      args.port, args.bind, hint)
        else:
            log.error("bind failed: %s", exc)
        sys.exit(1)

    _print_banner(args, proxy)

    # Optional periodic stats summary in this same terminal.
    stats_task: asyncio.Task | None = None
    if args.stats_every > 0:
        stats_task = asyncio.create_task(
            _stats_ticker(proxy, args.stats_every)
        )

    # Wait for shutdown signal.  SIGHUP triggers a streams-file reload.
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            # Windows: fall back to default KeyboardInterrupt behavior.
            pass
    try:
        loop.add_signal_handler(
            signal.SIGHUP,
            lambda: asyncio.create_task(proxy.reload()),
        )
    except (AttributeError, NotImplementedError):
        # SIGHUP is unavailable on Windows.
        pass

    try:
        await stop.wait()
    finally:
        log.info("shutting down...")
        if stats_task is not None:
            stats_task.cancel()
            try:
                await stats_task
            except (asyncio.CancelledError, Exception):
                pass
        await runner.cleanup()
        await proxy.close()
        log.info("stopped.")


# ---------------------------------------------------------------------------
# Live stats TUI ("--top" mode)
# ---------------------------------------------------------------------------

def _fmt_int(n: int) -> str:
    if n >= 1_000_000:
        return f"{n/1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n/1_000:.1f}k"
    return str(n)


def _fmt_rate(delta: float, dt: float) -> str:
    if dt <= 0:
        return "  -  "
    r = delta / dt
    if r < 0.05:
        return "  -  "
    if r >= 100:
        return f"{r:4.0f}/s"
    return f"{r:4.1f}/s"


def _fmt_uptime(secs: float) -> str:
    s = int(secs)
    h, r = divmod(s, 3600)
    m, s = divmod(r, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def _tui_loop(stdscr, base_url: str, interval: float) -> None:
    curses.curs_set(0)
    stdscr.nodelay(True)
    curses.start_color()
    curses.use_default_colors()
    curses.init_pair(1, curses.COLOR_GREEN,  -1)  # ok
    curses.init_pair(2, curses.COLOR_YELLOW, -1)  # warn / activity
    curses.init_pair(3, curses.COLOR_RED,    -1)  # error
    curses.init_pair(4, curses.COLOR_CYAN,   -1)  # label
    curses.init_pair(5, curses.COLOR_WHITE,  -1)  # header
    C_OK, C_WARN, C_ERR, C_LBL, C_HDR = (
        curses.color_pair(1), curses.color_pair(2), curses.color_pair(3),
        curses.color_pair(4), curses.color_pair(5) | curses.A_BOLD,
    )

    prev: dict[str, Any] = {}
    prev_t = 0.0
    start_t = time.monotonic()
    last_err = ""

    while True:
        stdscr.erase()
        h, w = stdscr.getmaxyx()
        now = time.monotonic()
        try:
            with urllib.request.urlopen(base_url + "/_stats", timeout=2) as r:
                snap = json.loads(r.read().decode())
            last_err = ""
        except (urllib.error.URLError, OSError, ValueError) as exc:
            last_err = f"stats error: {exc}"
            snap = None

        # Header line.
        uptime = _fmt_uptime(now - start_t)
        hdr = f" DASH proxy @ {base_url}   uptime {uptime}   every {interval:g}s   q to quit "
        stdscr.addnstr(0, 0, hdr.ljust(w)[:w], w, C_HDR)

        if snap is None:
            stdscr.addnstr(2, 2, last_err, w - 4, C_ERR)
            stdscr.refresh()
            if _tui_should_quit(stdscr, interval):
                return
            continue

        dt = (now - prev_t) if prev_t else 0.0

        # Totals.
        g = snap
        mh = g["manifest_hits"]
        mm_ = g["manifest_misses"]
        mc = g["manifest_coalesced"]
        seg = g["segment_requests"]
        ue = g["upstream_errors"]
        cd = g["client_disconnects"]
        rl = g["reloads"]
        cache = g["manifest_cache_entries"]
        inf = g["in_flight_manifests"]

        def _d(key: str) -> float:
            return g[key] - prev.get(key, g[key])

        def _pair(a: int, key: str) -> str:
            rate = _fmt_rate(_d(key), dt) if prev else "  -  "
            return f"{_fmt_int(a):>6}  {rate}"

        totals = (
            f" Streams: {len(snap['per_stream']):<3d}  "
            f"cache {cache:<4d}  inflight {inf:<3d}  reloads {rl}"
        )
        stdscr.addnstr(1, 0, totals[:w], w, C_LBL)

        row = 3
        stdscr.addnstr(row, 0,
                       "  manifest hits     " + _pair(mh, "manifest_hits"),
                       w, C_OK)
        row += 1
        stdscr.addnstr(row, 0,
                       "  manifest misses   " + _pair(mm_, "manifest_misses"),
                       w, C_WARN if _d("manifest_misses") > 0 else 0)
        row += 1
        stdscr.addnstr(row, 0,
                       "  coalesced         " + _pair(mc, "manifest_coalesced"),
                       w, C_OK)
        row += 1
        stdscr.addnstr(row, 0,
                       "  segment requests  " + _pair(seg, "segment_requests"),
                       w, 0)
        row += 1
        stdscr.addnstr(row, 0,
                       "  upstream errors   " + _pair(ue, "upstream_errors"),
                       w, C_ERR if _d("upstream_errors") > 0 else 0)
        row += 1
        stdscr.addnstr(row, 0,
                       "  client disconn.   " + _pair(cd, "client_disconnects"),
                       w, C_WARN if _d("client_disconnects") > 0 else 0)
        row += 2

        # Per-stream table header.
        hdr_cols = (
            f"{'ID':<9} {'LABEL':<14} {'REQ':>7} {'REQ/s':>7} "
            f"{'ERR':>5} {'MHIT':>6} {'MMISS':>6} {'STATUS':>6}   LAST ERROR"
        )
        stdscr.addnstr(row, 0, hdr_cols[:w], w, C_HDR)
        row += 1

        # Sort by recent request rate (most-active first).
        per = snap["per_stream"]
        prev_per = prev.get("per_stream", {}) if prev else {}

        def _stream_rate(sid: str) -> float:
            if not dt:
                return 0.0
            p = prev_per.get(sid, {})
            return (per[sid]["requests"] - p.get("requests", per[sid]["requests"])) / dt

        for sid in sorted(per.keys(),
                          key=lambda s: (-_stream_rate(s), per[s]["label"])):
            if row >= h - 1:
                break
            s = per[sid]
            rate = _stream_rate(sid)
            rate_s = f"{rate:5.1f}" if rate > 0 else "  -  "
            err_color = (C_ERR if s["errors"] > 0 else 0)
            status = s["last_status"]
            status_s = str(status) if status is not None else "—"
            status_color = (
                C_OK if status and 200 <= status < 300
                else C_WARN if status and 300 <= status < 400
                else C_ERR if status else 0
            )
            last_err_txt = (s.get("last_error") or "")[:max(0, w - 70)]

            line_left = (
                f"{sid:<9} {s['label'][:14]:<14} "
                f"{_fmt_int(s['requests']):>7} {rate_s:>7} "
                f"{_fmt_int(s['errors']):>5} "
                f"{_fmt_int(s['manifest_hits']):>6} "
                f"{_fmt_int(s['manifest_misses']):>6} "
            )
            stdscr.addnstr(row, 0, line_left[:w], w, 0)
            stdscr.addnstr(row, len(line_left),
                           f"{status_s:>6}"[:max(0, w - len(line_left))],
                           max(0, w - len(line_left)), status_color)
            off = len(line_left) + 6
            if last_err_txt and off + 3 < w:
                stdscr.addnstr(row, off, "   " + last_err_txt,
                               max(0, w - off), err_color)
            row += 1

        # Footer on the last line.  Curses raises if you write into the
        # bottom-right-most cell because the implicit cursor advance wraps,
        # so we cap the width at w-1 and swallow any residual error.
        if row < h - 1 and w > 1:
            footer = " press q to quit ".ljust(w - 1)[:w - 1]
            try:
                stdscr.addnstr(h - 1, 0, footer, w - 1, C_HDR)
            except curses.error:
                pass

        try:
            stdscr.refresh()
        except curses.error:
            pass
        prev = snap
        prev_t = now

        if _tui_should_quit(stdscr, interval):
            return


def _tui_should_quit(stdscr, interval: float) -> bool:
    """Sleep ``interval`` seconds while watching for 'q' / Ctrl-C."""
    end = time.monotonic() + interval
    while True:
        remaining = end - time.monotonic()
        if remaining <= 0:
            return False
        try:
            ch = stdscr.getch()
        except KeyboardInterrupt:
            return True
        if ch in (ord("q"), ord("Q"), 27):  # q / Q / Esc
            return True
        if ch == curses.KEY_RESIZE:
            return False
        time.sleep(min(0.1, remaining))


def _run_top(args: argparse.Namespace) -> None:
    base = args.top or f"http://127.0.0.1:{args.port}"
    base = base.rstrip("/")
    if not base.startswith("http://") and not base.startswith("https://"):
        base = "http://" + base
    try:
        curses.wrapper(_tui_loop, base, args.top_interval)
    except KeyboardInterrupt:
        pass


def _install_windowed_mode_io() -> Path | None:
    """When running as a PyInstaller ``--noconsole`` exe on Windows,
    ``sys.stdout`` and ``sys.stderr`` are ``None`` and any ``print()`` /
    logging to stdout raises.  Redirect them (and thus Python's default
    logging handler) to a rotating log file under ``%LOCALAPPDATA%``.

    Returns the log file path if a redirection was installed, else None.
    """
    if sys.stdout is not None and sys.stderr is not None:
        return None
    if os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA",
                                   Path.home() / "AppData" / "Local"))
    else:
        base = Path.home() / ".local" / "share"
    log_dir = base / "dash_proxy"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        log_dir = Path(os.path.dirname(os.path.abspath(sys.executable)))
    log_path = log_dir / "dash_proxy.log"
    # line-buffered so tail -f works on the log file while running.
    fh = open(log_path, "a", buffering=1, encoding="utf-8", errors="replace")
    sys.stdout = fh
    sys.stderr = fh
    return log_path


def _default_streams_path() -> str:
    """Resolve the default streams file.  When frozen, look next to the
    exe so users can edit it without digging into the bundle."""
    if getattr(sys, "frozen", False):
        return str(Path(sys.executable).resolve().parent / DEFAULT_STREAMS_FILE)
    return DEFAULT_STREAMS_FILE


def main() -> None:
    # Must run before logging.basicConfig or any print() in windowed mode.
    _windowed_log = _install_windowed_mode_io()

    parser = build_arg_parser()
    # Override the default streams path with one resolved against the exe
    # location in frozen builds (no-op for normal script runs).
    parser.set_defaults(streams=_default_streams_path())
    args = parser.parse_args()

    if args.top is not None:
        # --top needs a real console (curses).  In windowed mode there is
        # nothing to attach to, so fail fast with a useful message.
        if _windowed_log is not None:
            print("--top requires a console; this build was produced with "
                  "--noconsole and cannot render the TUI.", file=sys.stderr)
            sys.exit(2)
        # TUI mode: no server, no venv requirements beyond stdlib.
        _run_top(args)
        return

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s  %(levelname)-7s  %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )
    if _windowed_log is not None:
        log.info("windowed mode: logging to %s", _windowed_log)
    _maybe_install_uvloop()
    _raise_fd_limit(args.nofile)

    try:
        asyncio.run(_run(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
