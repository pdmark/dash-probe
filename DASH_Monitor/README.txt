================================================================
  DASH STREAM MONITOR TOOLKIT
  Live monitoring for DASH ingest streams on private networks
================================================================

FILES IN THIS PACKAGE
  dash_proxy.py              Proxy server -- run this first, always
  dash_streams.txt           Your stream list -- edit to add streams
  dash_wall.html             Multi-stream preview wall (Shaka 4.16.3,
                             grids up to 16x8 / 128 tiles, dense mode)
  dash_wall_v5.html          Same wall, running Shaka Player 5.0.10
  dash_probe_77213.html      Single-stream deep analyzer (Shaka 4.16.3)
  dash_probe_77213_v5.html   Same probe, running Shaka Player 5.0.10
  dash_compliance.html       ISO 23009-1 / DASH-IF compliance checker
  README.txt                 This file

  Build files (only needed to produce dash_proxy.exe for Windows):
  dash_proxy.spec            PyInstaller spec (onedir, no-console)
  build-requirements.txt     Pinned build-time deps (pyinstaller, aiohttp,
                             windows-curses)
  .github/workflows/build-windows.yml
                             GitHub Actions workflow that builds the
                             Windows exe on a windows-latest runner and
                             uploads it as a downloadable artifact

  All four HTML tools use a shared Modular Block Pattern for
  their inline JavaScript (State / Dom / Config / Player / ...
  labelled blocks inside a single IIFE).  See the top of each
  file for the block list.


================================================================
  HOW IT WORKS
================================================================

Your DASH streams live on a private network. Browser-based tools
cannot reach private IPs directly. This toolkit solves that with
a local proxy (dash_proxy.py) that:

  - Routes all streams through a single port using unique
    /proxy/<stream-id>/ path prefixes
  - Forwards browser requests to your private DASH servers
  - Adds CORS headers so the HTML tools can fetch cross-origin
  - Does NOT forward Accept-Encoding, preventing gzip corruption
    of manifest responses (the most common cause of stream dropout)
  - Caches manifests with singleflight coalescing so N clients
    watching the same stream cause exactly 1 upstream MPD fetch
  - Rewrites MPD BaseURL entries so all segment requests also
    flow through the proxy
  - Serves the HTML monitoring tools over HTTP so fetch() calls
    to localhost work without browser security restrictions

  [Browser]  <-->  [dash_proxy  :8765]  <-->  [10.x.x.x DASH servers]
   (anywhere)       (your machine)              (private network)

Two hosts are involved in the browser <-> proxy hop:

  BIND host  (--bind)           Which local interface the proxy listens
                                on. Default 0.0.0.0 = all interfaces, so
                                the proxy is reachable from other
                                machines on the same network.

  ADVERTISE host  (--advertise-host)
                                Which host/IP the proxy HANDS TO CLIENTS
                                in /_config and in the startup banner
                                URLs. Set this to your machine's LAN IP
                                or DNS name if viewers on OTHER machines
                                will be loading the HTML tools. Without
                                it, the proxy just echoes whatever host
                                the browser used to connect (fine for
                                single-machine / localhost use).

See "NETWORK DEPLOYMENT" below for the typical multi-machine setup.

The proxy installs its own dependency (aiohttp) into a private
venv at ~/.venvs/dashproxy/ on the first run. This is automatic
and takes about 20 seconds once. All subsequent runs start
immediately.


================================================================
  WINDOWS -- SETUP
================================================================

You have two ways to run the proxy on Windows:

  OPTION A (easiest)   Download the prebuilt dash_proxy.exe
                       from GitHub Actions artifacts. No Python
                       install needed. Jump to "WINDOWS -- RUN
                       THE PREBUILT EXE" below.

  OPTION B             Install Python and run dash_proxy.py from
                       source. Required if you want to modify the
                       code, use --top (the TUI needs a console),
                       or hot-reload via SIGHUP. Continue reading.


STEP 1: INSTALL PYTHON
----------------------
1. Open your browser and go to:
   https://www.python.org/downloads/windows/

2. Click "Download Python 3.x.x" (the big yellow button)

3. Run the downloaded installer (.exe file)

4. IMPORTANT: On the first screen, check the box that says
   "Add Python to PATH" before clicking anything.
   It is unchecked by default. The proxy will not run without it.

5. Click "Install Now" and let it complete. Click Close.

6. Verify: Open Command Prompt
   (press Windows key, type cmd, press Enter) and run:

     python --version

   You should see:  Python 3.x.x
   If you see an error, restart your computer and try again.
   If it still fails, re-run the installer and check PATH again.


STEP 2: EDIT YOUR STREAM LIST
------------------------------
Open dash_streams.txt in Notepad or any text editor.

Format -- one stream per line:

  Label | http://upstream-host/full/path/manifest.mpd?params

Example:
  WBFF_45   | http://10.11.165.226/probe_id/2/flow_id/77213/plp_id/null/channel_id/3/manifest.mpd?low_latency=1&sid=0dfcc559-ff9f-4b5b-b6d7-ea1682e80a6f
  KHGI_DASH | http://10.137.226.6/probe_id/4/flow_id/77208/plp_id/null/channel_id/3/manifest.mpd?low_latency=1&sid=bc1a425f-a46b-4774-b795-ca3ffea96487

Lines starting with # are comments and are ignored.

NOTE: Remove &disable_subtitles=1 from any URL where you want
Closed Caption tracks to appear in the monitoring tools.

Save the file when done.


STEP 3: RUN THE PROXY
----------------------
1. Open Command Prompt

