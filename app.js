// FarmDrone Dashboard — static frontend, no build step.
// Live data comes from ONE place: the Pi agent (pi-agent/dashboard_agent.py)
//   GET <pi-agent>/api/status  -> { stream:{...}, telemetry:{...}, pi:{...}, ts }
// Video comes directly from MediaMTX HLS. Demo mode simulates all values
// so the page is usable with no hardware connected. Demo is always badged.
const $ = id => document.getElementById(id);
const DEFAULTS = { mtx: '100.105.209.81', agent: 'http://100.113.238.27:8080/api/status', path: 'live/stream' };
const cfg = { ...DEFAULTS, ...JSON.parse(localStorage.getItem('farmdrone-cfg') || '{}') };
let mode = localStorage.getItem('farmdrone-mode') || 'demo'; // 'demo' | 'live'
let drops = 0, lastPublishing = null, lastData = null;
const battHist = [], altHist = [];
let hls = null, demoTimer = null, pollTimer = null;

// Accept both the HTTP agent schema and the pi_status.py file schema
// (stream.fps / bitrate_kbits / speed_x, telemetry.battery_v / alt_m),
// normalising to the agent schema render() expects. Unknown fields stay null.
function normalize(raw) {
  if (!raw || !raw.stream) return raw;
  const s = raw.stream, t = raw.telemetry || {}, p = raw.pi || {};
  if (s.bitrate_kbits != null && s.bitrate_kbps == null) s.bitrate_kbps = s.bitrate_kbits;
  if (s.speed_x != null && s.encode_speed == null) s.encode_speed = s.speed_x;
  if (s.service_active != null && typeof s.service_active === 'boolean') s.service_active = s.service_active ? 'active' : 'inactive';
  if (s.fps != null && s.publishing == null) s.publishing = s.service_active === 'active';
  if (t.battery_v != null && t.voltage_v == null) t.voltage_v = t.battery_v;
  if (t.alt_m != null && t.alt_rel_m == null) t.alt_rel_m = t.alt_m;
  if (typeof t.gps_fix === 'number') t.gps_fix = { 0: 'No fix', 1: 'No fix', 2: '2D fix', 3: '3D fix' }[t.gps_fix] || String(t.gps_fix);
  if (p.cpu_temp_c != null && p.temp_c == null) p.temp_c = p.cpu_temp_c;
  return raw;
}

