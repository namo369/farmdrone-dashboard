#!/usr/bin/env python3
"""dashboard_agent.py — Pi-side HTTP feed for the FarmDrone dashboard.

Serves GET /api/status (and /health) on port 8080, in the exact schema
app.js expects. Combines three sources, all read live on the Pi:

  * Pi health: CPU %, temp (vcgencmd), RAM, disk, load
  * Stream health: ffmpeg PID/CPU for farmdrone-stream, service state,
    last fps/bitrate/speed parsed from journalctl, HLS playlist reachability
    against the MediaMTX host (proves a publisher is actually up)
  * Telemetry: persistent pymavlink listener. By default it listens on
    UDP 127.0.0.1:14551 — add `--out udp:127.0.0.1:14551` to your MAVProxy
    command so this agent does NOT fight MAVProxy for /dev/serial0.
    Use --mavlink serial:/dev/serial0 only if MAVProxy is not running.

If MAVLink has no heartbeat, telemetry fields are null — never invented.

Run on the Pi (pymavlink already in ~/mavenv from setup_pi_serial.sh):
    ~/mavenv/bin/python dashboard_agent.py --mediamtx-host 100.105.209.81
Or install as a service: see farmdrone-dashboard.service in this folder.
Props off. Only bind to Tailscale / LAN — this endpoint is unauthenticated.
"""
import argparse, json, os, re, shutil, subprocess, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = {"stream": {}, "telemetry": {}, "pi": {}, "ts": 0}
LOCK = threading.Lock()

def run(cmd, timeout=5):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except Exception:
        return ""

def cpu_pct():
    # Two /proc/stat samples 0.5s apart.
    def snap():
        p = open("/proc/stat").readline().split()
        vals = [int(x) for x in p[1:]]
        return sum(vals), vals[3]
    try:
        t1, i1 = snap(); time.sleep(0.5); t2, i2 = snap()
        return round(100 * (1 - (i2 - i1) / max(1, t2 - t1)), 1)
    except Exception:
        return None

def pi_health():
    temp = None
    m = re.search(r"temp=([\d.]+)", run(["vcgencmd", "measure_temp"]))
    if m:
        temp = float(m.group(1))
    elif os.path.exists("/sys/class/thermal/thermal_zone0/temp"):
        try:
            temp = int(open("/sys/class/thermal/thermal_zone0/temp").read()) / 1000.0
        except Exception:
            pass
    mem_total = mem_avail = None
    try:
        for line in open("/proc/meminfo"):
            if line.startswith("MemTotal:"): mem_total = int(line.split()[1])
            if line.startswith("MemAvailable:"): mem_avail = int(line.split()[1])
    except Exception:
        pass
    disk = shutil.disk_usage("/")
    try:
        load1 = os.getloadavg()[0]
    except Exception:
        load1 = None
    return {
        "cpu_pct": cpu_pct(), "temp_c": temp,
        "mem_used_pct": round(100 * (1 - mem_avail / mem_total), 1) if mem_total and mem_avail else None,
        "disk_used_pct": round(100 * disk.used / disk.total, 1),
        "load_1m": round(load1, 2) if load1 is not None else None,
    }

def ffmpeg_info():
    out = run(["pgrep", "-a", "-f", "ffmpeg.*live/stream"])
    if not out:
        out = run(["pgrep", "-a", "-f", "ffmpeg"])
    if not out:
        return None, None
    pid = out.split()[0]
    try:
        stat = open(f"/proc/{pid}/stat").read().split()
        # utime+stime in clock ticks; %CPU needs a delta — use `ps` instead.
        ps = run(["ps", "-p", pid, "-o", "%cpu="])
        return int(pid), float(ps) if ps else None
    except Exception:
        return int(pid), None

def stream_health(mtx_host, path):
    pid, cpu = ffmpeg_info()
    active = run(["systemctl", "is-active", "farmdrone-stream.service"]) == "active"
    log = run(["journalctl", "-u", "farmdrone-stream.service", "--since", "2 minutes ago", "--no-pager"])
    fps = bitrate = speed = None
    for line in reversed(log.splitlines()):
        m = re.search(r"frame=\s*\d+\s+fps=([\d.]+).*bitrate=([\d.]+)kbits/s\s+speed=([\d.]+)x", line)
        if m:
            fps, bitrate, speed = float(m.group(1)), float(m.group(2)), float(m.group(3))
            break
    # HLS playlist reachable = MediaMTX currently has a publisher.
    reachable = False; uptime_s = None
    try:
        req = urllib.request.Request(f"http://{mtx_host}:8888/{path}/index.m3u8", method="GET")
        with urllib.request.urlopen(req, timeout=3) as r:
            reachable = r.status == 200
    except Exception:
        reachable = False
    return {
        "publishing": bool(reachable), "fps": fps, "bitrate_kbps": bitrate,
        "resolution": "1280x720", "uptime_s": uptime_s, "encode_speed": speed,
        "ffmpeg_pid": pid, "ffmpeg_cpu_pct": cpu,
        "mediamtx_reachable": reachable, "service_active": "active" if active else "inactive",
        "last_frame_ts": time.time() if reachable else None,
    }

