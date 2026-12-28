"""Локальный кэш файлов MatSenger: ~/.matsenger/mdata/filestore/"""
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

from PySide6.QtCore import QObject, QStandardPaths, QTimer, QUrl, Property, Signal, Slot
from PySide6.QtGui import QDesktopServices
from PySide6.QtNetwork import QNetworkReply, QNetworkRequest

def _default_data_dir():
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        if base:
            return Path(base) / "MatSenger" / "mdata"
    return Path.home() / ".matsenger/mdata"


DATA = _default_data_dir()                  # здесь и сессия, и фото
ROOT = DATA / "filestore"
IMAGES = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
UNSAFE = {
    ".desktop", ".sh", ".run", ".appimage", ".jar", ".py", ".pl", ".exe", ".bin",
    ".bat", ".cmd", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh",
    ".msi", ".msp", ".com", ".scr", ".pif", ".hta", ".lnk", ".reg", ".dll", ".cpl", ".msc",
}


def prepare_data(old_session):
    """Создаёт mdata/ и переносит туда сессию и кэш из старых мест."""
    DATA.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        os.chmod(DATA, 0o700)
    moves = [
        (Path.home() / ".matsenger/macc/filestore", ROOT),
        (old_session, DATA / "session.json"),
    ]
    legacy_data = Path.home() / ".matsenger/mdata"
    if sys.platform == "win32" and legacy_data != DATA and legacy_data.exists():
        for item in ("session.json", "accounts.json", "filestore", "tilcayo"):
            moves.append((legacy_data / item, DATA / item))
    for old, new in moves:
        try:
            if old.exists() and not new.exists():
                shutil.move(str(old), str(new))
        except OSError as error:
            print(f"Не удалось перенести {old}: {error}")
    session_file = DATA / "session.json"
    if os.name != "nt" and session_file.exists():
        os.chmod(session_file, 0o600)


_WIN_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def clean(name):
    raw = str(name).replace("\\", "/").split("/")[-1]
    raw = _WIN_BAD.sub("_", raw).lstrip(".").rstrip(". ")
    if not raw:
        return "file"
    p = Path(raw)
    stem, suffix = p.stem, p.suffix
    if len(suffix) > 20:
        suffix = ""
        stem = raw
    max_stem = max(1, 120 - len(suffix))
    stem = stem[:max_stem].rstrip(". ")
    if not stem:
        return "file"
    if stem.split(".", 1)[0].upper() in _WIN_RESERVED:
        stem = "_" + stem
    return stem + suffix


CATS = [("img", "Изображения", "#4da3ff"), ("sticker", "Стикеры", "#ffa24d"), ("voice", "Голосовые", "#b6d94c"),
        ("gif", "GIF", "#4fc978"), ("video", "Видео", "#00a6b4"), ("audio", "Аудио", "#b57cf0"), ("doc", "Файлы", "#2f6fe0")]


def category(e):
    kind, ext = e.get("kind", ""), Path(e["name"]).suffix.lower()
    if kind == "sticker":
        return "sticker"
    if ext == ".gif":
        return "gif"
    if kind == "voice" or ext in (".ogg", ".oga", ".opus"):
        return "voice"
    if kind in ("video", "video_note") or ext in (".mp4", ".webm", ".mkv", ".mov"):
        return "video"
    if kind == "audio" or ext in (".mp3", ".m4a", ".flac", ".wav"):
        return "audio"
    return "img" if kind == "photo" or ext in IMAGES else "doc"


def human(n):
    if n >= 1073741824:
        return f"{n / 1073741824:.2f} ГБ"
    return f"{n / 1048576:.1f} МБ" if n >= 1048576 else f"{n / 1024:.0f} КБ"