2. Navigate to the DASH_Monitor folder. Two options:

   Option A -- Type it:
     cd C:\Users\YourName\Downloads\DASH_Monitor

   Option B -- In File Explorer, hold Shift and right-click
     the DASH_Monitor folder, then choose:
     "Open command window here" (Windows 10)
     or "Open PowerShell window here" (Windows 11)

3. Run the proxy:

     python dash_proxy.py --streams dash_streams.txt

4. The FIRST run will automatically:
   - Create a private venv at C:\Users\YourName\.venvs\dashproxy\
   - Install aiohttp and windows-curses into it
   - Re-launch itself under the new venv

   This takes about 20-30 seconds and only happens once.
   If your antivirus or corporate policy blocks venv creation,
   you may need to whitelist that folder or run Command Prompt
   as Administrator for the first run only.

5. Once running you will see output like:

     +-----------------------------------------------------------+
     |  DASH multi-proxy                                         |
     |                                                           |
     |  http://127.0.0.1:8765/proxy/<id>  ->  http://10.11.165.x |
     |                                                           |
     |  Listen:  0.0.0.0:8765                                    |
     |  Advertise: (request.host)                                |
     |  Config:  http://127.0.0.1:8765/_config                   |
     |  Stats:   http://127.0.0.1:8765/_stats                    |
     |  Streams: 5 loaded                                        |
     |  Ctrl-C to stop                                           |
     +-----------------------------------------------------------+

     WBFF_45    http://127.0.0.1:8765/proxy/ab12cd34/probe_id/...
     KHGI_DASH  http://127.0.0.1:8765/proxy/bc98ef01/probe_id/...

   "Listen" is what the proxy binds to (controlled by --bind).
   "Advertise" is what it hands to clients (controlled by
   --advertise-host).  "(request.host)" means the proxy just
   echoes whatever hostname the browser connected with -- fine
   for localhost use.  For multi-machine setups, see
   "NETWORK DEPLOYMENT" below.

6. Leave this window open. The proxy stops if you close it.

   All streams share port 8765. Each gets a unique /proxy/<id>/
   path. The tools find these via LOAD STREAMS automatically.


STEP 4: OPEN THE TOOLS
-----------------------
Open the tools via the proxy URL -- do NOT double-click the
HTML files directly. Opening them from file:// blocks the
browser's fetch() calls to localhost.

In your browser (Chrome or Edge recommended), go to:

  http://127.0.0.1:8765/                       (wall)
  http://127.0.0.1:8765/dash_wall.html
  http://127.0.0.1:8765/dash_probe_77213.html
  http://127.0.0.1:8765/dash_compliance.html

See "USING THE TOOLS" section below.


OPTIONAL: LIVE STATS TUI (Windows)
------------------------------------
In a second Command Prompt window, run:

  python dash_proxy.py --top

Shows per-stream request rates, manifest cache hits, upstream
errors, and in-flight requests in a live terminal display.
Press q to quit. windows-curses is installed automatically
on first run so this works the same as on Mac.


OPTIONAL: AUTO-START ON WINDOWS LOGIN
--------------------------------------
To start the proxy automatically when Windows starts:

1. Press Windows key + R, type shell:startup, press Enter

2. Create a new text file named dash_proxy.bat in that folder

3. Add this content (update the paths to match your system):

     @echo off
     python C:\Users\YourName\Downloads\DASH_Monitor\dash_proxy.py ^
       --streams C:\Users\YourName\Downloads\DASH_Monitor\dash_streams.txt

4. Save the file. The proxy will now start at each login.
   On first login after creating the .bat, the venv bootstrap
   runs as usual. A Command Prompt window will appear briefly
   then close once the proxy is running.


OPTIONAL: VLC TESTING (Windows)
---------------------------------
Use the /proxy/<id>/ URL shown in the proxy startup banner.
Replace the stream ID and SID with your actual values:

  "C:\Program Files\VideoLAN\VLC\vlc.exe" ^
    --clock-synchro=0 --network-caching=4000 --live-caching=4000 ^
    "http://127.0.0.1:8765/proxy/ab12cd34/probe_id/2/flow_id/77213/plp_id/null/channel_id/3/manifest.mpd?low_latency=1&sid=YOUR-SID"

The --clock-synchro=0 flag is required because these streams
use epoch (1970-01-01) as availabilityStartTime, which causes
timestamp overflow in VLC without the flag.


WINDOWS FIREWALL NOTE
---------------------
The proxy binds to 0.0.0.0 (all interfaces) by default so
other machines on the same network can also reach it.
Add --bind 127.0.0.1 to the command if you want localhost only.

Windows Firewall may prompt on first run. Click "Allow access"
to permit connections on port 8765. If you only need localhost
access you can click "Cancel" -- local connections still work.


================================================================
  WINDOWS -- RUN THE PREBUILT EXE
================================================================

For users who just want to run the proxy without installing
Python. The exe is built on GitHub Actions from this repo;
it bundles Python + aiohttp + the HTML tools into one folder.

STEP 1: DOWNLOAD THE BUILD
---------------------------
1. Open the repo on GitHub -> Actions tab.
2. Click the latest successful "Build Windows exe" run.
3. Under Artifacts, download
      dash_proxy-windows-<ref>-<sha>.zip
4. Unzip it anywhere, for example:
      C:\Users\YourName\Desktop\dash_proxy\

   Inside you will find:
      dash_proxy.exe
      dash_wall.html, dash_wall_v5.html
      dash_probe_77213.html, dash_probe_77213_v5.html
      dash_compliance.html
      README.txt
      dash_streams.txt   (sample -- replace with yours)
      _internal\         (bundled Python + DLLs, do not touch)

