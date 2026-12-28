"""Запись голосовых и кружков (аналог voice-vnote.js)."""
import json
import mimetypes
import shutil
import sys
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QTimer, QUrl, Property, Signal, Slot
from PySide6.QtMultimedia import (QAudioInput, QCamera, QMediaCaptureSession, QMediaDevices, QMediaFormat,
                                  QMediaRecorder)

from devices import pick

mimetypes.add_type("audio/mp4", ".m4a")
mimetypes.add_type("audio/ogg", ".ogg")
mimetypes.add_type("audio/opus", ".opus")
mimetypes.add_type("audio/wav", ".wav")
mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("video/webm", ".webm")

F = QMediaFormat
VOICE = [(F.FileFormat.Ogg, F.AudioCodec.Opus, None, ".ogg"),
         (F.FileFormat.Mpeg4Audio, F.AudioCodec.AAC, None, ".m4a"),
         (F.FileFormat.Wave, F.AudioCodec.Wave, None, ".wav")]
VIDEO = [(F.FileFormat.MPEG4, F.AudioCodec.AAC, F.VideoCodec.H264, ".mp4"),
         (F.FileFormat.WebM, F.AudioCodec.Opus, F.VideoCodec.VP8, ".webm")]


class Recorder(QObject):
    changed = Signal()

    def __init__(self, backend):
        super().__init__(backend)
        self.backend = backend
        self.dir = tempfile.TemporaryDirectory(prefix="matsenger-rec-", ignore_cleanup_errors=True)
        self._out_path = ""
        self.session = QMediaCaptureSession(self)
        self.rec = QMediaRecorder(self)
        self.session.setRecorder(self.rec)
        self.rec.durationChanged.connect(self._tick)
        self.rec.recorderStateChanged.connect(self._state)
        self.rec.errorOccurred.connect(self._error)
        self.mic = self.camera = self.chat = None
        self._active = self._video = self._busy = self._send = False
        self._ms = 0
        self.ping = QTimer(self, interval=2500)
        self.ping.timeout.connect(self._ping)
        backend.peerChanged.connect(self._peer_changed)

    active = Property(bool, lambda s: s._active, notify=changed)
    video = Property(bool, lambda s: s._video, notify=changed)
    busy = Property(bool, lambda s: s._busy, notify=changed)
    ms = Property(int, lambda s: s._ms, notify=changed)
    paused = Property(bool, lambda s: s.rec.recorderState() == QMediaRecorder.RecorderState.PausedState,
                      notify=changed)

    @Slot(QObject)
    def setSink(self, sink):
        self.session.setVideoSink(sink)

    @Slot(bool, result=bool)
    def start(self, video):
        chat = self.backend._cur
        if self._active or not chat or not self.backend._peer()["canSend"]:
            return False
        if pick("mic").isNull():
            self.backend.toast.emit("Микрофон не найден")
            return False
        if video and pick("camera").isNull():
            self.backend.toast.emit("Камера не найдена")
            return False
        for container, audio, vcodec, ext in (VIDEO if video else VOICE):
            fmt = QMediaFormat(container)
            fmt.setAudioCodec(audio)
            if vcodec is not None:
                fmt.setVideoCodec(vcodec)
            if fmt.isSupported(QMediaFormat.ConversionMode.Encode):
                break
        else:
            self.backend.toast.emit("Нет подходящего кодека для записи")
            return False
        self.chat, self._video, self._active, self._busy, self._ms = chat, video, True, False, 0
        self.mic = QAudioInput(pick("mic"), self)
        self.session.setAudioInput(self.mic)
        if video:
            self.camera = QCamera(pick("camera"), self)
            self.session.setCamera(self.camera)
            self.camera.start()
        self.rec.setMediaFormat(fmt)
        prefix = "video_note_" if video else "voice_"
        self._out_path = str(Path(self.dir.name) / f"{prefix}{time.time_ns()}{ext}")
        self.rec.setOutputLocation(QUrl.fromLocalFile(self._out_path))
        self.changed.emit()
        self.rec.record()
        self.ping.start()
        self._ping()
        return True

    @Slot(bool)
    def stop(self, send):
        if not self._active or self._busy:
            return
        self._send = send and self._ms >= 450
        self._busy = True
        self.ping.stop()
        self._action("stop")
        self.changed.emit()
        if self.rec.recorderState() == QMediaRecorder.RecorderState.StoppedState:
            self._finished()
        else:
            self.rec.stop()

    @Slot()
    def togglePause(self):
        if self.paused:
            self.rec.record()
        else:
            self.rec.pause()

    def _tick(self, ms):
        if self._busy:
            return
        self._ms = ms
        self.changed.emit()
        if self._video and ms >= 60000:
            self.stop(True)

    def _state(self, state):
        self.changed.emit()
        if self._active and state == QMediaRecorder.RecorderState.StoppedState:
            self._busy = True
            QTimer.singleShot(0, self._finished)

    def _error(self, _error, text):
        if self._active:
            self.backend.toast.emit("Ошибка записи: " + text)
            self._reset()

    def _release(self):
        self.ping.stop()
        if self.camera:
            self.camera.stop()
            self.session.setCamera(None)
            self.camera.deleteLater()
            self.camera = None
        if self.mic:
            self.session.setAudioInput(None)
            self.mic.deleteLater()
            self.mic = None

    def _reset(self):
        self._active = self._busy = self._send = False
        self._release()
        self.changed.emit()

    def _finished(self):
        if not self._active:
            return
        self._release()
        path = self.rec.actualLocation().toLocalFile() or self._out_path
        if not self._send or not path or not Path(path).is_file():
            return self._reset()
        self._send = False      # второй сигнал остановки не должен отправить повторно
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg and getattr(sys, "frozen", False):
            exe_dir = Path(sys.executable).resolve().parent
            for cand in (exe_dir / "ffmpeg.exe", exe_dir / "_internal" / "ffmpeg.exe", exe_dir / "ffmpeg"):
                if cand.is_file():
                    ffmpeg = str(cand)
                    break
        if not self._video:
            return self._upload(path)
        if not ffmpeg:
            self.backend.toast.emit("Без ffmpeg кружок уйдёт без обрезки")
            return self._upload(path)
        out = str(Path(path).with_name("sq_" + Path(path).stem + ".mp4"))
        process = QProcess(self)

        def done(code, _status):
            process.deleteLater()
            self._upload(out if code == 0 else path, square=code == 0)

        process.finished.connect(done)
        process.start(ffmpeg, ["-y", "-i", path, "-vf", "crop='min(iw,ih)':'min(iw,ih)',scale=480:480,hflip",
                               "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", "-c:a", "aac", out])

    def _upload(self, path, square=False):
        backend, chat = self.backend, self.chat
        endpoint, extra = backend._target(chat)
        reply_to = backend._reply["id"] if backend._reply else None
        backend._reply = None
        fields = {"kind": "video_note" if self._video else "voice", "duration": max(1, round(self._ms / 1000))}
        if not self._video:
            fields["title"] = "Голосовое сообщение"
        elif square:
            fields.update(width=480, height=480)

        def sent(_):
            if backend._cur and backend._cur["key"] == chat["key"]:
                backend._load_history()
            backend.soon.start()
            self._reset()

        def uploaded(meta):
            backend._request(endpoint, sent, {**extra, "text": "", "reply_to": reply_to, "file_id": meta["file_id"]},
                             fail=self._reset)

        backend._upload(path, uploaded, self._reset, fields=fields)

    def _action(self, action):
        c, ws = self.chat, self.backend.ws
        if c and c["type"] == "user" and c["id"] != self.backend.me and ws.isValid():
            ws.sendTextMessage(json.dumps({"typing": c["id"], "action": action}))

    def _ping(self):
        if not self.paused:
            self._action("video_note" if self._video else "voice")

    def _peer_changed(self):
        if not self.backend.token:
            return self._reset()
        cur = self.backend._cur
        if self._active and not self._busy and (not cur or cur["key"] != self.chat["key"]):
            self.stop(False)
