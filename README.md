# FarmDrone Dashboard

Full-ops surveillance dashboard for the S500 drone: live video + stream health + Pixhawk telemetry + Pi health. Static frontend, no build step.

## What it shows

| Panel | Source | Live now? |
|---|---|---|
| Live video | HLS `http://100.105.209.81:8888/live/stream/index.m3u8` via hls.js, link to WebRTC `http://100.105.209.81:8889/live/stream` | Yes, on Tailscale, while MediaMTX runs |
| Stream health | Pi agent: ffmpeg PID/CPU, service state, last fps/bitrate/speed from `journalctl`, HLS playlist reachable = publishing | Needs Pi agent |
| Telemetry | Pi agent → pymavlink: armed, mode, battery %, voltage, GPS fix/sats, altitude, speed, heading, lat/lon | Needs MAVLink link verified first (`test_link.py`) |
| Pi health | Pi agent: CPU %, temp, RAM, disk, load | Needs Pi agent |
| Events | Drop detection in the browser: publishing true → false logs a drop | Live / Demo |

Demo mode (default) simulates all values so the page is usable with no hardware. Demo is always badged — never presented as a real flight.

## Ground truth (2026-11-30)

- Pi `100.113.238.27` runs `farmdrone-stream.service` (Python wrapping ffmpeg, rawvideo → H264) pushing RTMP to MediaMTX v1.21.4 on Rugved Thange's Windows laptop `100.105.209.81`, path `live/stream`.
- Publishing CONFIRMED 13:18:46: "stream is available and online, 1 track (H264)".
- Encoder bottleneck, Pi side: `frame=661 fps=2.5 speed=0.126x bitrate=1883.7kbits/s` — 8× slower than real-time. That is why MediaMTX kept closing with `i/o timeout` after 1–4 min, and ffmpeg died 13:18:23 with Broken pipe. The dashboard shows this warning when fps < 5 or speed < 0.5×; it does not fix it.
- Still unknown: Pi model, camera type (CSI vs USB), full ffmpeg/service command. The exact encode fix depends on those.
- HLS `closed: inactive` after ~30 s is a normal viewer-close, not an error.

## Why not a public link

The video and agent URLs are Tailscale IPs (`100.105.209.81`, `100.113.238.27`) — unreachable from the open internet. Host this dashboard on Rugved's laptop (or the Pi) and open it from a device on the same Tailscale. GitHub Pages can host the files, but the live panels will only fill in for viewers on that Tailscale network.

## Run it

### 1. Dashboard (laptop or Pi — anywhere on Tailscale)
```bash
python3 -m http.server 8000
# open http://<that-machine>:8000/  — or just open index.html
```
Click **Switch to Live**, or edit the Connection settings (MediaMTX host / Pi agent URL / path) in the page — saved in the browser only.

### 2. Pi agent (on the Pi — this is what makes Live mode real)
```bash
# copy pi-agent/ to the Pi, then:
~/mavenv/bin/python pi-agent/dashboard_agent.py --mediamtx-host 100.105.209.81
# agent on http://100.113.238.27:8080/api/status
```
The agent listens for MAVLink on UDP `127.0.0.1:14551` by default so it does not fight MAVProxy for `/dev/serial0`. Add this to your MAVProxy command:
```
~/mavenv/bin/mavproxy.py --master=/dev/serial0 --baudrate 57600 --out=udp:127.0.0.1:14551 --daemon
```
Or run the agent with `--mavlink serial:/dev/serial0` only if MAVProxy is not running.

Install as a service:
```bash
sudo cp pi-agent/farmdrone-dashboard.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now farmdrone-dashboard.service
```

`pi_status.py` (same folder root) is the simpler file-writing variant: it writes `/tmp/farmdrone-status.json` every 5 s instead of serving HTTP. Use either — the dashboard's Live mode talks to the HTTP agent.

Props off for all bench work.

## Files

- `index.html` / `styles.css` / `app.js` — dashboard (static, hls.js from CDN)
- `pi-agent/dashboard_agent.py` — Pi HTTP agent (`/api/status`, port 8080)
- `pi-agent/farmdrone-dashboard.service` — systemd unit for the agent
- `pi_status.py` — simpler Pi status writer (`/tmp/farmdrone-status.json`)