STEP 2: REPLACE dash_streams.txt
---------------------------------
Open dash_streams.txt in Notepad and replace the sample stream
with your own entries (see "MANAGING YOUR STREAM LIST" below
for the format). Save the file in the SAME folder as
dash_proxy.exe.

STEP 3: RUN IT
---------------
Double-click dash_proxy.exe.

The exe is a WINDOWED build (no console pops up). Because there
is no console to print to, logs are redirected to:

    %LOCALAPPDATA%\dash_proxy\dash_proxy.log

To see it in real time:
    type %LOCALAPPDATA%\dash_proxy\dash_proxy.log
  or
    powershell -Command "Get-Content -Wait \"$env:LOCALAPPDATA\dash_proxy\dash_proxy.log\""

Stop the proxy from Task Manager (end the dash_proxy.exe
process) or by running:
    taskkill /IM dash_proxy.exe /F

STEP 4: OPEN THE TOOLS
-----------------------
Same as the source install: visit
    http://127.0.0.1:8765/

NOTES AND LIMITATIONS OF THE EXE BUILD
---------------------------------------
  - No --top TUI.  curses requires a real console and the
    exe is windowed. Run from source if you need --top.
  - No SIGHUP hot reload on Windows (unchanged from source).
  - CLI flags still work via a shortcut or .bat wrapper:
       dash_proxy.exe --port 9000 --advertise-host 192.168.1.50
    Create a shortcut to dash_proxy.exe and add flags in the
    Target field, or make a .bat that calls it.
  - dash_streams.txt is read from the same folder as
    dash_proxy.exe by default (resolved relative to the exe,
    not the current working directory).

BUILDING THE EXE YOURSELF
--------------------------
The GitHub Actions workflow (.github/workflows/build-windows.yml)
runs on every push. To build locally on a Windows machine:
    pip install -r build-requirements.txt
    pyinstaller --clean --noconfirm dash_proxy.spec
Output: dist\dash_proxy\dash_proxy.exe


================================================================
  NETWORK DEPLOYMENT
  (running the proxy on one machine, viewing from another)
================================================================

The common layout:

    +-----------------+        +----------------------+
    |  Wall viewer    |        |  Proxy host          |
    |  (another PC)   | -----> |  192.168.1.50:8765   | --> private DASH
    |  Chrome browser |  LAN   |  dash_proxy running  |
    +-----------------+        +----------------------+

On the proxy host (192.168.1.50 in this example), start with:

  python3 dash_proxy.py \
    --streams dash_streams.txt \
    --bind 0.0.0.0 \
    --advertise-host 192.168.1.50

  Windows:
    python dash_proxy.py --streams dash_streams.txt ^
        --bind 0.0.0.0 --advertise-host 192.168.1.50

  Prebuilt exe:
    dash_proxy.exe --bind 0.0.0.0 --advertise-host 192.168.1.50

What each flag does here:

  --bind 0.0.0.0
        Listen on every local interface (default). Required so
        the viewer machine can actually connect. Use a specific
        IP like --bind 192.168.1.50 to restrict to one NIC.

  --advertise-host 192.168.1.50
        When the HTML wall on the viewer machine fetches
        /_config, it gets proxyUrls like
            http://192.168.1.50:8765/proxy/<id>/...
        instead of
            http://<whatever-name-the-browser-used>:8765/...
        This is the difference between the wall working on
        remote machines vs. showing "failed to fetch" errors.

        Accepts host, IP, or host:port. If the proxy sits
        behind a reverse proxy on a different external port:
            --advertise-host dash.example.com:443

From the viewer machine, open the wall at:
    http://192.168.1.50:8765/dash_wall.html

Firewall: make sure port 8765 (or whatever --port you use) is
allowed inbound on the proxy host. On Windows this is the
"Allow access" prompt you get on first launch. On Mac:
    System Settings -> Network -> Firewall -> allow python / dash_proxy.

Security note: /_stats exposes per-stream metrics. If the proxy
host is reachable from anything you don't fully trust, set
--stats-key SOMELONGSTRING and the /_stats endpoint will
require  ?key=SOMELONGSTRING  or an  Authorization: Bearer
SOMELONGSTRING  header.


================================================================
  MAC -- SETUP
================================================================

STEP 1: INSTALL PYTHON
-----------------------
First check what you have. Open Terminal:
  Applications -> Utilities -> Terminal

Run:
  python3 --version

If you see Python 3.9 or higher, skip to Step 2.

If the command is not found or you have Python 3.8 or lower,
install a current version. Two options:


OPTION A: Official Python installer (easiest)
  1. Go to: https://www.python.org/downloads/macos/
  2. Click "Download Python 3.x.x" (latest)
  3. Open the downloaded .pkg and follow the prompts
     (you will need to enter your Mac password)
  4. Open a NEW Terminal window and run: python3 --version


OPTION B: Homebrew (recommended if you do any development)
  1. Install Homebrew (if not already installed):
     Open Terminal and paste this entire command:

     /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

     Follow the prompts. You will need your Mac password.
     On Apple Silicon Macs (M1/M2/M3/M4), follow any PATH
     instructions it prints at the end.

  2. Install Python:
     brew install python

  3. Open a new Terminal and run: python3 --version


STEP 2: EDIT YOUR STREAM LIST
-------------------------------
Open dash_streams.txt in TextEdit, VS Code, or any text editor.

Format -- one stream per line:

  Label | http://upstream-host/full/path/manifest.mpd?params

Example:
  WBFF_45   | http://10.11.165.226/probe_id/2/flow_id/77213/plp_id/null/channel_id/3/manifest.mpd?low_latency=1&sid=0dfcc559-ff9f-4b5b-b6d7-ea1682e80a6f
  KHGI_DASH | http://10.137.226.6/probe_id/4/flow_id/77208/plp_id/null/channel_id/3/manifest.mpd?low_latency=1&sid=bc1a425f-a46b-4774-b795-ca3ffea96487