function hlsUrl() { return `http://${cfg.mtx}:8888/${cfg.path}/index.m3u8`; }
function webrtcUrl() { return `http://${cfg.mtx}:8889/${cfg.path}`; }
function fmtUptime(s) { if (s == null) return '—'; s = Math.floor(s); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), ss = s % 60; return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(ss).padStart(2, '0')}`; }
function ago(ts) { if (!ts) return '—'; const d = Math.floor((Date.now() - ts * 1000) / 1000); return d < 2 ? 'just now' : d < 60 ? `${d}s ago` : `${Math.floor(d / 60)}m ago`; }
function logEvent(text, kind = '') {
  const ul = $('eventLog'); if (ul.querySelector('.muted')) ul.innerHTML = '';
  const li = document.createElement('li'); if (kind) li.className = kind;
  li.textContent = `${new Date().toLocaleTimeString()} — ${text}`;
  ul.prepend(li); while (ul.children.length > 40) ul.lastChild.remove();
}
function drawChart(canvas, data, min, max, color) {
  const c = canvas.getContext('2d'); const W = canvas.width, H = canvas.height;
  c.clearRect(0, 0, W, H); c.strokeStyle = '#2a3340'; c.strokeRect(0.5, 0.5, W - 1, H - 1);
  if (data.length < 2) return;
  c.strokeStyle = color; c.lineWidth = 2; c.beginPath();
  data.forEach((v, i) => { const x = i / (data.length - 1) * (W - 8) + 4; const y = H - 6 - ((v - min) / (max - min || 1)) * (H - 12); i ? c.lineTo(x, y) : c.moveTo(x, y); });
  c.stroke();
}
function render(d) {
  lastData = d;
  $('fpsVal').textContent = d.stream.fps != null ? d.stream.fps.toFixed(1) : '—';
  $('bitrateVal').textContent = d.stream.bitrate_kbps != null ? `${Math.round(d.stream.bitrate_kbps)} kbps` : '—';
  $('resVal').textContent = d.stream.resolution || '—';
  $('uptimeVal').textContent = fmtUptime(d.stream.uptime_s);
  $('dropsVal').textContent = drops;
  $('pubVal').textContent = d.stream.publishing ? 'YES — live/stream' : 'NO';
  $('mtxVal').textContent = d.stream.mediamtx_reachable === false ? 'unreachable' : (d.stream.mediamtx_reachable ? 'reachable' : '—');
  $('ffmpegPid').textContent = d.stream.ffmpeg_pid || '—';
  $('ffmpegCpu').textContent = d.stream.ffmpeg_cpu_pct != null ? `${d.stream.ffmpeg_cpu_pct.toFixed(1)}%` : '—';
  $('encSpeed').textContent = d.stream.encode_speed != null ? `${d.stream.encode_speed.toFixed(2)}×` : '—';
  $('lastFrame').textContent = ago(d.stream.last_frame_ts);
  const slow = (d.stream.fps != null && d.stream.fps < 5) || (d.stream.encode_speed != null && d.stream.encode_speed < 0.5);
  $('encodeWarn').classList.toggle('hidden', !slow);
  const t = d.telemetry || {};
  $('armedVal').textContent = t.armed == null ? '—' : (t.armed ? 'ARMED' : 'disarmed');
  $('modeVal').textContent = t.mode || '—';
  $('battVal').textContent = t.battery_pct != null ? `${Math.round(t.battery_pct)}%` : '—';
  $('battBar').style.width = `${t.battery_pct || 0}%`;
  $('voltVal').textContent = t.voltage_v != null ? `${t.voltage_v.toFixed(1)} V` : '—';
  $('gpsVal').textContent = t.gps_fix != null ? `${t.gps_fix} (${t.gps_sats ?? '—'} sats)` : '—';
  $('altVal').textContent = t.alt_rel_m != null ? `${t.alt_rel_m.toFixed(1)} m` : '—';
  $('speedVal').textContent = t.ground_speed_ms != null ? `${t.ground_speed_ms.toFixed(1)} m/s` : '—';
  $('headVal').textContent = t.heading_deg != null ? `${Math.round(t.heading_deg)}°` : '—';
  $('posVal').textContent = (t.lat != null && t.lon != null) ? `${t.lat.toFixed(5)}, ${t.lon.toFixed(5)}` : '—';
  $('hbVal').textContent = ago(t.last_heartbeat_ts);
  const p = d.pi || {};
  $('piCpu').textContent = p.cpu_pct != null ? `${p.cpu_pct.toFixed(0)}%` : '—';
  $('piCpuBar').style.width = `${p.cpu_pct || 0}%`;
  $('piTemp').textContent = p.temp_c != null ? `${p.temp_c.toFixed(1)} °C` : '—';
  $('piMem').textContent = p.mem_used_pct != null ? `${p.mem_used_pct.toFixed(0)}% used` : '—';
  $('piDisk').textContent = p.disk_used_pct != null ? `${p.disk_used_pct.toFixed(0)}% used` : '—';
  $('piLoad').textContent = p.load_1m != null ? p.load_1m.toFixed(2) : '—';
  $('svcVal').textContent = d.stream.service_active || '—';
  if (t.battery_pct != null) { battHist.push(t.battery_pct); if (battHist.length > 60) battHist.shift(); drawChart($('battChart'), battHist, 0, 100, '#3fb950'); }
  if (t.alt_rel_m != null) { altHist.push(t.alt_rel_m); if (altHist.length > 60) altHist.shift(); drawChart($('altChart'), altHist, -2, Math.max(10, ...altHist), '#58a6ff'); }
  // Drop detection
  if (lastPublishing === true && d.stream.publishing === false) { drops++; logEvent('Stream dropped — publishing stopped (on 2026-11-30 this was RTMP i/o timeout from a slow encoder)', 'bad'); }
  if (lastPublishing === false && d.stream.publishing === true) logEvent('Stream publishing resumed on live/stream', 'good');
  if (d.stream.publishing != null) lastPublishing = d.stream.publishing;
  const pill = $('statusPill');
  if (mode === 'demo') { pill.textContent = 'DEMO'; pill.className = 'pill demo'; }
  else if (d.stream.publishing) { pill.textContent = '● LIVE'; pill.className = 'pill live'; }
  else { pill.textContent = 'OFFLINE'; pill.className = 'pill offline'; }
}
function demoData() {
  const t = Date.now() / 1000;
  return {
    ts: t,
    stream: { publishing: true, fps: 19 + Math.sin(t / 9) * 1.5, bitrate_kbps: 1850 + Math.sin(t / 7) * 120, resolution: '1280×720', uptime_s: 642 + Math.floor(t % 3600), encode_speed: 1.02, ffmpeg_pid: 2164, ffmpeg_cpu_pct: 13.3, mediamtx_reachable: true, service_active: 'active', last_frame_ts: t },
    telemetry: { armed: false, mode: 'STABILIZE', battery_pct: 87 + Math.sin(t / 120) * 2, voltage_v: 12.4, gps_fix: '3D fix', gps_sats: 12, alt_rel_m: 0.4 + Math.max(0, Math.sin(t / 30)) * 2, ground_speed_ms: 0.2, heading_deg: 142, lat: 18.5204, lon: 73.8567, last_heartbeat_ts: t },
    pi: { cpu_pct: 34, temp_c: 52.1, mem_used_pct: 41, disk_used_pct: 38, load_1m: 0.8 },
  };
}
async function pollLive() {
  try {
    const ctl = new AbortController(); setTimeout(() => ctl.abort(), 3500);
    const r = await fetch(cfg.agent, { signal: ctl.signal });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    render(normalize(await r.json()));
    $('videoState').textContent = 'Live — HLS from MediaMTX';
  } catch (e) {
    render({ ts: Date.now() / 1000, stream: { publishing: false, mediamtx_reachable: false, service_active: 'agent unreachable' }, telemetry: {}, pi: {} });
    $('videoState').textContent = `Live agent unreachable (${e.message}) — check Pi agent is running, see README`;
  }
}
function startVideo() {
  const v = $('video');
  if (hls) { hls.destroy(); hls = null; }
  if (mode === 'demo') { v.removeAttribute('src'); v.load(); $('videoOverlay').style.display = 'flex'; return; }
  $('videoOverlay').style.display = 'none';
  const url = hlsUrl();
  if (v.canPlayType('application/vnd.apple.mpegurl')) { v.src = url; v.play().catch(() => {}); }
  else if (window.Hls && Hls.isSupported()) { hls = new Hls({ lowLatencyMode: true }); hls.loadSource(url); hls.attachMedia(v); hls.on(Hls.Events.MANIFEST_PARSED, () => v.play().catch(() => {})); }
  else { v.src = url; }
}
function setMode(m) {
  mode = m; localStorage.setItem('farmdrone-mode', m);
  clearInterval(demoTimer); clearInterval(pollTimer); demoTimer = pollTimer = null;
  $('modeBtn').textContent = m === 'live' ? 'Switch to Demo' : 'Switch to Live';
  $('videoState').textContent = m === 'live' ? 'Live — connecting…' : 'Demo feed — no camera connected';
  startVideo();
  if (m === 'demo') { render(demoData()); demoTimer = setInterval(() => render(demoData()), 2000); }
  else { pollLive(); pollTimer = setInterval(pollLive, 2000); }
}
function init() {
  $('cfgMtx').value = cfg.mtx; $('cfgAgent').value = cfg.agent; $('cfgPath').value = cfg.path;
  $('webrtcLink').href = webrtcUrl(); $('hlsLink').href = hlsUrl();
  $('modeBtn').onclick = () => setMode(mode === 'live' ? 'demo' : 'live');
  $('saveCfg').onclick = () => { cfg.mtx = $('cfgMtx').value.trim(); cfg.agent = $('cfgAgent').value.trim(); cfg.path = $('cfgPath').value.trim(); localStorage.setItem('farmdrone-cfg', JSON.stringify(cfg)); $('webrtcLink').href = webrtcUrl(); $('hlsLink').href = hlsUrl(); logEvent('Settings saved — reconnecting', 'good'); setMode(mode); };
  $('testBtn').onclick = async () => { $('testResult').textContent = 'Testing…'; try { const r = await fetch(cfg.agent); $('testResult').textContent = r.ok ? 'Agent OK ✓' : `Agent HTTP ${r.status}`; } catch (e) { $('testResult').textContent = `Agent unreachable: ${e.message}`; } };
  $('snapBtn').onclick = () => { const v = $('video'); if (!v.videoWidth) { alert('No video frame to capture yet.'); return; } const c = document.createElement('canvas'); c.width = v.videoWidth; c.height = v.videoHeight; c.getContext('2d').drawImage(v, 0, 0); const a = document.createElement('a'); a.download = `farmdrone-${new Date().toISOString().replace(/[:.]/g, '-')}.png`; a.href = c.toDataURL('image/png'); a.click(); };
  setInterval(() => { $('clock').textContent = new Date().toLocaleTimeString(); }, 1000);
  $('clock').textContent = new Date().toLocaleTimeString();
  setMode(mode);
  logEvent('Dashboard opened in ' + mode.toUpperCase() + ' mode');
}
document.addEventListener('DOMContentLoaded', init);
