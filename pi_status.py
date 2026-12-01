#!/usr/bin/env python3
"""pi_status.py — Pi-side feed for the FarmDrone dashboard (DRAFT, untested on hardware).

Collects, every 5 s:
  * Pi health: CPU temp (vcgencmd), 1-min load, disk free
  * Stream: farmdrone-stream.service state + last fps/speed from its journal
  * Telemetry (ONLY if the MAVLink link works): battery, GPS, altitude, mode,
    armed — from /dev/serial0 via pymavlink. If no heartbeat, telemetry is
    null with a reason; numbers are never invented.

Writes /tmp/farmdrone-status.json on the Pi. If DASHBOARD_URL is set
(e.g. http://100.105.209.81:8000/farmdrone-status.json — needs a tiny
receiver on the laptop; plain POST will 404 on a static server, which is
fine, the local file is the source of truth), it also POSTs there.

Run on the Pi with the existing venv (pymavlink already installed by
setup_pi_serial.sh in ~/workspace/drone_pi_companion/):
    ~/mavenv/bin/python pi_status.py
Props off. Requires test_link.py to have passed first for telemetry.
"""
import json, os, re, subprocess, sys, time

STATUS_PATH = "/tmp/farmdrone-status.json"
DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "")  # optional POST target
MAV_PORT = "/dev/serial0"
MAV_BAUD = 57600

def run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:
        return ""

def pi_health():
    temp = None
    m = re.search(r"temp=([\d.]+)", run(["vcgencmd", "measure_temp"]))
    if m:
        temp = float(m.group(1))
    try:
        load1 = os.getloadavg()[0]
    except Exception:
        load1 = None
    disk = run(["df", "-h", "/"])
    return {"cpu_temp_c": temp, "load_1m": round(load1, 2) if load1 is not None else None,
            "disk": disk.splitlines()[-1] if disk else None}

def stream_status():
    active = run(["systemctl", "is-active", "farmdrone-stream.service"]) == "active"
    log = run(["journalctl", "-u", "farmdrone-stream.service", "--since", "2 minutes ago",
               "--no-pager"])
    fps = speed = bitrate = None
    for line in reversed(log.splitlines()):
        m = re.search(r"frame=\s*\d+\s+fps=([\d.]+).*bitrate=([\d.]+)kbits/s\s+speed=([\d.]+)x", line)
        if m:
            fps, bitrate, speed = float(m.group(1)), float(m.group(2)), float(m.group(3))
            break
    return {"service_active": active, "fps": fps, "bitrate_kbits": bitrate,
            "speed_x": speed, "last_log_line": log.splitlines()[-1] if log else None}

def telemetry_once():
    """One short MAVLink attempt; returns dict or {'error': ...}. Never blocks long."""
    try:
        from pymavlink import mavutil
    except ImportError:
        return {"error": "pymavlink not installed (run setup_pi_serial.sh)"}
    try:
        link = mavutil.mavlink_connection(MAV_PORT, baud=MAV_BAUD)
        hb = link.wait_heartbeat(timeout=3)
        if hb is None:
            return {"error": "no heartbeat on /dev/serial0 — check wiring/baud (test_link.py)"}
        msg = link.recv_match(type="SYS_STATUS", blocking=True, timeout=2)
        volts = msg.voltage_battery / 1000.0 if msg and msg.voltage_battery != -1 else None
        gps = link.recv_match(type="GPS_RAW_INT", blocking=True, timeout=2)
        return {
            "battery_v": volts,
            "gps_fix": gps.fix_type if gps else None,
            "gps_sats": gps.satellites_visible if gps else None,
            "alt_m": round(gps.alt / 1000.0, 1) if gps and gps.alt else None,
            "mode": None,  # needs HEARTBEAT custom_mode decode; left null rather than guessed
            "armed": bool(hb.base_mode & 128) if hb else None,
        }
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}

def main():
    print("pi_status.py — writing", STATUS_PATH, "every 5 s. Ctrl-C to stop.")
    print("Telemetry needs a working MAVLink link; if it fails, telemetry=null (honest).")
    while True:
        status = {"updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                  "pi": pi_health(), "stream": stream_status(),
                  "telemetry": telemetry_once()}
        with open(STATUS_PATH, "w") as f:
            json.dump(status, f, indent=2)
        if DASHBOARD_URL:
            try:
                import urllib.request
                req = urllib.request.Request(DASHBOARD_URL, data=json.dumps(status).encode(),
                                             headers={"Content-Type": "application/json"}, method="POST")
                urllib.request.urlopen(req, timeout=3)
            except Exception as exc:
                print("POST to dashboard failed (ok if no receiver yet):", exc, file=sys.stderr)
        print(json.dumps(status))
        time.sleep(5)

if __name__ == "__main__":
    main()
