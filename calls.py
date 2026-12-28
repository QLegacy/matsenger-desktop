"""Звонки MatSenger, совместимые с веб-версией (static/js/calls.js).

WebRTC работает в окне QtWebEngine, сигналы /api/call и WebSocket идут через Backend.
Импортировать в main.py нужно сверху, до создания QApplication.
"""
import json
import os
import sys
import uuid

from PySide6.QtCore import QObject, QUrl, Qt, Slot
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView

BASE = os.environ.get("MATSENGER_URL", "https://m.quadlegacy.cyou")

HTML = r"""<!doctype html><meta charset="utf-8">
<style>
body{margin:0;height:100vh;overflow:hidden;background:#141218;color:#e6e0e9;font:15px system-ui,sans-serif;
  display:flex;flex-direction:column;align-items:center;justify-content:center;gap:12px}
#rv{position:fixed;inset:0;width:100%;height:100%;object-fit:cover;z-index:-1}
#lv{position:fixed;right:12px;top:12px;width:120px;border-radius:14px;transform:scaleX(-1)}
#name{font-size:24px;font-weight:600;text-shadow:0 1px 6px #000}
#st{text-shadow:0 1px 6px #000}
#bar{position:fixed;bottom:20px;display:flex;gap:10px}
button{border:0;border-radius:28px;height:52px;padding:0 18px;font:600 14px system-ui;background:#36343b;color:#fff;cursor:pointer}
.ok{background:#1e8e3e}.no{background:#b3261e}.off{background:#e6e0e9;color:#141218}
[hidden]{display:none!important}
</style>
<video id="rv" autoplay playsinline muted hidden></video><video id="lv" autoplay playsinline muted hidden></video>
<audio id="ra" autoplay></audio>
<div id="name"></div><div id="st"></div>
<div id="bar">
 <button id="yes" class="ok" hidden>Принять</button>
 <button id="mic" hidden>Микрофон</button>
 <button id="cam" hidden>Камера</button>
 <button id="end" class="no">Сбросить</button>
</div>
<script>
const CFG = __CFG__, $ = id => document.getElementById(id);
const RTC = { iceServers: [{ urls: 'stun:stun.l.google.com:19302' }, { urls: 'stun:stun1.l.google.com:19302' }] };
let pc = null, stream = null, pending = [], done = false, incoming = CFG.incoming;
let ring = null, timer = null, noAnswer = null, lost = null, chain = Promise.resolve();

const out = (tag, data) => console.log(tag + ':' + data);
const send = (kind, extra) => out('SIG', JSON.stringify({ to: CFG.peer, call_id: CFG.id, kind, ...extra }));
const status = t => $('st').textContent = t;

function beep(on) {
  clearInterval(ring);
  if (!on) return;
  const ctx = beep.ctx || (beep.ctx = new AudioContext());
  const play = () => (incoming ? [587, 784] : [440]).forEach((f, i) => {
    const o = ctx.createOscillator(), g = ctx.createGain(), t = ctx.currentTime + i * 0.24;
    o.frequency.value = f; g.gain.setValueAtTime(0.06, t); g.gain.exponentialRampToValueAtTime(0.001, t + 0.35);
    o.connect(g); g.connect(ctx.destination); o.start(t); o.stop(t + 0.37);
  });
  play(); ring = setInterval(play, 2400);
}

function finish(text, notify) {
  if (done) return;
  done = true;
  if (notify) send(notify);
  beep(false); clearInterval(timer); clearTimeout(noAnswer); clearTimeout(lost);
  stream?.getTracks().forEach(t => t.stop());
  pc?.close();
  status(text);
  setTimeout(() => out('STATE', 'done'), 1200);
}

function connected() {
  if (timer) return;
  beep(false); clearTimeout(noAnswer);
  const from = Date.now();
  const tick = () => {
    const s = Math.floor((Date.now() - from) / 1000);
    status(String(Math.floor(s / 60)).padStart(2, '0') + ':' + String(s % 60).padStart(2, '0'));
  };
  tick(); timer = setInterval(tick, 1000);
}

async function setup(video) {
  const audio = { echoCancellation: true, noiseSuppression: true, autoGainControl: true };
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio, video });
  } catch (e) {
    if (!video) throw new Error('Нет доступа к микрофону');
    stream = await navigator.mediaDevices.getUserMedia({ audio });   // камеры нет
  }
  if (done) { stream.getTracks().forEach(t => t.stop()); throw new Error('отменено'); }
  pc = new RTCPeerConnection(RTC);
  stream.getTracks().forEach(t => pc.addTrack(t, stream));
  pc.onicecandidate = e => { if (e.candidate && !done) send('ice', { candidate: e.candidate.toJSON() }); };
  pc.ontrack = e => {
    const s = e.streams[0] || new MediaStream([e.track]);
    $('ra').srcObject = s;
    if (e.track.kind === 'video') { $('rv').srcObject = s; $('rv').hidden = false; }
  };
  pc.onconnectionstatechange = () => {
    clearTimeout(lost);
    if (pc.connectionState === 'connected') connected();
    else if (pc.connectionState === 'failed') finish('Соединение потеряно', 'end');
    else if (pc.connectionState === 'disconnected') lost = setTimeout(() => finish('Соединение потеряно', 'end'), 5000);
  };
  const hasVideo = stream.getVideoTracks().length > 0;
  $('lv').srcObject = stream; $('lv').hidden = !hasVideo;
  $('mic').hidden = false; $('cam').hidden = !hasVideo;
  return hasVideo;
}

async function remote(sdp) {
  await pc.setRemoteDescription(sdp);
  for (const c of pending.splice(0)) await pc.addIceCandidate(c).catch(() => {});
}

async function reply(kind, extra) {
  const a = await pc.createAnswer();
  await pc.setLocalDescription(a);
  send(kind, { ...extra, sdp: { type: a.type, sdp: a.sdp, ...extra?.bps && { bps: extra.bps } } });
}

async function limit(bps) {
  for (const s of pc.getSenders()) {
    const p = s.getParameters();
    if (!s.track || !p.encodings?.length) continue;
    p.encodings[0].maxBitrate = s.track.kind === 'audio' ? bps : bps <= 8000 ? 100000 : bps <= 14000 ? 180000 : 600000;
    await s.setParameters(p).catch(() => {});
  }
}

async function call() {
  status('Вызов…'); beep(true);
  const video = await setup(CFG.video);
  const o = await pc.createOffer();
  await pc.setLocalDescription(o);
  send('offer', { video, sdp: { type: o.type, sdp: o.sdp } });
  noAnswer = setTimeout(() => finish('Нет ответа', 'end'), 35000);
}

async function accept() {
  incoming = false; beep(false); clearTimeout(noAnswer);
  $('yes').hidden = true; $('end').textContent = 'Завершить';
  out('STATE', 'active'); status('Соединение…');
  const video = await setup(CFG.video);
  await remote(CFG.sdp);
  await reply('answer', { video });
}

const fail = e => finish(e.message || 'Ошибка звонка', CFG.incoming ? 'reject' : 'end');

async function handle(m) {
  if (done || m.call_id !== CFG.id) return;
  if (m.sync) { if (incoming) finish('Отвечено на другом устройстве'); return; }
  if (m.kind === 'ice' && m.candidate) {
    if (pc?.remoteDescription) await pc.addIceCandidate(m.candidate).catch(() => {});
    else pending.push(m.candidate);
  } else if (m.kind === 'answer' && pc?.signalingState === 'have-local-offer') {
    clearTimeout(noAnswer); beep(false); status('Соединение…');
    await remote(m.sdp);
  } else if (m.kind === 'reoffer' && pc) {          // веб меняет качество на ходу
    const bps = m.sdp.bps || 16000;
    await remote({ type: m.sdp.type, sdp: m.sdp.sdp });
    await reply('reanswer', { mode: m.mode, bps });
    await limit(bps);
  } else if (m.kind === 'bitrate' && pc) {
    await limit(m.sdp?.bps || 16000);
  } else if (['end', 'reject', 'busy'].includes(m.kind)) {
    finish(m.kind === 'busy' ? 'Абонент занят' : m.kind === 'reject' ? 'Звонок отклонён' : 'Звонок завершён');
  }
}
function onSignal(m) { chain = chain.then(() => handle(m)).catch(e => console.warn(e)); }

function toggle(kind, id) {
  stream?.getTracks().filter(t => t.kind === kind).forEach(t => {
    t.enabled = !t.enabled;
    $(id).classList.toggle('off', !t.enabled);
  });
}
$('mic').onclick = () => toggle('audio', 'mic');
$('cam').onclick = () => toggle('video', 'cam');
$('yes').onclick = () => accept().catch(fail);
$('end').onclick = () => finish('Звонок завершён', incoming ? 'reject' : 'end');

$('name').textContent = CFG.name;
if (incoming) {
  status(CFG.video ? 'Входящий видеозвонок…' : 'Входящий аудиозвонок…');
  $('yes').hidden = false; $('end').textContent = 'Отклонить';
  out('STATE', 'incoming'); beep(true);
  noAnswer = setTimeout(() => finish('Пропущенный звонок'), 40000);
} else {
  $('end').textContent = 'Завершить';
  out('STATE', 'active');
  call().catch(fail);
}
</script>"""


