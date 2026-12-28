"""Выбор микрофона, камеры и динамиков, проверка звука."""
import math
import struct
import tempfile
import wave
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, QUrl, Property, Signal, Slot
from PySide6.QtMultimedia import QAudio, QAudioDevice, QAudioFormat, QAudioSource, QMediaDevices

LISTS = {"mic": (QMediaDevices.audioInputs, QMediaDevices.defaultAudioInput),
         "camera": (QMediaDevices.videoInputs, QMediaDevices.defaultVideoInput),
         "speaker": (QMediaDevices.audioOutputs, QMediaDevices.defaultAudioOutput)}


def pick(kind):
    """Выбранное устройство; если его отключили, системное по умолчанию."""
    saved = QSettings().value("devices/" + kind, "")
    every, default = LISTS[kind]
    return next((d for d in every() if bytes(d.id()).hex() == saved), default())


class Devices(QObject):
    changed = Signal()
    levelChanged = Signal()

    def __init__(self):
        super().__init__()
        self.watch = QMediaDevices(self)
        for signal in (self.watch.audioInputsChanged, self.watch.audioOutputsChanged, self.watch.videoInputsChanged):
            signal.connect(self.changed.emit)
        self.source, self._level = None, 0.0
        self.dir = tempfile.TemporaryDirectory(prefix="matsenger-test-", ignore_cleanup_errors=True)

    @Slot(str, result="QVariantList")
    def names(self, kind):
        return ["По умолчанию"] + [d.description() for d in LISTS[kind][0]()]

    @Slot(str, result=int)
    def index(self, kind):
        saved = QSettings().value("devices/" + kind, "")
        return next((i + 1 for i, d in enumerate(LISTS[kind][0]()) if bytes(d.id()).hex() == saved), 0)

    @Slot(str, int)
    def choose(self, kind, i):
        found = LISTS[kind][0]()
        QSettings().setValue("devices/" + kind, bytes(found[i - 1].id()).hex() if 0 < i <= len(found) else "")
        self.changed.emit()
        if kind == "mic" and self.source:
            self.test(True)

    speaker = Property(QAudioDevice, lambda s: pick("speaker"), notify=changed)
    level = Property(float, lambda s: s._level, notify=levelChanged)
    testing = Property(bool, lambda s: s.source is not None, notify=levelChanged)

    @Slot(bool)
    def test(self, on):
        """Индикатор уровня микрофона."""
        if self.source:
            self.source.stop()
            self.source.deleteLater()
        self.source, self._level = None, 0.0
        device = pick("mic")
        if on and not device.isNull():
            fmt = device.preferredFormat()
            code, scale = {QAudioFormat.SampleFormat.Int16: ("h", 32768), QAudioFormat.SampleFormat.Int32: ("i", 2**31),
                           QAudioFormat.SampleFormat.Float: ("f", 1), QAudioFormat.SampleFormat.UInt8: ("B", 255)}.get(
                               fmt.sampleFormat(), ("h", 32768))
            self.source = QAudioSource(device, fmt, self)
            stream = self.source.start()

            def read():
                if not self.source:
                    return
                data = bytes(stream.readAll())
                size = struct.calcsize(code)
                values = memoryview(data[:len(data) // size * size]).cast(code)
                if len(values):
                    middle = 128 if code == "B" else 0
                    self._level = min(1.0, max(abs(v - middle) for v in values) / scale)
                    self.levelChanged.emit()

            if stream and self.source.error() == QAudio.Error.NoError:
                stream.readyRead.connect(read)
        self.levelChanged.emit()

    @Slot(result=str)
    def beep(self):
        path = Path(self.dir.name) / "beep.wav"
        if not path.is_file() or path.stat().st_size == 0:
            with wave.open(str(path), "wb") as out:
                out.setnchannels(1)
                out.setsampwidth(2)
                out.setframerate(44100)
                out.writeframes(b"".join(struct.pack("<h", int(9000 * math.sin(i * 2 * math.pi * 440 / 44100)))
                                         for i in range(44100)))
        return QUrl.fromLocalFile(str(path)).toString()