Lines starting with # are comments and are ignored.

NOTE: Remove &disable_subtitles=1 from any URL where you want
Closed Caption tracks to appear in the monitoring tools.

Save the file when done.

TextEdit note: If TextEdit opens in rich-text mode, go to
Format -> Make Plain Text before editing.


STEP 3: RUN THE PROXY
----------------------
1. Open Terminal

2. Navigate to the DASH_Monitor folder.

   Quickest way: type "cd " (with a space after cd), then
   drag the DASH_Monitor folder from Finder into the Terminal
   window. The path fills in automatically. Press Enter.

   Or type it manually:
     cd /Users/YourName/Downloads/DASH_Monitor

3. Run the proxy:

     python3 dash_proxy.py --streams dash_streams.txt

4. The FIRST run will automatically:
   - Create a private venv at ~/.venvs/dashproxy/
   - Install aiohttp into it
   - Re-launch itself under the new venv

   This takes about 20 seconds and only happens once.

5. Once running you will see output like:

     +-----------------------------------------------------------+
     |  DASH multi-proxy                                         |
     |                                                           |
     |  http://127.0.0.1:8765/proxy/<id>  ->  http://10.11.165.x |
     |                                                           |
     |  Listen:  0.0.0.0:8765                                    |
     |  Advertise: (request.host)                                |
     |  Config:  http://127.0.0.1:8765/_config                   |
     |  Stats:   http://127.0.0.1:8765/_stats                    |
     |  Streams: 5 loaded                                        |
     |  Ctrl-C to stop                                           |
     +-----------------------------------------------------------+

     WBFF_45    http://127.0.0.1:8765/proxy/ab12cd34/probe_id/...
     KHGI_DASH  http://127.0.0.1:8765/proxy/bc98ef01/probe_id/...

   "Listen" is what the proxy binds to (--bind).  "Advertise"
   is what it hands out to clients (--advertise-host, or just
   "(request.host)" if unset -- fine for local use).  For a
   multi-machine setup, see "NETWORK DEPLOYMENT" above.

6. Leave this Terminal window open.
   Press Ctrl-C or close the window to stop the proxy.

   All streams share port 8765. Each gets a unique /proxy/<id>/
   path. The tools find these via LOAD STREAMS automatically.


STEP 4: OPEN THE TOOLS
-----------------------
Open the tools via the proxy URL -- do NOT double-click the
HTML files directly. Opening them from file:// blocks the
browser's fetch() calls to localhost.

In your browser (Chrome or Firefox recommended), go to:

  http://127.0.0.1:8765/                       (wall)
  http://127.0.0.1:8765/dash_wall.html
  http://127.0.0.1:8765/dash_probe_77213.html
  http://127.0.0.1:8765/dash_compliance.html

See "USING THE TOOLS" section below.


OPTIONAL: LIVE STATS TUI (Mac)
--------------------------------
In a second Terminal window, run:

  python3 dash_proxy.py --top

Shows per-stream request rates, manifest cache hits, upstream
errors, and in-flight requests in a live terminal display.
Press q to quit.


OPTIONAL: HOT RELOAD (Mac/Linux)
----------------------------------
After editing dash_streams.txt, reload without restarting:

  kill -HUP $(lsof -ti :8765)

The proxy re-reads the file and clears the manifest cache.
In-flight requests are not interrupted. New streams are added
immediately; removed streams are dropped.


OPTIONAL: VLC TESTING (Mac)
-----------------------------
Use the /proxy/<id>/ URL shown in the proxy startup banner.
Replace the stream ID and SID with your actual values:

  /Applications/VLC.app/Contents/MacOS/VLC \
    --clock-synchro=0 --network-caching=4000 --live-caching=4000 \
    "http://127.0.0.1:8765/proxy/ab12cd34/probe_id/2/flow_id/77213/plp_id/null/channel_id/3/manifest.mpd?low_latency=1&sid=YOUR-SID"

Or open VLC -> File -> Open Network and paste the proxy URL.

The --clock-synchro=0 flag is required because these streams
use epoch (1970-01-01) as availabilityStartTime, which causes
timestamp overflow in VLC without the flag.


OPTIONAL: AUTO-START ON MAC LOGIN
-----------------------------------
To start the proxy automatically when you log in:

1. Create this file (update YourName and paths to match):
   ~/Library/LaunchAgents/com.dashmonitor.proxy.plist

   Contents:
   <?xml version="1.0" encoding="UTF-8"?>
   <!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
     "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
   <plist version="1.0">
   <dict>
     <key>Label</key>
     <string>com.dashmonitor.proxy</string>
     <key>ProgramArguments</key>
     <array>
       <string>/usr/local/bin/python3</string>
       <string>/Users/YourName/Downloads/DASH_Monitor/dash_proxy.py</string>
       <string>--streams</string>
       <string>/Users/YourName/Downloads/DASH_Monitor/dash_streams.txt</string>
     </array>
     <key>RunAtLoad</key>
     <true/>
     <key>KeepAlive</key>
     <true/>
   </dict>
   </plist>

   Note: On Apple Silicon Macs with Homebrew, python3 may be at
   /opt/homebrew/bin/python3. Run "which python3" to check.

   Note: On first load, launchd triggers the venv bootstrap.
   The proxy will exit and restart under the venv.
   KeepAlive ensures it comes back up automatically.

2. Load it:
   launchctl load ~/Library/LaunchAgents/com.dashmonitor.proxy.plist

3. To stop and remove:
   launchctl unload ~/Library/LaunchAgents/com.dashmonitor.proxy.plist