class FileStore(QObject):
    changed = Signal()
    ready = Signal(str, str)

    def __init__(self, backend, url_for):
        super().__init__(backend)
        self.backend, self.url_for = backend, url_for
        self.waiting, self.checked = {}, set()
        ROOT.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            os.chmod(ROOT, 0o700)  # в кэше личные файлы
        try:
            self.index = json.loads((ROOT / "index.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.index = {}
        self.redraw = QTimer(self, singleShot=True, interval=150)
        self.redraw.timeout.connect(backend.messagesChanged.emit)

    # ---------- диск ----------
    def path(self, ident):
        e = self.index.get(str(ident))
        if not e:
            return None
        p = ROOT / e["dir"] / e["name"]
        return p if p.is_file() else None

    def _save_index(self):
        tmp = ROOT / "index.tmp"
        tmp.write_text(json.dumps(self.index, ensure_ascii=False), encoding="utf-8")
        for attempt in range(3):
            try:
                tmp.replace(ROOT / "index.json")
                break
            except PermissionError:
                if attempt == 2:
                    raise
                time.sleep(0.05)
        self.changed.emit()

    def _store(self, ident, name, chat, data=None, source=None, etag="", modified="", kind=""):
        ident, name = str(ident), clean(name)
        folder = hashlib.sha1(ident.encode()).hexdigest()
        try:
            shutil.rmtree(ROOT / folder, ignore_errors=True)
            (ROOT / folder).mkdir()
            target = ROOT / folder / name
            if source:
                shutil.copyfile(source, target)
            else:
                target.write_bytes(data)
            self.index[ident] = {"dir": folder, "name": name, "chat": chat, "size": target.stat().st_size,
                                 "used": time.time(), "kind": kind, "etag": etag, "modified": modified}
            self._prune(keep=ident)
            self._save_index()
            return target
        except OSError as error:
            self.backend.toast.emit(f"Кэш: {error}")
            return None

    def _drop(self, ident):
        e = self.index.pop(ident, None)
        if e:
            shutil.rmtree(ROOT / e["dir"], ignore_errors=True)

    def _prune(self, keep=None):
        days = self._get("days", 0)
        for ident, e in list(self.index.items()):
            if days and ident != keep and time.time() - e["used"] > days * 86400:
                self._drop(ident)
        # сначала лимит медиа (всё, кроме файлов), затем общий
        for limit, media_only in ((self._get("media", 102400), True), (self._get("limit", 1024), False)):
            rows = [kv for kv in self.index.items() if not media_only or category(kv[1]) != "doc"]
            total = sum(e["size"] for _, e in rows)
            for ident, e in sorted(rows, key=lambda kv: kv[1]["used"]):
                if total <= limit * 1048576:
                    break
                if ident != keep:
                    total -= e["size"]
                    self._drop(ident)

    # ---------- сеть ----------
    def fetch(self, ident, name, chat, done=None, kind=""):
        """Скачивает файл. Если копия есть, спрашивает сервер, изменилась ли она."""
        ident = str(ident)
        if ident in self.waiting:
            if done:
                self.waiting[ident].append(done)
            return
        request = QNetworkRequest(QUrl(self.url_for(ident)))
        e = self.index.get(ident) if self.path(ident) else None
        if e and e.get("etag"):
            request.setRawHeader(b"If-None-Match", e["etag"].encode("latin-1"))
        if e and e.get("modified"):
            request.setRawHeader(b"If-Modified-Since", e["modified"].encode("latin-1"))
        self.waiting[ident] = [done] if done else []
        token = self.backend.token
        reply = self.backend.net.get(request)

        def finished():
            reply.deleteLater()
            callbacks = self.waiting.pop(ident, [])
            if token != self.backend.token:
                return
            status = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
            target = self.path(ident)  # без связи или при 304 остаётся локальная копия
            if reply.error() == QNetworkReply.NoError and status == 200:
                pairs = {bytes(k).lower(): bytes(v).decode("latin-1") for k, v in reply.rawHeaderPairs()}
                head = lambda h: pairs.get(h.lower(), "")
                target = self._store(ident, name, chat, data=bytes(reply.readAll()),
                                     etag=head(b"ETag"), modified=head(b"Last-Modified"), kind=kind or (e or {}).get("kind", ""))
                self.redraw.start()
            for callback in callbacks:
                callback(target)

        reply.finished.connect(finished)

    # ---------- связь с клиентом ----------
    def wrap(self, view, raw, chat):
        """Картинки и видеостикеры в переписке показываются из кэша."""
        key = "image" if view["image"] else "video" if view.get("video") else ""
        if not key:
            return view
        ident, name = view["id"], raw.get("file_name") or view["id"] + (".jpg" if key == "image" else ".webm")
        local = self.path(ident)
        if local:
            self.index[ident]["used"] = time.time()
            e = self.index[ident]
            if ident not in self.checked and (e.get("etag") or e.get("modified")):
                self.checked.add(ident)
                self.fetch(ident, name, chat, kind=raw.get("kind", ""))
        elif ident not in self.checked or ident in self.waiting:
            self.checked.add(ident)
            self.fetch(ident, name, chat, kind=raw.get("kind", ""))
        else:
            return view  # не удалось сохранить: берём с сервера
        view[key] = QUrl.fromLocalFile(str(local)).toString() if local else view[key]
        return view

    @Slot(str, str, str)
    def load(self, ident, name, chat):
        """Готовит локальную копию для проигрывателя."""
        def done(p):
            self.ready.emit(ident, QUrl.fromLocalFile(str(p)).toString() if p else "")

        local = self.path(ident)
        if local:
            self.index[ident]["used"] = time.time()
            done(local)
        else:
            self.fetch(ident, name, chat, done, kind="audio")

    def put(self, meta, source, chat):
        self._store(meta["file_id"], Path(source).name, chat, source=source, kind=meta.get("kind", ""))

    def save(self, ident, name, chat):
        """Копия из кэша в «Загрузки»."""
        def copy(source):
            if not source:
                return self.backend.toast.emit("Не удалось скачать файл")
            folder = Path(QStandardPaths.writableLocation(QStandardPaths.DownloadLocation) or Path.home())
            try:
                folder.mkdir(parents=True, exist_ok=True)
                safe = Path(clean(name))
                target, n = folder / safe, 1
                while target.exists():
                    target, n = folder / f"{safe.stem} ({n}){safe.suffix}", n + 1
                shutil.copyfile(source, target)
                self.backend.toast.emit(f"Сохранено: {target}")
            except OSError as error:
                self.backend.toast.emit(f"Не удалось сохранить: {error}")

        local = self.path(ident)
        if local:
            copy(local)
        else:
            self.fetch(ident, name, chat, copy)

    # ---------- для настроек ----------
    def _items(self):
        rows = sorted(self.index.items(), key=lambda kv: kv[1]["used"], reverse=True)
        return [{"id": i, "name": e["name"], "chat": e["chat"], "size": human(e["size"]),
                 "thumb": QUrl.fromLocalFile(str(ROOT / e["dir"] / e["name"])).toString()
                 if Path(e["name"]).suffix.lower() in IMAGES else ""} for i, e in rows]

    items = Property("QVariantList", _items, notify=changed)
    total = Property(str, lambda s: human(sum(e["size"] for e in s.index.values())), notify=changed)

    def _get(self, key, default):
        return self.backend.settings.value("cache/" + key, default, type=int)

    def _put(self, key, value):
        self.backend.settings.setValue("cache/" + key, value)
        self._prune()
        self._save_index()

    limit = Property(int, lambda s: s._get("limit", 1024), lambda s, v: s._put("limit", v), notify=changed)
    media = Property(int, lambda s: s._get("media", 102400), lambda s, v: s._put("media", v), notify=changed)
    days = Property(int, lambda s: s._get("days", 0), lambda s, v: s._put("days", v), notify=changed)

    def _cats(self):
        sizes = {}
        for e in self.index.values():
            sizes[category(e)] = sizes.get(category(e), 0) + e["size"]
        total = sum(sizes.values()) or 1
        return [{"key": k, "label": label, "color": color, "bytes": float(sizes.get(k, 0)),
                 "size": human(sizes.get(k, 0)), "share": sizes.get(k, 0) / total} for k, label, color in CATS]

    cats = Property("QVariantList", _cats, notify=changed)

    def _disk(self):
        used = sum(e["size"] for e in self.index.values())
        try:
            total = shutil.disk_usage(ROOT).total
        except OSError:
            return 0.0
        return (used / total * 100) if total > 0 else 0.0

    disk = Property(float, _disk, notify=changed)

    @Slot("QVariantList")
    def removeCats(self, keys):
        self.remove([i for i, e in self.index.items() if category(e) in keys])

    @Slot(str)
    def open(self, ident):
        p = self.path(ident)
        if not p:
            return
        if p.suffix.lower() in UNSAFE:
            self.backend.toast.emit("Этот тип файла может запускать программы, открытие отключено")
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(p)))

    @Slot("QVariantList")
    def remove(self, idents):
        for ident in idents:
            self._drop(str(ident))
        self._save_index()
        self.backend.messagesChanged.emit()