class MavListener(threading.Thread):
    def __init__(self, conn_str):
        super().__init__(daemon=True)
        self.conn_str = conn_str
        self.data = {"armed": None, "mode": None, "battery_pct": None, "voltage_v": None,
                     "gps_fix": None, "gps_sats": None, "alt_rel_m": None,
                     "ground_speed_ms": None, "heading_deg": None,
                     "lat": None, "lon": None, "last_heartbeat_ts": None}
    def run(self):
        try:
            from pymavlink import mavutil
        except ImportError:
            return
        while True:
            try:
                if self.conn_str.startswith("serial:"):
                    port = self.conn_str.split(":", 1)[1]
                    link = mavutil.mavlink_connection(port, baud=57600)
                else:
                    link = mavutil.mavlink_connection(self.conn_str)
                while True:
                    msg = link.recv_match(blocking=True, timeout=5)
                    if msg is None:
                        continue
                    t = msg.get_type()
                    with LOCK:
                        if t == "HEARTBEAT":
                            self.data["last_heartbeat_ts"] = time.time()
                            self.data["armed"] = bool(msg.base_mode & 128)
                            modes = {0: "STABILIZE", 4: "GUIDED", 3: "AUTO", 2: "ALT_HOLD", 5: "LOITER", 9: "LAND", 6: "RTL"}
                            self.data["mode"] = modes.get(msg.custom_mode, f"mode {msg.custom_mode}")
                        elif t == "SYS_STATUS":
                            if msg.voltage_battery != -1:
                                self.data["voltage_v"] = msg.voltage_battery / 1000.0
                            if msg.battery_remaining != -1:
                                self.data["battery_pct"] = float(msg.battery_remaining)
                        elif t == "GPS_RAW_INT":
                            self.data["gps_fix"] = {0: "No fix", 1: "No fix", 2: "2D fix", 3: "3D fix"}.get(msg.fix_type, str(msg.fix_type))
                            self.data["gps_sats"] = msg.satellites_visible
                            self.data["lat"] = msg.lat / 1e7 if msg.lat else None
                            self.data["lon"] = msg.lon / 1e7 if msg.lon else None
                        elif t == "GLOBAL_POSITION_INT":
                            self.data["alt_rel_m"] = msg.relative_alt / 1000.0
                        elif t == "VFR_HUD":
                            self.data["ground_speed_ms"] = msg.groundspeed
                            self.data["heading_deg"] = msg.heading
            except Exception:
                time.sleep(5)

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass
    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        if self.path in ("/health", "/api/health"):
            return self._send({"ok": True})
        if self.path.startswith("/api/status"):
            with LOCK:
                return self._send({**STATE, "ts": time.time()})
        return self._send({"error": "not found"}, 404)

def collector(mtx_host, path, interval=2):
    while True:
        pi = pi_health()
        stream = stream_health(mtx_host, path)
        with LOCK:
            STATE["pi"] = pi
            STATE["stream"] = stream
        time.sleep(interval)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--mediamtx-host", default="100.105.209.81")
    ap.add_argument("--path", default="live/stream")
    ap.add_argument("--mavlink", default="udp:127.0.0.1:14551",
                    help="MAVLink source: udp:127.0.0.1:14551 (via MAVProxy --out) or serial:/dev/serial0")
    args = ap.parse_args()
    mav = MavListener(args.mavlink); mav.start()
    # Telemetry snapshot is refreshed from the listener thread each collect.
    orig_collector = collector
    def collect_loop():
        while True:
            pi = pi_health(); stream = stream_health(args.mediamtx_host, args.path)
            with LOCK:
                STATE["pi"] = pi; STATE["stream"] = stream
                STATE["telemetry"] = dict(mav.data)
            time.sleep(2)
    threading.Thread(target=collect_loop, daemon=True).start()
    print(f"FarmDrone dashboard agent on http://{args.bind}:{args.port}/api/status  (MAVLink: {args.mavlink})")
    ThreadingHTTPServer((args.bind, args.port), Handler).serve_forever()

if __name__ == "__main__":
    main()