================================================================
  MANAGING YOUR STREAM LIST
================================================================

Edit dash_streams.txt any time.

  Windows:   Restart the proxy after saving.
  Mac/Linux: run  kill -HUP $(lsof -ti :8765)  to hot-reload
             without restarting (preserves active connections).

FORMAT:
  Label | http://full-upstream-url-including-sid-and-params

RULES:
  - One stream per line
  - Label and URL separated by a pipe character  |
  - Lines starting with # are comments (ignored)
  - Blank lines are ignored
  - Multiple streams on the same upstream host are fine
  - Multiple streams on different upstream hosts are also fine
  - All streams share the same proxy port; routing is by
    stream ID, not by host

STREAM IDs:
  Each stream gets a stable 8-character hex ID derived from its
  upstream URL. This ID appears in /proxy/<id>/ paths and in
  the /_config response.

  The ID is stable across restarts as long as the upstream URL
  does not change. If you update a sid= parameter, the stream
  gets a new ID. Use LOAD STREAMS in the tools to refresh.

CLOSED CAPTIONS:
  Remove &disable_subtitles=1 from URLs to enable CC tracks.
  The upstream server controls whether CC is included.


================================================================
  USING THE TOOLS
================================================================

--- PREVIEW WALL (dash_wall.html / dash_wall_v5.html) ---

Best for: watching all streams simultaneously, catching errors.

Open at: http://127.0.0.1:8765/dash_wall.html
      or http://127.0.0.1:8765/dash_wall_v5.html   (Shaka 5 build)

1. Click LOAD STREAMS -- fills in all URLs and labels from proxy
2. Choose grid size: AUTO, 1x1, 2x2, 3x3, 4x4, 5x5, or 16x8
3. Click LAUNCH WALL

GRID SIZES:
  AUTO  Square-ish grid sized from the stream count.  For 128
        streams AUTO resolves to 16 columns x 8 rows.
  1x1 - 5x5                      Normal mode -- full bitrate, audio on.
  16x8  (ultrawide / dense)      Engages DENSE MODE (see below).

DENSE MODE (auto-activates at >= 32 tiles):
  Intended for ultrawide monitors running many preview tiles.
  When the tile count crosses the density threshold, the wall
  switches to a resource-constrained configuration:

    - Audio stream is disabled at the manifest layer
      (manifest.disableAudio = true) -- no audio decoders,
      no audio SourceBuffers, no audio segment fetches.
    - ABR is enabled with a hard cap at 360p (640x360) and
      800 kbps.  The player picks the smallest rendition
      that satisfies those restrictions.
    - Shorter buffer targets (bufferingGoal 2s, bufferBehind
      10s, rebufferingGoal 1s) to reduce memory pressure.
    - Low-latency mode is turned OFF; liveSync playback-rate
      adjustments are flattened to 1.0 so 100+ pipelines
      aren't all chasing a moving target.
    - Stats poll interval stretches from 1 s to 3 s.

  The wall also runs a PlayerPool that caps concurrency:
    - MAX_ACTIVE = 64     hard limit on live Shaka players
    - STARTUP_CONCURRENCY = 4  parallel load() calls at launch

  If you launch more than 64 tiles, the extras show a QUEUED
  placeholder.  They take over a slot when an active player is
  torn down (via BACK) or after explicit teardown.

  Tuning: the constants live in the Density block at the top
  of each wall file's <script>.  Raise MAX_ACTIVE (e.g. 128)
  only after watching the first 64 play cleanly on your
  hardware -- Chrome's practical MSE ceiling is ~32-64 before
  decoder eviction kicks in, though M-series Macs frequently
  tolerate more.

TILE INDICATORS:

  Border color
    Green dim          Live and playing normally
    Amber              Buffering / rebuffering
    Red flashing       Error detected

  Status dot (top-left of each tile)
    Green pulsing      Playing live
    Amber pulsing      Buffering
    Red pulsing        Error

  CC badge (top-right of each tile)
    CC  grey           No CC tracks detected
    CC 6  amber        6 CC tracks found -- hover for 708/608 breakdown
    CC 6  green        Captions actively rendering

  Error count badge    Cumulative errors for that stream

  Segment timeline (bottom strip of each tile)
    V row  blue        Video segments arriving in real time
    A row  purple      Audio segments arriving in real time
    Red flashing block Live edge (most recent segment)
    Hover a block      Shows timestamp, duration, size in KB

  Stats row
    SEG   Segment duration (e.g. 2.00s)
    BW    Shaka's estimated bandwidth for this tile (kbps)
    BUF   Buffer depth -- green > 3s, amber 1-3s, red < 1s
    DROP  Cumulative dropped frames reported by the decoder
          (stays 0 for healthy streams; climbs under CPU/GPU
          pressure -- expect non-zero in 16x8 dense mode)

  Click any tile to expand full-screen with audio unmuted.
  Press Escape or CLOSE to return to the wall.

  EVENT LOG button toggles a sidebar with a timestamped feed of
  all errors, CC detections, buffer stalls, and segment
  abandonments across every stream.


--- SINGLE STREAM ANALYZER (dash_probe_77213.html) ---

Best for: detailed inspection of one stream, latency analysis,
segment timing, and CC decode monitoring.

Open at: http://127.0.0.1:8765/dash_probe_77213.html

1. Click LOAD STREAMS to pull the stream list from the proxy
2. Click a stream card to select it -- the analyzer fetches
   that stream's manifest immediately
3. Use CHANGE to switch to a different stream at any time
   without reloading the page

Stream picker cards show:
  Label, upstream host, flow ID, channel, probe ID, PLP ID,
  CC status (enabled/disabled), session ID prefix, full URL

