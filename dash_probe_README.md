# DASH Stream Health Probe

A lightweight diagnostic tool for verifying live DASH stream availability at the origin server. It fetches the manifest, computes the current live edge, and immediately probes all video, audio, and init segments to confirm they are being served correctly.

## Dependencies

- Python 3.6+
- `curl` (available by default on macOS and most Linux distributions)

No third-party Python packages required.

## Usage

```bash
python3 dash_probe.py <manifest_url>
```

**Example:**
```bash
python3 dash_probe.py http://192.168.1.1:7080/probe_id/5/flow_id/91263/plp_id/null/channel_id/3/manifest.mpd
```

## Output

The script prints two sections:

**Timing summary** — parsed from the manifest on every run:
- `Manifest fetched` — local wall-clock time the manifest was retrieved
- `publishTime / UTCTiming` — the server's embedded wall-clock time; used to compute the live edge
- `Channel latency` — server-reported encode latency; negative values indicate the packager is running ahead of the wall clock and may cause player stalls
- `Period start` — when the current period began
- `Live edge` — the playback position a compliant player would target (`UTCTiming - suggestedPresentationDelay`), and which segment index that maps to
- `Last seg ends` — wall-clock end time of the last segment in the manifest, and its offset vs UTCTiming; a large positive value confirms negative latency
- `Audio tracks` — language codes of all audio tracks discovered in the manifest

**Segment probes** — HTTP status, bytes received, and round-trip time for each segment:
- `Video live edge` — the segment a player would currently be requesting
- `Video live edge+1` — the next segment after the live edge
- `Video last in MPD` — the final segment listed in the manifest
- `Video beyond MPD` — one segment past the manifest window; a `200` here means the origin is running ahead of the manifest (healthy sign)
- `Init video / audio` — initialization segments containing codec and track metadata; these must always return `200`
- `Audio <lang> first` — first segment in the manifest window for each audio language track

A `✓ HEALTHY` result means all probed segments returned `HTTP 200`. A `✗ DEGRADED` result identifies which specific segments are failing.

## Important note on segment expiry

At sub-second segment durations, the origin server maintains a short rolling window of on-disk segment files (typically 30–60 seconds). **Segments referenced in a manifest become unavailable once they fall outside that window.** The script fetches the manifest and probes segments in a single pass to avoid this. Do not cache manifest output and probe segments later — always run the script fresh.

## Interpreting results

| Symptom | Likely cause |
|---|---|
| All segments `404`, init segments `200` | Packager has stopped writing segments (encoder or source signal failure) |
| Segments near live edge `404`, older segments `200` | Negative channel latency — player requesting segments before they are ready |
| `Video beyond MPD` returns `200` | Origin is healthy and running slightly ahead of the manifest (expected) |
| `Channel latency` is negative | Packager timestamp offset misconfiguration; increase `suggestedPresentationDelay` or correct the encoder offset |
| Manifest fetch fails entirely | Origin or CDN is unreachable; check network path to the server |