class CallPage(QWebEnginePage):
    def __init__(self, on_message, parent):
        super().__init__(parent)
        self.on_message = on_message
        self.settings().setAttribute(QWebEngineSettings.PlaybackRequiresUserGesture, False)
        if hasattr(self, "permissionRequested"):        # Qt 6.8+
            self.permissionRequested.connect(lambda p: p.grant())
        else:
            self.featurePermissionRequested.connect(lambda url, feature: self.setFeaturePermission(
                url, feature, QWebEnginePage.PermissionGrantedByUser))

    def acceptNavigationRequest(self, url, kind, main_frame):
        return url.scheme() == "data" or url.host() == QUrl(BASE).host()

    def javaScriptConsoleMessage(self, level, message, line, source):
        tag, _, data = message.partition(":")
        if tag in ("SIG", "STATE"):
            self.on_message(tag, data)
        else:
            print("call:", message, file=sys.stderr)


class CallWindow(QWebEngineView):
    def __init__(self, calls, cfg):
        super().__init__()
        self.calls, self.cfg, self.state, self.ready, self.queue = calls, cfg, "", False, []
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.setWindowTitle("Звонок: " + cfg["name"])
        self.resize(420, 620)
        self.setPage(CallPage(self.message, self))
        self.loadFinished.connect(self.loaded)
        code = json.dumps(cfg).replace("<", "\\u003c")
        self.page().setHtml(HTML.replace("__CFG__", code), QUrl(BASE + "/"))

    def signal(self, event):
        if self.ready:
            self.page().runJavaScript(f"onSignal({json.dumps(event)})")
        else:
            self.queue.append(event)

    def loaded(self, ok):
        self.ready = True
        for event in self.queue:
            self.signal(event)
        self.queue = []

    def message(self, tag, data):
        if tag == "SIG":
            self.calls.send(json.loads(data))
        else:
            self.state = data
            if data == "done":
                self.close()

    def showEvent(self, event):
        super().showEvent(event)
        if sys.platform == "win32":
            try:
                import ctypes
                hwnd = ctypes.c_void_p(int(self.winId()))
                val = ctypes.c_int(1)
                dwm = ctypes.windll.dwmapi
                if dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(val), ctypes.sizeof(val)) != 0:
                    dwm.DwmSetWindowAttribute(hwnd, 19, ctypes.byref(val), ctypes.sizeof(val))
            except Exception:
                pass

    def closeEvent(self, event):
        # на Windows освобождаем камеру/микрофон сразу при закрытии крестиком
        try:
            if self.ready:
                self.page().runJavaScript("try{stream?.getTracks().forEach(t=>t.stop());pc?.close()}catch(e){}")
        except Exception:
            pass
        # окно закрыли крестиком: собеседнику тоже надо сообщить
        if self.state != "done" and self.calls.window is self:
            self.calls.send({"to": self.cfg["peer"], "call_id": self.cfg["id"],
                             "kind": "reject" if self.state == "incoming" else "end"})
        if self.calls.window is self:
            self.calls.window = None
        super().closeEvent(event)