Controls:
  AUTO-POLL 2s    Refreshes manifest every 2 seconds
  FETCH SEGS      Click segment blocks to fetch and time them,
                  validates fMP4 box structure
  PREVIEW         Starts the Shaka Player video preview inline
                  (shaka-player 4.16.3 in dash_probe_77213.html,
                  5.0.10 in dash_probe_77213_v5.html).
                  Captions render directly on the video frame.
                  Audio controls appear once playback starts:
                  MUTED button toggles audio, volume slider.
  EXPORT LOG      Downloads the fetch log as a CSV file

Panels:
  Left:    Manifest attributes -- type, publish time, buffer
           settings, codec info, latency values from the
           in-band packager comment
  Center:  Video + audio segment timeline. Live edge flashes
           red. Hover segments for timestamp, duration, bytes.
           Segment errors flagged in red with ! marker.
  Right:   Video preview (top) + fetch log (bottom)
  Bottom:  Rolling metrics and latency bars (ingest latency,
           E2E latency, manifest age since last publishTime)


--- COMPLIANCE CHECKER (dash_compliance.html) ---

Best for: spec verification, documenting issues for vendors.

Open at: http://127.0.0.1:8765/dash_compliance.html

Change the proxy base URL at the top to point at the stream
you want to check, then click RUN COMPLIANCE CHECK (~10 seconds).

Checks cover:
  MPD structure    type, profiles, availabilityStartTime,
                   minimumUpdatePeriod, minBufferTime,
                   timeShiftBufferDepth, UTCTiming,
                   ServiceDescription, maxSegmentDuration

  Period           start time, id

  AdaptationSet    mimeType, contentType, segmentAlignment,
                   subsegmentStartsWithSAP, language

  Representation   bandwidth, codecs, width/height, frameRate,
                   audioSamplingRate

  SegmentTemplate  timescale, presentationTimeOffset,
                   initialization, media template,
                   SegmentTimeline entries

  Closed Captions  text AdaptationSets present, CEA-708
                   service count, CEA-608 service count,
                   delivery format, dual audio / SAP detection

  Segment (fMP4)   Init: ftyp brands, moov/mvex/trex, no mdat
                   Media: styp brands, sidx presence,
                   moof before mdat ordering,
                   tfdt vs MPD timestamp alignment,
                   mfhd sequence number

Results: PASS / WARN / FAIL / INFO
  PASS   Meets spec requirement
  WARN   Recommended practice not followed
  FAIL   Spec violation -- likely causing real problems
  INFO   Worth knowing, not a problem

After the check:
  EXPORT TXT   Downloads a plain text report
  COPY         Copies the full report to clipboard


================================================================
  PROXY COMMAND REFERENCE
================================================================

  Windows:
    python dash_proxy.py
    python dash_proxy.py --streams dash_streams.txt
    python dash_proxy.py --streams dash_streams.txt --port 9000

  Mac / Linux:
    python3 dash_proxy.py
    python3 dash_proxy.py --streams dash_streams.txt
    python3 dash_proxy.py --streams dash_streams.txt --port 9000

  Key options:
    --streams              Path to streams file
                           (default: dash_streams.txt)
    --port                 Port to listen on (default: 8765)
    --bind                 Local interface to listen on
                           (default: 0.0.0.0 -- all interfaces).
                           Use --bind 127.0.0.1 for localhost only,
                           or --bind 192.168.1.50 to restrict to
                           one NIC.
    --advertise-host       Host/IP that the proxy hands out to
                           clients in /_config proxyUrls and in the
                           startup banner. Accepts 'host' or
                           'host:port'. Leave unset for localhost
                           use (default behaviour: echo the host
                           the client connected with). Set to your
                           LAN IP or DNS name for multi-machine
                           deployments -- see NETWORK DEPLOYMENT.
    --manifest-ttl         Seconds to cache MPD responses
                           (default: 2.0)
    --manifest-cache-max   Max cached MPD entries (default: 1024)
    --per-stream-limit     Max concurrent upstream requests
                           per stream (default: 50)
    --connect-timeout      Upstream connect timeout seconds
                           (default: 5)
    --sock-read-timeout    Upstream socket read timeout seconds
                           (default: 15)
    --chunk-size           Streaming chunk size bytes
                           (default: 65536)
    --stats-every          Log stats summary every N seconds,
                           0 to disable (default: 10)
    --stats-key            If set, /_stats requires authentication.
                           Pass via ?key=<value> query parameter or
                           Authorization: Bearer <value> header.
                           Recommended if --bind 0.0.0.0 and the
                           machine is reachable from outside.
    --access-log           Enable per-request access logging
    --verbose / -v         Enable debug logging
    --top [URL]            Open live stats TUI. Optionally
                           specify a remote proxy URL.
                           Press q to quit.
    --top-interval         TUI refresh rate seconds (default: 1.0)

  Endpoints (while proxy is running):
    http://127.0.0.1:8765/_config
      JSON list of all streams with proxy URLs and labels.
      LOAD STREAMS in the tools fetches this automatically.

    http://127.0.0.1:8765/_stats
      Live JSON metrics: manifest hit/miss/coalesced rates,
      segment counts, upstream errors, client disconnects,
      raw + rewritten cache sizes, in-flight requests,
      per-stream breakdowns.
      Protected by --stats-key if set (401 otherwise).

    http://127.0.0.1:8765/proxy/<stream-id>/<path>
      Proxied stream access. Stream IDs are shown at startup.

    http://127.0.0.1:8765/dash_wall.html  (and other .html files)
      HTML monitoring tools served by the proxy.
      Always open via the proxy URL, not file://.

  Hot reload (Mac/Linux only):
    kill -HUP $(lsof -ti :8765)
    Re-reads dash_streams.txt and clears manifest cache.
    In-flight requests are not interrupted.


================================================================
  TROUBLESHOOTING
================================================================

Proxy starts then immediately exits (first run)
  This is expected on first run. The bootstrap installs aiohttp
  (and windows-curses on Windows) then re-launches under the
  venv. Wait 20-30 seconds. If it exits permanently, run it
  again -- the venv will exist and it will start normally.

"Address already in use" on startup
  Another process is using port 8765.
  Mac:     kill $(lsof -ti :8765)
  Windows: netstat -ano | findstr :8765
           then: taskkill /PID <pid> /F
  Or start on a different port: --port 8800
  Then update the URL in your browser to match.

"command not found: python3"  (Mac)
  Python is not installed or not in PATH. Follow Step 1.

"'python3' is not recognized"  (Windows)
  Python is not in PATH. Reinstall Python with "Add to PATH"
  checked. On Windows use  python  not  python3.

Bootstrap fails / venv creation blocked  (Windows)
  Corporate policy or antivirus is blocking venv creation.
  Try running Command Prompt as Administrator for the first run.
  Normal permissions are fine after the venv exists.

LOAD STREAMS shows "error: failed to fetch"
  Either the proxy is not running, or you opened the HTML file
  directly from disk (file://). Always open the tools at
  http://127.0.0.1:8765/... with the proxy running.

LOAD STREAMS works locally but not from another machine
  The proxy is handing out proxyUrls built from request.host,
  and the other machine can't resolve that name. Start the
  proxy with --advertise-host <your-lan-ip> (for example
  --advertise-host 192.168.1.50) and reload the wall. See
  NETWORK DEPLOYMENT above.

dash_proxy.exe launches then does nothing visible
  Expected -- it is a windowed build, no console pops up.
  Check the log at
    %LOCALAPPDATA%\dash_proxy\dash_proxy.log
  If it shows "streams file not found", place your
  dash_streams.txt in the SAME folder as dash_proxy.exe.

dash_proxy.exe: --top does nothing / exits immediately
  The TUI needs a real console; the exe is windowed and cannot
  attach one. Run from source (python3 dash_proxy.py --top) if
  you need the live stats TUI.

Stream stops after 15-20 seconds
  Session ID (sid=) has expired. Get fresh stream URLs,
  update dash_streams.txt, and restart the proxy (or send
  SIGHUP on Mac/Linux to reload without restarting).

No CC badge / CC stays grey
  Remove &disable_subtitles=1 from the stream URL in
  dash_streams.txt. Restart the proxy (or SIGHUP on Mac).
  Some streams only carry CC on specific channel IDs.

CC tracks shown in compliance checker but never render in player
  The MPD contains text AdaptationSets and the compliance tool
  reports them as PASS, but the caption overlay stays blank.

  Root cause: the upstream proxy that serves TTML caption
  segments is not sending a CORS header.  The browser silently
  discards every TTML fetch before the player sees it -- no
  error is thrown, the video plays normally, captions never
  appear.

  Why video plays but CC does not: video segments and TTML
  segments are served from different origins (often different
  ports).  The video origin sends Access-Control-Allow-Origin: *
  so it works.  The TTML origin sends no CORS header so the
  browser drops every response at the network layer.

  How to confirm: run this curl from your machine, replacing
  the TTML URL with one from the stream's SegmentTemplate:

    curl -sI -H "Origin: http://127.0.0.1:8765" \
      "http://<proxy-host>:<port>/path/to/subtitles.xml?..."

  If the response contains Access-Control-Allow-Origin the
  server is fine.  If that header is absent, the browser is
  blocking the fetch.

  Fix: the upstream proxy serving TTML must send
  Access-Control-Allow-Origin: * on every response.
  dash_proxy.py does this automatically.  If the source side
  is running a different proxy (Python BaseHTTPServer,
  nginx without CORS config, etc.) they need to either switch
  to dash_proxy.py or add the CORS header to their server.

  To check whether the source side is actually running
  dash_proxy.py, test its fingerprint endpoints:

    curl -s "http://<proxy-host>:<port>/_config"
    curl -s "http://<proxy-host>:<port>/_stats"

  dash_proxy.py returns JSON on both.  A different server
  typically returns HTTP 400 or 404.  Also check the Server
  header -- Python BaseHTTPServer reports:
    Server: BaseHTTP/0.6 Python/3.x.x
  and does not support HEAD requests (returns 501 for HEAD).

CC missing when upstream proxy uses embedded host:port in URL path
  Some ATSC packagers generate TTML URLs where the upstream
  address is embedded inside the URL path:

    http://proxy-host:7082/upstream-host:7080/probe_id/.../subtitles.xml

  When dash_proxy.py rewrites this URL to route through itself,
  then tries to reconstruct the upstream target, Python's
  urljoin() treats the embedded host:port as a relative path
  segment (not as a host) and appends it after base_url:

    urljoin("http://host:7080/", "host:7080/probe_id/...")
    --> http://host:7080/host:7080/probe_id/...   (404)

  This produces a doubled address that does not exist on any
  server, causing TTML fetches to silently fail.

  Fix: update dash_proxy.py on the source side to the latest
  version.  The handle_proxy and handle_passthrough improvements
  detect the <host>:<port>/<path> pattern and reconstruct the
  upstream URL directly, bypassing urljoin entirely:

    http://upstream-host:7080/probe_id/...  (correct)

  The source side should also switch from their BaseHTTPServer
  script to dash_proxy.py and add the stream to dash_streams.txt
  pointing at the packager directly:

    Channel 3 | http://<packager-host>:<port>/probe_id/.../manifest.mpd

  dash_proxy.py then rewrites all TTML URLs to flow through
  itself with CORS headers, and handles both the /proxy/<id>/
  and the /<host>:<port>/ request patterns.

Tile stuck on "CONNECTING"
  Stream failed to load. Check the Event Log for the error.
  Common causes: expired session ID, wrong stream path, or
  the shaka-player CDN unreachable from the browser.  The v4
  tools load shaka-player 4.16.3 from cdnjs.cloudflare.com;
  the v5 variants load 5.0.10 from cdn.jsdelivr.net.  Both
  require internet access on the machine running the browser.
  Test proxy reachability with curl:
    Mac:     curl -v "http://127.0.0.1:8765/proxy/<id>/..."
    Windows: curl -v "http://127.0.0.1:8765/proxy/<id>/..."

Tile stuck on "QUEUED"
  Expected in 16x8 dense mode with more than 64 streams.
  The PlayerPool caps active players at 64; the rest wait.
  Reduce the stream count, or raise MAX_ACTIVE at the top of
  the wall file's Density block if your machine can handle it.

Compliance FAIL on media template "$Time%09d$"
  This is a known false positive. The %09d width specifier is
  valid per ISO 23009-1 Section 5.3.7.3. It has no effect on
  playback and is not a real spec violation.

Probe shows "idle -- click LOAD STREAMS to begin"
  The probe no longer has a hardcoded stream. Click LOAD
  STREAMS (proxy must be running at the URL shown in the
  header), then select a stream from the picker.


================================================================
  KNOWN ISSUES WITH THESE STREAMS (for vendor follow-up)
================================================================

These are real spec issues found by the compliance checker.
They are not bugs in this toolkit.

1. availabilityStartTime = 1970-01-01 (epoch)
   Should be the actual program start time.
   Impact: timestamp overflow in VLC -- requires --clock-synchro=0
   Reference: DASH-IF IOP Section 4.3

2. timeShiftBufferDepth not declared
   Clients cannot determine the available DVR window size.
   Reference: ISO 23009-1 Section 5.3.1.2

3. subsegmentStartsWithSAP not declared on video AdaptationSet
   Clients must parse sidx to find random access points.
   sidx IS present so this is recoverable but suboptimal.
   Reference: DASH-IF IOP Section 3.2.4

4. Media segments missing styp box
   Minor -- sidx presence means SAP detection still works.
   Reference: ISO 14496-12 Section 4.3

5. Profile declared as full:2011 instead of isoff-live:2011
   Both are valid. DASH-IF IOP recommends isoff-live:2011
   for live services. Low priority.
   Reference: DASH-IF IOP Section 3.2

6. TTML proxy missing CORS headers (upstream infrastructure)
   CC tracks present in MPD but never render in any browser.
   The proxy serving TTML caption segments does not send
   Access-Control-Allow-Origin, so the browser discards every
   TTML fetch silently.  Video plays because its segment origin
   sends the header; captions do not because theirs does not.
   Fix: replace the upstream proxy with dash_proxy.py, or
   configure the existing proxy to add CORS headers.
   See TROUBLESHOOTING: "CC tracks shown in compliance checker
   but never render in player" for the full diagnosis steps.

7. Embedded host:port in TTML URL path (upstream infrastructure)
   The ATSC packager emits TTML SegmentTemplate URLs of the form
   http://<proxy>:<port>/<upstream>:<port>/<path>. This causes
   dash_proxy.py's urljoin-based URL reconstruction to double
   the host, producing a 404 for every TTML request.
   Fix: update dash_proxy.py to the latest version, which
   detects this pattern and reconstructs the URL directly.
   See TROUBLESHOOTING: "CC missing when upstream proxy uses
   embedded host:port in URL path" for details.


================================================================
  PACKAGE INFO
================================================================

  Built:         April 2026
  Python:        3.9+ required when running from source.
                 Not needed when running the prebuilt
                 dash_proxy.exe -- Python is bundled in.
  Dependencies:  aiohttp (auto-installed on first run into
                 ~/.venvs/dashproxy/ -- no manual pip needed)
                 windows-curses (Windows only, for --top TUI,
                 also auto-installed)
  Windows exe:   Built with PyInstaller 6.x via
                 .github/workflows/build-windows.yml. Onedir
                 layout, no-console (windowed). Logs to
                 %LOCALAPPDATA%\dash_proxy\dash_proxy.log.
                 --top is not available in the exe build.
  Players:       shaka-player 4.16.3 (used by dash_wall.html
                 and dash_probe_77213.html; loaded from
                 cdnjs.cloudflare.com).  Side-by-side v5
                 variants (dash_wall_v5.html,
                 dash_probe_77213_v5.html) run shaka-player
                 5.0.10 from jsdelivr.net — cdnjs has not
                 published 5.x at time of writing.  The v5
                 files use the restructured streaming.liveSync
                 options object and player.updateStartTime()
                 per the Shaka v5 upgrade guide.
  Compliance:    pure browser JavaScript, no dependencies
  Dense wall:    Density + PlayerPool blocks in each wall file
                 cap concurrent Shaka players at 64 and bound
                 parallel startups to 4.  Tiles past the cap
                 sit in a QUEUED state until a slot frees.
                 manifest.disableAudio + abr.restrictions
                 keep 16x8 grids inside the browser's MSE and
                 hardware-decoder budget.
  Performance:   MPD rewrite cache gives ~780x speedup on
                 repeated manifest requests vs. cold XML parse
  Tested on:     macOS 14 (Apple Silicon + Intel),
                 Windows 11,
                 Chrome 124, Firefox 126, Edge 124

================================================================