class Calls(QObject):
    def __init__(self, backend):
        super().__init__(backend)
        self.backend, self.window, self.token, self.early = backend, None, "", {}
        self.original = backend._handle
        backend._handle = self.handle       # вместо «ответить можно в веб-версии»
        backend.changed.connect(self.account_changed)

    def send(self, body):
        if self.backend.token == self.token:
            self.backend._request("/api/call", body=body)

    def open(self, **cfg):
        self.token = self.backend.token
        self.window = CallWindow(self, cfg)
        self.window.show()
        self.window.raise_()
        self.window.activateWindow()

    @Slot(bool)
    def start(self, video):
        chat = self.backend._cur
        if not chat or chat["type"] != "user" or chat["id"] <= 0 or chat["id"] == self.backend.me:
            return
        if self.window:
            self.backend.toast.emit("Уже идёт другой звонок")
            return
        self.open(id=uuid.uuid4().hex, peer=chat["id"], name=chat["name"], video=video, incoming=False)

    def handle(self, event):
        if not event.get("call"):
            return self.original(event)
        ident, kind, window = event.get("call_id"), event.get("kind"), self.window
        if window and window.cfg["id"] == ident:
            if kind != "offer":
                window.signal(event)
        elif event.get("sync"):
            self.early.pop(ident, None)
        elif kind == "offer":
            if window:
                self.backend._request("/api/call", body={"to": event["from"], "call_id": ident, "kind": "busy"})
                return
            name = event.get("name") or f"User {event['from']}"
            self.open(id=ident, peer=event["from"], name=name, video=bool(event.get("video")),
                      sdp=event["sdp"], incoming=True)
            for early in self.early.pop(ident, []):
                self.window.signal(early)
            self.backend.notify.emit(name, "Входящий звонок", "")
        elif kind == "ice":                 # кандидат обогнал сам вызов
            if len(self.early) > 20:
                self.early.clear()
            self.early.setdefault(ident, []).append(event)
        elif kind in ("end", "reject"):
            self.early.pop(ident, None)

    def account_changed(self):
        if self.window and self.backend.token != self.token:
            self.window.close()


def patch(engine, qml, backend):
    """Подключает звонки и оживляет кнопки в шапке чата."""
    engine._calls = Calls(backend)
    engine.rootContext().setContextProperty("calls", engine._calls)
    for tip, video in (("Аудиозвонок", "false"), ("Видеозвонок", "true")):
        old = f'tip: "{tip}"; onClicked: win.soon()'
        if old not in qml:
            print(f"calls.py: кнопка «{tip}» не найдена в main.py", file=sys.stderr)
        qml = qml.replace(old, f'tip: "{tip}"; onClicked: calls.start({video})')
    return qml
