#!/usr/bin/env python3
"""MatSenger: настольный клиент для Linux (PySide6, Material Design 3).

pip install "PySide6>=6.7"
python3 main.py
"""
import hashlib
import json
import mimetypes
import os
import re
import sys
import tempfile
import time
from datetime import date, datetime
from html import escape
from pathlib import Path
from urllib.parse import quote

from PySide6.QtCore import (QAbstractNativeEventFilter, QByteArray, QCoreApplication, QFile, QIODevice, QObject, QPointF,
                            QSettings, QStandardPaths, Qt, QTimer, QUrl, Property, Signal, Slot)
from PySide6.QtGui import (QAction, QClipboard, QColor, QFont, QFontDatabase, QGuiApplication, QIcon, QImageReader,
                           QPainter, QPixmap, QPolygonF, QWindow)
from PySide6.QtNetwork import (QHttpMultiPart, QHttpPart, QLocalServer, QLocalSocket,
                               QNetworkAccessManager, QNetworkReply, QNetworkRequest)
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuickControls2 import QQuickStyle
from PySide6.QtWebSockets import QWebSocket

from filestore import DATA, FileStore, prepare_data
from recorder import Recorder
from devices import Devices
import calls
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("image/png", ".png")
mimetypes.add_type("image/jpeg", ".jpg")
mimetypes.add_type("image/jpeg", ".jpeg")
mimetypes.add_type("video/webm", ".webm")
mimetypes.add_type("video/mp4", ".mp4")
mimetypes.add_type("audio/mpeg", ".mp3")
mimetypes.add_type("audio/mp4", ".m4a")
mimetypes.add_type("audio/ogg", ".ogg")
mimetypes.add_type("audio/opus", ".opus")
mimetypes.add_type("audio/wav", ".wav")

STICKER_BOT = -1            # чат с @stickers, как в веб-версии

BASE = os.environ.get("MATSENGER_URL", "https://m.quadlegacy.cyou")
SESSION = DATA / "session.json"
OLD_SESSION = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "matsenger/session.json"
RES_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
FONTS = RES_DIR / "fonts"

# Ключи приложения из MatSenger Core (https://m.quadlegacy.cyou/auth).
# Если заполнить, при входе нужен только номер телефона.
# Это ключи приложения, а не токен аккаунта: токен сюда не вписывайте.
API_ID = 84537649       # например 12345678
API_HASH = "4f6d8a5b3b4d6f4af59c3a4024d238c2"    # например "0123abcd..."

URL_RE = re.compile(r"https?://[^\s<>\"']+")
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()


def tm(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M") if ts else ""


def day_label(ts):
    if not ts:
        return ""
    d, today = date.fromtimestamp(ts), date.today()
    diff = (today - d).days
    if diff in (0, 1):
        return ("Сегодня", "Вчера")[diff]
    return f"{d.day} {MONTHS[d.month - 1]}" + ("" if d.year == today.year else f" {d.year}")


def uname(u):
    name = " ".join(filter(None, [u.get("first_name"), u.get("last_name")])).strip()
    return name or ("@" + u["username"] if u.get("username") else f"User {u.get('id')}")


def media_url(path):
    if not path:
        return ""
    return BASE + path if path.startswith("/") else path


def birthday_text(value):
    """'2000-05-01' -> '1 мая 2000 г. (26 лет)'."""
    try:
        d = date.fromisoformat(value)
    except ValueError:
        return value
    today = date.today()
    age = today.year - d.year - ((today.month, today.day) < (d.month, d.day))
    word = "лет" if 11 <= age % 100 <= 14 else {1: "год", 2: "года", 3: "года", 4: "года"}.get(age % 10, "лет")
    return f"{d.day} {MONTHS[d.month - 1]} {d.year} г." + (f" ({age} {word})" if age >= 0 else "")


def linkify(text):
    """Экранированный текст с кликабельными ссылками для StyledText."""
    out, last = [], 0
    for found in URL_RE.finditer(text):
        url = found.group(0).rstrip(".,!?;:")
        out += [escape(text[last:found.start()]), f'<a href="{escape(url)}">{escape(url)}</a>']
        last = found.start() + len(url)
    out.append(escape(text[last:]))
    return "".join(out).replace("\n", "<br>")


TOKEN_RE = re.compile(
    r"https?://[^\s<>\"']+"
    r"|(?<![\w@./-])(?:[a-z0-9-]+\.)+(?:ru|com|org|net|io|dev|me|gg|tv|app|xyz|info|biz|co|uk|de|ua|by|kz|su|pro|club|online|site|store|tech|ai|cyou)(?![\w-])(?:/[^\s<>\"']*)?"
    r"|(?<![\w@./])@[a-z0-9_]{3,32}", re.I)


def message_html(text):
    """Текст сообщения со ссылками и @username."""
    out, last = [], 0
    for found in TOKEN_RE.finditer(text):
        raw = found.group(0).rstrip(".,!?;:")
        if raw.endswith(")") and "(" not in raw:
            raw = raw[:-1]
        href = raw if raw.startswith("@") or re.match(r"https?://", raw, re.I) else "https://" + raw
        out += [escape(text[last:found.start()]), f'<a href="{escape(href)}">{escape(raw)}</a>']
        last = found.start() + len(raw)
    out.append(escape(text[last:]))
    return '<span style="white-space:pre-wrap">' + "".join(out).replace("\n", "<br>") + "</span>"


def size_text(n):
    n = n or 0
    return f"{n / 1048576:.1f} МБ" if n >= 1048576 else f"{n / 1024:.0f} КБ"


class Backend(QObject):
    changed = Signal()
    votersReady = Signal("QVariantMap")
    channelReady = Signal("QVariantMap")
    chatsChanged = Signal()
    peerChanged = Signal()
    messagesChanged = Signal()
    toast = Signal(str)
    sendFailed = Signal(str)
    notify = Signal(str, str, str)      # заголовок, текст, ключ чата
    hiddenToTray = Signal()
    prefsChanged = Signal()
    loadingChanged = Signal()
    profileReady = Signal("QVariantMap")
    profileChanged = Signal("QVariantMap")    # обновить открытый профиль
    apiDone = Signal(str, str)
    stickersChanged = Signal()
    giftsChanged = Signal()
    editDone = Signal(int)
    giftOpened = Signal("QVariantMap")
    webappLaunchReady = Signal("QVariantMap")
    pixelsChanged = Signal()
    base = Property(str, lambda s: BASE, constant=True)
    packOpened = Signal(str)            # режим студии: view или edit

    def __init__(self):
        super().__init__()
        self.net = QNetworkAccessManager(self)
        self.ws = QWebSocket()
        self.ws.textMessageReceived.connect(self._event)
        self.ws.connected.connect(self._online)
        self.ws.disconnected.connect(self._disconnected)
        self.retry = QTimer(self, singleShot=True, interval=3000)
        self.retry.timeout.connect(self._connect)
        self.refresh = QTimer(self, interval=30000)
        self.refresh.timeout.connect(self._load_lists)
        self.soon = QTimer(self, singleShot=True, interval=700)
        self.soon.timeout.connect(self._load_lists)
        self.typing_clear = QTimer(self, singleShot=True, interval=4000)
        self.typing_clear.timeout.connect(self._stop_typing_label)
        self.app, self.token, self.phone = {}, "", ""
        self._pasted = None         # временная папка для картинок из буфера
        self._prepared = None       # временная папка для подготовленных стикеров
        self.settings = QSettings()
        prepare_data(OLD_SESSION)
        self.store = FileStore(self, lambda i: f"{BASE}/api/file/{quote(i, safe='')}?t={quote(self.token)}")
        self.has_tray, self.quitting, self._active, self._pending = False, False, True, 0
        self._state = {"page": "login", "status": "", "error": "", "busy": False}
        self._reset()
        try:
            data = json.loads(SESSION.read_text(encoding="utf-8"))
            self.token, self.me = data["token"], data["user_id"]
            self.phone = data.get("phone", "")
            self._state["page"] = "main"
            QTimer.singleShot(0, self._connect)
        except (OSError, ValueError, KeyError):
            pass

    def _reset(self):
        self.me, self._me = 0, {}
        self._lists = {"u": [], "c": []}
        self._found = None          # результаты поиска на сервере
        self._folders = []
        self._cur = None            # открытый чат
        self._raw = []              # его сообщения в формате сервера
        self._reply = None
        self._binfo = {}
        self._typing_from, self._last_typing, self._query = 0, 0.0, ""
        self._last_call = -60.0
        self._files = []            # выбранные, ещё не отправленные файлы
        self._sending = False
        self._packs = []            # мои и установленные стикерпаки
        self._pack_results = []     # поиск паков
        self._pack = None           # открытый в студии пак
        self._pack_query = ""
        self._adding = False
        self._greeted = False       # /start боту @stickers уже отправлен

    # ---------- свойства для QML ----------
    def _set(self, **values):
        self._state.update(values)
        self.changed.emit()

    page = Property(str, lambda s: s._state["page"], notify=changed)
    status = Property(str, lambda s: s._state["status"], notify=changed)
    error = Property(str, lambda s: s._state["error"], notify=changed)
    busy = Property(bool, lambda s: s._state["busy"], notify=changed)
    hasKeys = Property(bool, lambda s: bool(API_ID and API_HASH), constant=True)

    def _my(self):
        return {"id": self.me, "name": uname(self._me) if self._me else "", "phone": self._me.get("phone") or self.phone,
                "avatar": media_url(self._me.get("avatar"))}

    my = Property("QVariantMap", _my, notify=chatsChanged)

    def _items(self):
        items = self._lists["u"] + self._lists["c"]
        return sorted(items, key=lambda i: i["ts"], reverse=True)

    def _chats(self):
        pin, mute, arch = (self._marks(n) for n in ("pinned", "muted", "archived"))
        items = self._found if self._found is not None else self._items()
        out = [{**i, "pinned": i["key"] in pin, "muted": i["key"] in mute, "archived": i["key"] in arch}
               for i in items]
        if self._found is None:
            out.sort(key=lambda i: not i["pinned"])  # сортировка устойчивая: по времени внутри групп
        return out

    chats = Property("QVariantList", _chats, notify=chatsChanged)
    folders = Property("QVariantList", lambda s: s._folders, notify=chatsChanged)

    def _peer(self):
        c = self._cur
        if not c:
            return {"key": "", "type": "", "name": "", "sub": "", "avatar": ""}
        o, user, group = c["o"], c["type"] == "user", c["type"] == "group"
        if user:
            sub = {"voice": "Записывает голосовое…", "video_note": "Записывает видеосообщение…"}.get(
                getattr(self, "_typing_action", ""), "Печатает…") if self._typing_from == c["id"] else self._seen(o)
        else:
            sub = f"{o.get('subs', 0)} {'участников' if group else 'подписчиков'}"
            if o.get("about"):
                sub += " · " + o["about"]
        is_bot = user and bool(o.get("is_bot"))
        binfo = self._binfo if (is_bot and self._binfo.get("id") == c["id"]) else {}
        bot_needs_start = bool(is_bot and c["id"] > 0 and binfo and not binfo.get("started"))
        bot_can_stop = bool(is_bot and c["id"] > 0 and binfo and binfo.get("started"))
        write = (not bot_needs_start) if user else (bool(o.get("joined") or o.get("linked")) if group else bool(o.get("mine")))
        loaded = user or "joined" in o or "mine" in o
        return {"key": c["key"], "type": c["type"], "name": c["name"], "sub": sub, "avatar": c["avatar"],
                "nameColor": str(o.get("name_color") or "") if user else "",
                "rarity": str(o.get("rarity") or "") if user else "",
                "canSend": write, "showJoin": loaded and not write,
                "joinText": "Вступить" if group else "Подписаться",
                "canLeave": not user and bool(o.get("joined")) and not o.get("mine"),
                "canCall": user and c["id"] > 0 and c["id"] != self.me,
                "isBot": bool(o.get("is_bot")),
                "webappUrl": str(o.get("webapp_url") or "") if user and o.get("is_bot") else "",
                "webappTitle": str(o.get("webapp_title") or "Open") if user and o.get("is_bot") and o.get("webapp_url") else "",
                "canLink": not user and bool(o.get("linked")),
                "botNeedsStart": bot_needs_start,
                "botCanStop": bot_can_stop,
                "botDesc": str(binfo.get("description") or o.get("bio") or ""),
                "reply": "" if not self._reply else f"{self._author(self._reply)}: {self._preview(self._reply)}",
                "replyId": self._reply["id"] if self._reply else 0,
                "files": [Path(p).name for p in self._files], "sending": self._sending,
                "thumbs": [QUrl.fromLocalFile(p).toString() for p in self._files
                           if (mimetypes.guess_type(p)[0] or "").startswith("image/")]}

    peer = Property("QVariantMap", _peer, notify=peerChanged)
    messages = Property("QVariantList", lambda s: s._view(), notify=messagesChanged)

    # ---------- трей, уведомления, индикатор загрузки ----------
    hasTray = Property(bool, lambda s: s.has_tray, constant=True)
    loading = Property(bool, lambda s: s._pending > 0, notify=loadingChanged)

    def _notifications(self):
        return self.settings.value("tray/notifications", True, type=bool)

    def _set_notifications(self, on):
        if on != self._notifications():
            self.settings.setValue("tray/notifications", on)
            self.prefsChanged.emit()

    notifications = Property(bool, _notifications, _set_notifications, notify=prefsChanged)

    @Slot(str, str, str)
    def call(self, method, api_path, body):
        def done(data):
            if api_path == "folders":
                self._got_folders(data)
            self.apiDone.emit(method + " " + api_path, json.dumps(data))

        self._request("/api/" + api_path, done, json.loads(body) if body else None, method)

    @Slot(str)
    def setAvatar(self, url):
        def refreshed(data):
            self._got_me(data)
            self.profileChanged.emit(self._profile(data))

        def done(_):
            self._request("/api/me", refreshed)
            self.toast.emit("Аватар обновлён")

        self._upload(QUrl(url).toLocalFile(), done, lambda: None, "/api/avatar", "avatar")

    @Slot(str, result=bool)
    def flag(self, key):
        return self.settings.value("notify/" + key, True, type=bool)

    @Slot(str, bool)
    def setFlag(self, key, on):
        self.settings.setValue("notify/" + key, on)

    @Slot(bool)
    def setActive(self, active):
        """Окно в фокусе? Пока нет, сообщения не помечаются прочитанными."""
        self._active = active
        if active and self._cur and self._cur["type"] == "user":
            self._request("/api/read", body={"peer": self._cur["id"]})
            self.soon.start()

    @Slot(result=bool)
    def quitRequested(self):
        return self.quitting

    @Slot()
    def windowHidden(self):
        self.hiddenToTray.emit()

    def _busy_count(self, delta):
        before = self._pending > 0
        self._pending = max(0, self._pending + delta)
        if before != (self._pending > 0):
            self.loadingChanged.emit()

    # ---------- формат сообщений ----------
    def _author(self, m):
        if m.get("sender") == self.me:
            return "Вы"
        return str(m.get("name") or (self._cur or {}).get("name", ""))

    def _file(self, f):
        url = f"{BASE}/api/file/{quote(str(f.get('file_id')), safe='')}?t={quote(self.token)}"
        kind = f.get("kind") or "document"
        label = {"photo": "Фото", "video": "Видео", "video_note": "Кружок", "voice": "Голосовое",
                 "audio": "Аудио", "sticker": "Стикер"}.get(kind, f.get("file_name") or "Файл")
        mime = str(f.get("mime_type") or "")
        image = kind == "photo" or (kind == "sticker" and not mime.startswith("video/"))
        return {"id": str(f.get("file_id")), "name": f.get("file_name") or label, "label": label,
                "size": size_text(f.get("file_size")), "image": url if image else "",
                "sticker": kind == "sticker", "gif": mime == "image/gif",
                "vnote": url if kind == "video_note" else "",
                "video": url if kind == "sticker" and mime.startswith("video/") else "",
                "w": int(f.get("width") or 0), "h": int(f.get("height") or 0),
                "duration": int(f.get("duration") or 0), "performer": str(f.get("performer") or ""),
                "title": str(f.get("title") or "")}

    def _preview(self, m):
        if m.get("text"):
            return str(m["text"]).replace("\n", " ")[:120]
        if m.get("poll"):
            return "Опрос: " + str(m["poll"].get("question", ""))
        return self._file(m["file"])["label"] if m.get("file") else "Сообщение"

    def _view(self):
        out, last_day = [], ""
        if not self._cur:
            return out
        kind, o = self._cur["type"], self._cur["o"]
        for m in self._raw:
            day = day_label(m.get("ts"))
            mine = kind != "channel" and m.get("sender") == self.me
            rep, poll = m.get("rep") or {}, m.get("poll")
            files = m.get("files") if len(m.get("files") or []) > 1 else ([m["file"]] if m.get("file") else [])
            if poll:
                total, chosen = poll.get("voters") or 0, poll.get("mine") or []
                poll = {"id": poll["id"], "question": poll.get("question", ""), "total": total,
                        "closed": bool(poll.get("closed")), "multiple": bool(poll.get("multiple")),
                        "own": poll.get("owner") == self.me,
                        "anonymous": bool(poll.get("anonymous", True)),
                        "canSeeVoters": (not bool(poll.get("anonymous", True))) and (bool(poll.get("closed")) or poll.get("owner") == self.me or len(chosen) > 0),
                        "options": [{"idx": p["idx"], "text": p["text"], "on": p["idx"] in chosen,
                                     "pct": round(p.get("votes", 0) / total * 100) if total else 0}
                                    for p in poll.get("options", [])]}
            link = URL_RE.search(m.get("text") or "")
            out.append({
                "id": m["id"], "mine": mine, "day": day if day != last_day else "",
                "senderId": int(m.get("sender") or 0),
                "senderAvatar": media_url(m.get("avatar")),
                "nameColor": str(m.get("name_color") or ""),
                "author": self._cur["name"] if kind == "channel" else
                          (str(m.get("name") or "") if kind == "group" and not mine else ""),
                "text": "" if poll else str(m.get("text") or ""),
                "html": message_html(str(m["text"])) if m.get("text") and not poll else "",
                "time": ("изм. " if m.get("edit_date") else "") + tm(m.get("ts")) + ((" ✓✓" if m.get("is_read") else " ✓") if mine else ""),
                "quote": f"{rep.get('name', '')}: {rep.get('text', '')}" if rep else "",
                "fwd": str(m.get("fwd_name") or ""),
                "files": [self.store.wrap(self._file(f), f, self._cur["name"]) for f in files], "poll": poll or {},
                "rx": [{"e": e, "n": n, "me": m.get("mine") == e} for e, n in (m.get("rx") or {}).items()],
                "link": link.group(0).rstrip(".,!?;:") if link else "",
                "markup": m.get("reply_markup") or {},
                "canDelete": kind == "user" or bool(o.get("mine")) or (kind == "group" and mine),
                "canEdit": not m.get("poll") and ((mine if kind == "user" else bool(o.get("mine")) or (kind == "group" and mine)))
                           and (m.get("file") or {}).get("kind") not in ("sticker", "video_note"),
            })
            last_day = day
        return out

    def _seen(self, u):
        if u.get("id") == self.me:
            return "В сети"
        mode, seen = u.get("seen_mode"), u.get("seen")
        if mode == "recent":
            return "Был(а) недавно"
        if mode == "long_ago":
            return "Был(а) очень давно"
        if u.get("online") or mode == "online" or (seen and time.time() - seen < 90):
            return "В сети"
        if not seen:
            return "личный чат"
        if date.fromtimestamp(seen) == date.today():
            return "Был(а) в " + tm(seen)
        return f"Был(а) {day_label(seen)} в {tm(seen)}"

    # ---------- HTTP ----------
    def _request(self, path, done=None, body=None, method=None, fail=None):
        """path начинается с /api/. body отправляется как JSON."""
        method = method or ("POST" if body is not None else "GET")
        request = QNetworkRequest(QUrl(BASE + path))
        request.setHeader(QNetworkRequest.ContentTypeHeader, "application/json")
        request.setTransferTimeout(15000)
        if self.token:
            request.setRawHeader(b"Authorization", self.token.encode())
        data = QByteArray(json.dumps(body).encode()) if body is not None else QByteArray()
        reply = self.net.sendCustomRequest(request, method.encode(), data)
        self._watch(reply, done, fail)

    def _watch(self, reply, done, fail=None):
        token = self.token
        self._busy_count(1)

        def finished():
            self._busy_count(-1)
            raw = bytes(reply.readAll())
            code = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
            reply.deleteLater()
            if token != self.token:  # ответ пришёл после выхода
                return
            try:
                data, valid = json.loads(raw or b"{}"), True
            except ValueError:
                data, valid = {}, False  # например, страница проверки Cloudflare
            if code == 401 and token:
                self.logout()
                self._set(error="Сессия недействительна, войдите снова")
            elif reply.error() == QNetworkReply.NoError and valid:
                if done:
                    done(data)
            else:
                detail = data.get("detail") if isinstance(data, dict) else None
                text = detail if isinstance(detail, str) else (f"Ошибка {code}" if code else "Нет связи с сервером")
                if fail:
                    fail()
                if self._state["page"] == "main":
                    self.toast.emit(text)
                else:
                    self._set(error=text, busy=False)

        reply.finished.connect(finished)

    # ---------- вход ----------
    @Slot(str, str, str)
    def sendCode(self, api_id, api_hash, phone):
        if API_ID and API_HASH:
            api_id, api_hash = str(API_ID), API_HASH
        if not api_id.strip().isdigit() or not api_hash.strip() or not phone.strip():
            self._set(error="Заполните api_id (число), api_hash и номер телефона")
            return
        self.app = {"api_id": int(api_id), "api_hash": api_hash.strip(), "phone": phone.strip()}
        self._set(busy=True, error="")
        self._request("/api/client/sendCode", lambda _: self._set(page="code", busy=False), self.app)

    @Slot(str)
    def signIn(self, code):
        def done(data):
            self._set(busy=False)
            if "token" not in data:
                self._set(error="Сервер не вернул токен")
                return
            self.token, self.me = data["token"], data["user_id"]
            self.phone = self.app.get("phone", "")
            SESSION.parent.mkdir(parents=True, exist_ok=True)
            # токен даёт полный доступ: файл читает только владелец
            payload = json.dumps({"token": self.token, "user_id": self.me, "phone": self.phone}, ensure_ascii=False)
            if os.name == "nt":
                SESSION.write_text(payload, encoding="utf-8")
            else:
                fd = os.open(SESSION, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(payload)
            self.app = {}
            self._set(page="main")
            self._connect()

        self._set(busy=True, error="")
        self._request("/api/client/signIn", done, {**self.app, "code": code.strip()})

    @Slot()
    def back(self):
        self._set(page="login", error="", busy=False)

    @Slot()
    def logout(self):
        """Удаляет токен на этом компьютере."""
        self.token = ""
        for timer in (self.refresh, self.soon, self.retry):
            timer.stop()
        SESSION.unlink(missing_ok=True)
        self.ws.abort()
        self._reset()
        self.chatsChanged.emit()
        self.peerChanged.emit()
        self.messagesChanged.emit()
        self.stickersChanged.emit()
        self._set(page="login", status="", error="", busy=False)

    # ---------- WebSocket ----------
    def _connect(self):
        if not self.token:
            return
        self._set(status="Подключение…")
        url = QUrl(BASE.replace("http", "ws", 1) + "/ws")
        url.setQuery("token=" + self.token)
        self.ws.open(url)

    def _disconnected(self):
        if not self.token:
            return
        try:
            code = int(getattr(self.ws.closeCode(), "value", self.ws.closeCode()))
        except (ValueError, TypeError):
            code = 0
        if code == 4401:
            self.logout()
            self._set(error="Сессия недействительна, войдите снова")
        else:
            self._set(status="Нет связи, переподключение…")
            self.retry.start()

    def _online(self):
        self._set(status="В сети", error="")
        self._request("/api/me", self._got_me)
        self._request("/api/folders", self._got_folders)
        self._load_lists()
        self.loadStickers()
        self.refresh.start()
        if self._cur:
            self._load_history()

    def _got_me(self, data):
        self._me, self.me = data, data.get("id", self.me)
        self.chatsChanged.emit()
        self._load_lists()

    def _got_folders(self, data):
        self._folders = data.get("folders") or []
        self.chatsChanged.emit()

    def _event(self, raw):
        try:
            e = json.loads(raw)
            self._handle(e)
        except (ValueError, TypeError, KeyError, AttributeError):
            pass

    def _handle(self, e):
        c = self._cur
        if e.get("gifts_changed"):
            self.giftsChanged.emit()
        elif e.get("pixels_changed"):
            self.pixelsChanged.emit()
        elif e.get("stickers_changed"):
            self.loadStickers()
        elif e.get("call"):
            if time.monotonic() - self._last_call < 30:
                return
            self._last_call = time.monotonic()
            self.toast.emit("Входящий звонок. Ответить можно в веб-версии")
            if not self._active:
                self.notify.emit("MatSenger", "Входящий звонок. Ответить можно в веб-версии", "")
        elif e.get("typing"):
            if c and c["type"] == "user" and c["id"] == e.get("from"):
                self._typing_action = e.get("action")
                self._typing_from = 0 if self._typing_action == "stop" else c["id"]
                self.typing_clear.start()
                self.peerChanged.emit()
        elif e.get("chat_deleted"):
            if c and c["key"] == f"u:{e.get('peer')}":
                self.closeChat()
            self.soon.start()
        elif e.get("deleted"):
            if c and (e.get("kind") == "m") == (c["type"] == "user"):
                ids = set(e.get("ids") or [])
                self._raw = [m for m in self._raw if m["id"] not in ids]
                self.messagesChanged.emit()
            self.soon.start()
        elif e.get("poll_update") and e.get("poll"):
            self._apply_poll(e["poll"])
        elif e.get("react") or e.get("edited"):
            if not c or (e.get("kind") == "m") != (c["type"] == "user"):
                return
            for m in self._raw:
                if m["id"] == e.get("id"):
                    if e.get("react"):
                        m["rx"] = e.get("rx")
                        if e.get("by") == self.me:
                            m["mine"] = e.get("mine")
                    else:
                        m["text"] = e.get("text")
                        m["edit_date"] = e.get("edit_date")
                    self.messagesChanged.emit()
        elif e.get("read"):
            if c and c["type"] == "user":
                for m in self._raw:
                    if m["id"] in (e.get("ids") or []):
                        m["is_read"] = 1
                self.messagesChanged.emit()
        elif "id" in e and "ts" in e:
            self._incoming(e)
        else:
            self.soon.start()

    def _incoming(self, e):
        c, channel = self._cur, e.get("channel_id")
        if channel is not None:
            here = bool(c) and c["type"] != "user" and c["id"] == channel
        else:
            peer = e["receiver"] if e["sender"] == self.me else e["sender"]
            here = bool(c) and c["type"] == "user" and c["id"] == peer
            if here and e["sender"] != self.me:
                self._typing_from = 0
                if self._active:
                    self._request("/api/read", body={"peer": peer})
        if here:
            if all(m["id"] != e["id"] for m in self._raw):
                self._raw.append(e)
                self.messagesChanged.emit()
        if e.get("sender") != self.me:
            key = f"c:{channel}" if channel is not None else f"u:{e.get('sender')}"
            if key in self._marks("archived") and key not in self._marks("muted"):
                self._set_mark("archived", key, False)
        if e.get("sender") != self.me and not (here and self._active):
            self._announce(e, here)
        self.soon.start()

    def _announce(self, e, here):
        channel = e.get("channel_id")
        key = f"c:{channel}" if channel is not None else f"u:{e.get('sender')}"
        chat = next((i for i in self._items() if i["key"] == key), None)
        if key in self._marks("muted"):
            return
        if channel is not None and chat and chat["type"] == "channel" and chat["o"].get("mine"):
            return  # свой пост в своём канале
        author = str(e.get("name") or "")
        title = chat["name"] if chat else author or "Новое сообщение"
        body = self._preview(e)
        if channel is not None and author and author != title:
            body = f"{author}: {body}"
        if not self._active:
            if self.flag(chat["type"] if chat else ("channel" if channel is not None else "user")):
                self.notify.emit(title if self.flag("name") else "MatSenger",
                                 body if self.flag("text") else "Новое сообщение", key)

    # ---------- меню чата и сообщения ----------
    def _marks(self, name):
        try:
            return set(json.loads(self.settings.value(f"chats/{self.me}/{name}", "[]")))
        except (ValueError, TypeError):
            return set()

    def _set_mark(self, name, key, on):
        marks = self._marks(name)
        (marks.add if on else marks.discard)(key)
        self.settings.setValue(f"chats/{self.me}/{name}", json.dumps(sorted(marks)))
        self.chatsChanged.emit()

    @Slot(str, str)
    def toggleChat(self, name, key):
        on = key not in self._marks(name)
        self._set_mark(name, key, on)
        texts = {"pinned": ("Чат откреплён", "Чат закреплён"),
                 "muted": ("Уведомления включены", "Уведомления отключены"),
                 "archived": ("Чат возвращён из архива", "Чат в архиве")}
        self.toast.emit(texts[name][on])

    def _chat_item(self, key):
        return next((i for i in (self._found or []) + self._items() if i["key"] == key), None)

    @Slot(str)
    def markRead(self, key):
        item = self._chat_item(key)
        if not item:
            return
        item["unread"] = 0
        self.chatsChanged.emit()
        done = lambda _: self.soon.start()
        if item["type"] == "user":
            self._request("/api/read", done, {"peer": item["id"]})
        else:
            self._request(f"/api/channels/{item['id']}/posts", done)
        self.toast.emit("Отмечено прочитанным")

    @Slot(str)
    def removeChat(self, key):
        """Личный чат удаляется, из группы и канала выходим."""
        item = self._chat_item(key)
        if not item:
            return
        user = item["type"] == "user"

        def done(_):
            if self._cur and self._cur["key"] == key:
                self.closeChat()
            self._load_lists()
            self.toast.emit("Чат удалён" if user else "Вы вышли")

        path = f"/api/chats/{item['id']}" if user else f"/api/channels/{item['id']}/join"
        self._request(path, done, method="DELETE")

    @Slot(int)
    def copyLink(self, ident):
        c = self._cur
        if not c:
            return
        username = c["o"].get("username") if c["type"] == "channel" else None
        link = f"{BASE}/{username}/{ident}" if username else f"{BASE}/web_a.html#c{c['id']}.{ident}"
        QGuiApplication.clipboard().setText(link, QClipboard.Clipboard)
        self.toast.emit("Ссылка скопирована")

    @Slot(int)
    def readMessage(self, ident):
        self._request("/api/read", lambda _: self.soon.start(), {"id": ident})

    # ---------- списки и поиск ----------
    def _item(self, kind, o, sub=None):
        user = kind == "u"
        ctype = "user" if user else ("group" if o.get("kind") == "group" else "channel")
        name = "Избранное" if user and o["id"] == self.me else (uname(o) if user else str(o.get("title") or o["id"]))
        if sub is None:
            sub = o.get("text") if user else (o.get("last") or o.get("about"))
        key = f"{kind}:{o['id']}"
        wa_url = str(o.get("webapp_url") or "") if user and o.get("is_bot") else ""
        return {"key": key, "id": o["id"], "type": ctype, "name": name, "o": o,
                "isBot": bool(o.get("is_bot")), "webappUrl": wa_url,
                "webappTitle": str(o.get("webapp_title") or "Open") if wa_url else "",
                "last": str(sub or "").replace("\n", " "), "ts": o.get("ts") or 0,
                "unread": 0 if self._cur and self._cur["key"] == key else int(o.get("unread") or 0),
                "avatar": media_url(o.get("avatar"))}

    def _load_lists(self):
        def merge(kind):
            def done(data):
                if isinstance(data, list):
                    self._lists[kind] = [self._item(kind, o) for o in data]
                    self.chatsChanged.emit()
            return done

        self._request("/api/chats", merge("u"))
        self._request("/api/channels", merge("c"))

    @Slot(str)
    def search(self, text):
        query = text.strip()
        self._query = query
        if not query:
            self._found = None
            self.chatsChanged.emit()
            return
        found = {}

        def got(kind):
            def done(data):
                if query != self._query or not isinstance(data, list):
                    return
                found[kind] = [self._item(kind, o, "@" + o["username"] if o.get("username") else "")
                               for o in data]
                self._found = found.get("u", []) + found.get("c", [])
                self.chatsChanged.emit()
            return done

        self._request("/api/search?q_=" + quote(query), got("u"))
        self._request("/api/channels/search?q_=" + quote(query), got("c"))

    # ---------- открытый чат ----------
    def _open(self, item):
        self._cur = {**item, "o": dict(item["o"])}
        self._raw, self._reply, self._files, self._typing_from = [], None, [], 0
        self._binfo = {}
        for i in self._lists["u"] + self._lists["c"]:
            if i["key"] == item["key"]:
                i["unread"] = 0
        self.chatsChanged.emit()
        self.peerChanged.emit()
        self.messagesChanged.emit()
        self._load_info()
        self._load_history()

    @Slot(str)
    def openChat(self, key):
        for item in (self._found or []) + self._items():
            if item["key"] == key:
                self._open(item)
                return

    @Slot()
    def openSaved(self):
        self._open(self._item("u", {**self._me, "id": self.me, "unread": 0}, ""))

    @Slot()
    def closeChat(self):
        self._cur, self._raw, self._reply, self._files = None, [], None, []
        self.chatsChanged.emit()
        self.peerChanged.emit()
        self.messagesChanged.emit()

    def _load_info(self):
        c = self._cur
        key, user = c["key"], c["type"] == "user"

        def done(data):
            if self._cur and self._cur["key"] == key:
                self._cur["o"] = data
                self.peerChanged.emit()
                self.messagesChanged.emit()
                if user and c["id"] > 0 and data.get("is_bot"):
                    def got_binfo(bi):
                        if self._cur and self._cur["key"] == key:
                            self._binfo = bi
                            self.peerChanged.emit()
                    self._request(f"/api/binfo/{c['id']}", got_binfo)

        self._request(f"/api/{'user' if user else 'channels'}/{c['id']}", done)

    def _load_history(self):
        c = self._cur
        key, user = c["key"], c["type"] == "user"
        path = f"/api/messages/{c['id']}" if user else f"/api/channels/{c['id']}/posts"

        def done(data):
            if not self._cur or self._cur["key"] != key or not isinstance(data, list):
                return
            merged = {m["id"]: m for m in self._raw}  # не теряем пришедшее по WebSocket
            merged.update({m["id"]: m for m in data})
            self._raw = [merged[i] for i in sorted(merged)]
            self.messagesChanged.emit()
            if user and self._active:
                self._request("/api/read", body={"peer": c["id"]})
            if user and c["id"] == STICKER_BOT and not self._raw and not self._greeted:
                self._greeted = True
                self._request("/api/messages", lambda _: self._load_history(), {"to": STICKER_BOT, "text": "/start"})

        self._request(path, done)

    def _stop_typing_label(self):
        self._typing_from = 0
        self.peerChanged.emit()

    @Slot()
    def userTyped(self):
        c = self._cur
        if c and c["type"] == "user" and c["id"] != self.me and self.ws.isValid() \
                and time.monotonic() - self._last_typing > 2.5:
            self._last_typing = time.monotonic()
            self.ws.sendTextMessage(json.dumps({"typing": c["id"], "action": "typing"}))

    # ---------- отправка ----------
    def _target(self, chat):
        if chat["type"] == "user":
            return "/api/messages", {"to": chat["id"]}
        return f"/api/channels/{chat['id']}/posts", {}

    def _raw_by_id(self, ident):
        return next((m for m in self._raw if m["id"] == ident), None)

    @Slot(int)
    def reply(self, ident):
        self._reply = self._raw_by_id(ident)
        self.peerChanged.emit()

    @Slot(str, result=bool)
    def send(self, text):
        """True: поле ввода можно очистить."""
        c, text = self._cur, text.strip()[:4000]
        if not c or self._sending or not (text or self._files):
            return False
        path, extra = self._target(c)
        reply_to = self._reply["id"] if self._reply else None
        files, ids = list(self._files), []
        self._sending = True
        self.peerChanged.emit()

        def finish(ok):
            self._sending = False
            if ok and self._cur and self._cur["key"] == c["key"]:
                self._reply, self._files = None, []
                self._load_history()
            if not ok:
                self.sendFailed.emit(text)
            self.peerChanged.emit()
            self.soon.start()

        def post(batches, first):
            if not batches:
                return finish(True)
            body = {**extra, "text": text if first else "", "reply_to": reply_to if first else None}
            batch = batches[0]
            if batch:
                body["file_id"] = batch[0]
                if len(batch) > 1:
                    body["file_ids"] = batch
            self._request(path, lambda _: post(batches[1:], False), body, fail=lambda: finish(False))

        def upload():
            if len(ids) < len(files):
                self._upload(files[len(ids)], lambda meta: (self.store.put(meta, files[len(ids)], c["name"]), ids.append(meta), upload()), lambda: finish(False))
                return
            groups = {}  # как в веб-версии: фото и видео, аудио, документы; до 10 в сообщении
            for meta in ids:
                k = meta.get("kind")
                group = "media" if k in ("photo", "video") else "audio" if k == "audio" else "doc"
                groups.setdefault(group, []).append(meta["file_id"])
            batches = [g[i:i + 10] for g in groups.values() for i in range(0, len(g), 10)]
            post(batches or [[]], True)

        upload()
        return True

    def _upload(self, path, done, fail, endpoint="/api/upload", key="file_id", fields=None):
        source = QFile(path)
        if not source.open(QIODevice.ReadOnly):
            self.toast.emit("Не удалось открыть файл " + Path(path).name)
            return fail()
        multi = QHttpMultiPart(QHttpMultiPart.FormDataType)
        part = QHttpPart()
        name = re.sub(r'["\r\n]', "_", Path(path).name)
        part.setHeader(QNetworkRequest.ContentDispositionHeader,
                       QByteArray(f'form-data; name="file"; filename="{name}"'.encode()))
        part.setHeader(QNetworkRequest.ContentTypeHeader,
                       mimetypes.guess_type(path)[0] or "application/octet-stream")
        part.setBodyDevice(source)
        source.setParent(multi)
        multi.append(part)
        for field, value in (fields or {}).items():
            extra = QHttpPart()
            extra.setHeader(QNetworkRequest.ContentDispositionHeader, f'form-data; name="{field}"')
            extra.setBody(QByteArray(str(value).encode()))
            multi.append(extra)
        request = QNetworkRequest(QUrl(BASE + endpoint))
        request.setRawHeader(b"Authorization", self.token.encode())
        reply = self.net.post(request, multi)
        multi.setParent(reply)
        self._watch(reply, lambda data: done(data) if key in data else fail(), fail)

    @Slot("QVariantList")
    def attach(self, urls):
        if self._cur:
            self._files += [QUrl(u).toLocalFile() for u in urls]
            self.peerChanged.emit()

    @Slot(result=bool)
    def pasteFiles(self):
        """Ctrl+V: файлы или картинка из буфера. False: вставлять как обычный текст."""
        data = QGuiApplication.clipboard().mimeData()
        if not self._cur or not self._peer()["canSend"] or data is None:
            return False
        paths = [u.toLocalFile() for u in data.urls() if u.isLocalFile() and Path(u.toLocalFile()).is_file()]
        if not paths and data.hasImage():
            image = QGuiApplication.clipboard().image()
            if not image.isNull():
                self._pasted = self._pasted or tempfile.TemporaryDirectory(prefix="matsenger-", ignore_cleanup_errors=True)
                path = os.path.join(self._pasted.name, f"image_{time.time_ns()}.png")
                if image.save(path, "PNG"):
                    paths = [path]
        if not paths:
            return False
        self._files += paths
        self.peerChanged.emit()
        return True

    @Slot()
    def clearFiles(self):
        self._files = []
        self.peerChanged.emit()

    @Slot(str, str)
    def download(self, ident, name):
        self.store.save(ident, name, self._cur["name"] if self._cur else "")

    # ---------- стикеры ----------
    def _sticker(self, s):
        f = s.get("file") or {}
        ident = str(s.get("file_id") or f.get("file_id"))
        mime = str(f.get("mime_type") or "")
        local = self.store.path(ident)
        url = (QUrl.fromLocalFile(str(local)).toString() if local
               else f"{BASE}/api/file/{quote(ident, safe='')}?t={quote(self.token)}")
        return {"id": s.get("id"), "file_id": ident, "emoji": str(s.get("emoji") or ""), "url": url,
                "video": mime.startswith("video/"), "gif": mime == "image/gif"}

    def _pack_view(self, p):
        stickers = [self._sticker(s) for s in p.get("stickers") or []]
        return {"id": p.get("id"), "title": str(p.get("title") or ""), "short_name": str(p.get("short_name") or ""),
                "mine": bool(p.get("mine")), "installed": bool(p.get("installed")),
                "count": len(stickers), "stickers": stickers}

    stickerPacks = Property("QVariantList", lambda s: [s._pack_view(p) for p in s._packs], notify=stickersChanged)
    stickerResults = Property("QVariantList", lambda s: [s._pack_view(p) for p in s._pack_results],
                              notify=stickersChanged)
    stickerPack = Property("QVariantMap", lambda s: s._pack_view(s._pack) if s._pack else {},
                           notify=stickersChanged)
    stickerAdding = Property(bool, lambda s: s._adding, notify=stickersChanged)

    @Slot()
    def loadStickers(self):
        if not self.token:
            return

        def done(data):
            if not isinstance(data, list):
                return
            self._packs = data
            if self._pack:
                self._pack = next((p for p in data if p.get("id") == self._pack.get("id")), self._pack)
            self.stickersChanged.emit()

        self._request("/api/stickers/packs", done)

    @Slot(str)
    def sendSticker(self, file_id):
        c = self._cur
        if not c or not self._peer()["canSend"]:
            self.toast.emit("Сюда нельзя отправлять стикеры")
            return
        path, extra = self._target(c)
        reply_to = self._reply["id"] if self._reply else None
        self._reply = None
        self.peerChanged.emit()

        def done(_):
            if self._cur and self._cur["key"] == c["key"]:
                self._load_history()
            self.soon.start()

        self._request(path, done, {**extra, "text": "", "reply_to": reply_to, "file_id": file_id})

    @Slot()
    def openStickerBot(self):
        self._request(f"/api/user/{STICKER_BOT}", lambda u: self._open(self._item("u", u)))

    @Slot(int)
    def selectPack(self, pack_id):
        pack = next((p for p in self._packs + self._pack_results if p.get("id") == pack_id), None)
        if pack:
            self._pack = pack
            self.stickersChanged.emit()

    def _show_pack(self, pack, mode):
        self._pack = pack
        self.stickersChanged.emit()
        self.packOpened.emit(mode)

    @Slot(str)
    def openPackByFile(self, file_id):
        self._request("/api/stickers/by_file/" + quote(file_id, safe=""), lambda p: self._show_pack(p, "view"),
                      fail=lambda: self.toast.emit("Стикер не принадлежит ни одному паку"))

    @Slot(str)
    def searchPacks(self, text):
        query = text.strip()
        self._pack_query = query

        def done(data):
            if query == self._pack_query and isinstance(data, list):
                self._pack_results = data
                self.stickersChanged.emit()

        self._request("/api/stickers/search?q_=" + quote(query), done)

    @Slot(str, str)
    def createPack(self, title, short_name):
        def done(data):
            self._show_pack(data, "edit")
            self.loadStickers()

        self._request("/api/stickers/packs", done, {"title": title, "short_name": short_name})

    @Slot(int, bool)
    def installPack(self, pack_id, install):
        def done(data):
            for p in self._pack_results + [self._pack or {}]:
                if p.get("id") == pack_id:
                    p["installed"] = install
            if install and data.get("id") == pack_id and self._pack and self._pack.get("id") == pack_id:
                self._pack = {**data, "installed": True}
            self.toast.emit("Пак добавлен" if install else "Пак убран")
            self.stickersChanged.emit()
            self.loadStickers()

        self._request(f"/api/stickers/packs/{pack_id}/install", done, method="POST" if install else "DELETE")

    @Slot(int)
    def deletePack(self, pack_id):
        def done(_):
            self._pack = None
            self._packs = [p for p in self._packs if p.get("id") != pack_id]
            self.toast.emit("Стикерпак удалён")
            self.stickersChanged.emit()
            self.loadStickers()

        self._request(f"/api/stickers/packs/{pack_id}", done, method="DELETE")

    @Slot(int, int)
    def deleteSticker(self, pack_id, sticker_id):
        def done(_):
            if self._pack and self._pack.get("id") == pack_id:
                self._pack["stickers"] = [s for s in self._pack.get("stickers") or [] if s.get("id") != sticker_id]
                self.stickersChanged.emit()
            self.loadStickers()

        self._request(f"/api/stickers/packs/{pack_id}/stickers/{sticker_id}", done, method="DELETE")

    def _prepare_sticker(self, path):
        """Картинка в WebP с прозрачностью. Поля обрезает и размер до 512 px доводит сервер. GIF и WebM как есть."""
        mime = mimetypes.guess_type(path)[0] or ""
        if mime in ("image/gif", "video/webm"):
            return path, 512, 512
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        image = reader.read()
        if image.isNull():
            return path, 0, 0
        if max(image.width(), image.height()) > 2048:
            image = image.scaled(2048, 2048, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self._prepared = self._prepared or tempfile.TemporaryDirectory(prefix="matsenger-stk-", ignore_cleanup_errors=True)
        base = os.path.join(self._prepared.name, f"{Path(path).stem}_{time.time_ns()}")
        for ext, fmt in ((".webp", "WEBP"), (".png", "PNG")):
            if image.save(base + ext, fmt, 92):
                return base + ext, image.width(), image.height()
        return path, image.width(), image.height()

    @Slot(int, "QVariantList", str)
    def addStickers(self, pack_id, urls, emoji):
        files = [QUrl(u).toLocalFile() for u in urls]
        if not files or self._adding:
            return
        self._adding = True
        self.stickersChanged.emit()
        token = self.token

        def finish(ok):
            if token != self.token:
                return
            self._adding = False
            if ok:
                self.toast.emit("Стикеры добавлены")
            self.stickersChanged.emit()
            self.loadStickers()

        def added(data, rest):
            pack = data.get("pack")
            if pack and self._pack and self._pack.get("id") == pack_id:
                self._pack = pack
                self.stickersChanged.emit()
            step(rest)

        def step(rest):
            if not rest:
                return finish(True)
            path, width, height = self._prepare_sticker(rest[0])

            def uploaded(meta):
                self._request(f"/api/stickers/packs/{pack_id}/add", lambda d: added(d, rest[1:]),
                              {"file_id": meta["file_id"], "emoji": emoji.strip() or "😀"},
                              fail=lambda: finish(False))

            self._upload(path, uploaded, lambda: finish(False),
                         fields={"kind": "sticker", "width": width, "height": height})

        step(files)

    # ---------- действия с сообщениями ----------
    @Slot(int, str)
    def react(self, ident, emoji):
        kind = "m" if self._cur["type"] == "user" else "p"
        self._request("/api/react", body={"kind": kind, "id": ident, "emoji": emoji})

    @Slot(int, str)
    def editMessage(self, ident, text):
        c, text = self._cur, text.strip()[:4000]
        if not c:
            return
        path = f"/api/messages/{ident}" if c["type"] == "user" else f"/api/channels/{c['id']}/posts/{ident}"

        def done(data):
            if self._cur and self._cur["key"] == c["key"]:
                m = self._raw_by_id(ident)
                if m:
                    m["text"], m["edit_date"] = data.get("text"), data.get("edit_date")
                    self.messagesChanged.emit()
                self.editDone.emit(ident)
            self.soon.start()

        self._request(path, done, {"text": text}, "PUT")

    @Slot(int)
    def deleteMessage(self, ident):
        c = self._cur
        path = f"/api/messages/{ident}" if c["type"] == "user" else f"/api/channels/{c['id']}/posts/{ident}"

        def done(_):
            if self._cur and self._cur["key"] == c["key"]:
                self._raw = [m for m in self._raw if m["id"] != ident]
                self.messagesChanged.emit()
            self.soon.start()

        self._request(path, done, method="DELETE")

    @Slot(int, str)
    def report(self, ident, reason):
        kind = "m" if self._cur["type"] == "user" else "p"
        if reason.strip():
            self._request("/api/report", lambda _: self.toast.emit("Жалоба отправлена"),
                          {"kind": kind, "id": ident, "reason": reason.strip()})

    @Slot(str, result=bool)
    def openLink(self, href):
        """True: ссылка открывается внутри приложения."""
        name, gift = "", ""
        if href.startswith("@"):
            name = href[1:]
        else:
            url = QUrl(href)
            if url.host().lower() != QUrl(BASE).host().lower():
                return False
            path = url.path().strip("/")
            found = re.fullmatch(r"(?:nft|gift)/([\w-]+)", path)
            if found:
                gift = found.group(1)
            else:
                found = re.fullmatch(r"([A-Za-z0-9_]{3,32})(?:/\d+)?", path)
                if not found:
                    return False
                name = found.group(1)
        if gift:
            ref = quote(gift, safe="")
            self._request("/api/gifts/owned/" + ref, self.giftOpened.emit,
                          fail=lambda: self._request("/api/public/nft/" + ref, self.giftOpened.emit))
        else:
            def done(data):
                kind = "u" if data.get("type") == "user" else "c"
                self._open(self._item(kind, data["item"], ""))

            self._request("/api/resolve/" + quote(name.lower(), safe=""), done)
        return True

    @Slot(str)
    def copy(self, text):
        QGuiApplication.clipboard().setText(text, QClipboard.Clipboard)
        self.toast.emit("Скопировано")

    @Slot(int, str)
    def forward(self, ident, key):
        m = self._raw_by_id(ident)
        if m:
            self._forward(m, self._cur, key, lambda: self.toast.emit("Переслано"))

    @Slot("QVariantList", str)
    def forwardMany(self, ids, key):
        c = self._cur
        wanted = {int(i) for i in ids}
        rest = [m for m in self._raw if m["id"] in wanted]

        def step():
            if rest:
                self._forward(rest.pop(0), c, key, step)
            else:
                self.toast.emit("Переслано")

        step()

    def _forward(self, m, c, key, done):
        target = next((i for i in self._items() if i["key"] == key), None)
        if not target:
            return
        path, body = self._target(target)
        body["text"] = m.get("text") or ""
        if m.get("poll") and m["poll"].get("id"):
            body["poll_id"] = m["poll"]["id"]
            if not body["text"]:
                body["text"] = "📊 " + str(m["poll"].get("question") or "")
        files = m.get("files") or ([m["file"]] if m.get("file") else [])
        if files:
            body["file_id"] = files[0]["file_id"]
            if len(files) > 1:
                body["file_ids"] = [f["file_id"] for f in files]
        sender = m.get("sender")
        if m.get("fwd_kind") and m.get("fwd_id") is not None:
            body.update(fwd_kind=m["fwd_kind"], fwd_id=m["fwd_id"])
        elif c["type"] == "channel":
            body.update(fwd_kind="c", fwd_id=c["id"])
        elif isinstance(sender, int):
            body.update(fwd_kind="u", fwd_id=sender)
        self._request(path, lambda _: (done(), self.soon.start()), body)

    # ---------- опросы ----------
    def _apply_poll(self, poll):
        for m in self._raw:
            if m.get("poll") and m["poll"]["id"] == poll["id"]:
                mine = poll["mine"] if isinstance(poll.get("mine"), list) else m["poll"].get("mine", [])
                m["poll"] = {**poll, "mine": mine}
                self.messagesChanged.emit()

    @Slot(int, int)
    def vote(self, poll_id, idx):
        poll = next((m["poll"] for m in self._raw if m.get("poll") and m["poll"]["id"] == poll_id), None)
        if not poll or poll.get("closed"):
            return
        chosen = set(poll.get("mine") or [])
        if idx in chosen:
            chosen.remove(idx)
        elif poll.get("multiple"):
            chosen.add(idx)
        else:
            chosen = {idx}
        self._request(f"/api/polls/{poll_id}/vote", self._apply_poll, {"options": sorted(chosen)})

    @Slot(int)
    def closePoll(self, poll_id):
        self._request(f"/api/polls/{poll_id}/close", self._apply_poll, method="POST")

    @Slot(str, str, bool, bool, result=str)
    def createPoll(self, question, text, anonymous, multiple):
        options = [o.strip() for o in text.split("\n") if o.strip()]
        if not question.strip() or not 2 <= len(options) <= 10:
            return "Нужен вопрос и от 2 до 10 вариантов"
        if len({o.lower() for o in options}) != len(options):
            return "Варианты не должны повторяться"
        c = self._cur
        body = {"question": question.strip(), "options": options, "anonymous": anonymous,
                "multiple": multiple, "reply_to": self._reply["id"] if self._reply else None}
        body["to" if c["type"] == "user" else "channel_id"] = c["id"]
        self._request("/api/polls", lambda _: self._cur and self._load_history(), body)
        return ""

    # ---------- чаты, группы, профиль ----------
    @Slot(str, str, str, str)
    def createChannel(self, kind, title, username, about):
        def done(data):
            self._load_lists()
            self._open(self._item("c", data))

        self._request("/api/channels", done,
                      {"title": title, "username": username, "about": about, "kind": kind})

    @Slot()
    def join(self):
        self._membership("POST")

    @Slot()
    def leave(self):
        self._membership("DELETE")

    def _membership(self, method):
        c = self._cur

        def done(data):
            if self._cur and self._cur["key"] == c["key"]:
                self._cur["o"] = data
                self.peerChanged.emit()
            self._load_lists()

        self._request(f"/api/channels/{c['id']}/join", done, method=method)

    @Slot()
    def deleteChat(self):
        c = self._cur

        def done(_):
            if self._cur and self._cur["key"] == c["key"]:
                self.closeChat()
            self._load_lists()

        self._request(f"/api/chats/{c['id']}", done, method="DELETE")

    @Slot()
    def openLinked(self):
        self._request(f"/api/channels/{self._cur['o']['linked']}",
                      lambda data: self._open(self._item("c", data)))

    @Slot()
    def readAll(self):
        for i in self._items():
            if not i["unread"]:
                continue
            if i["type"] == "user":
                self._request("/api/read", body={"peer": i["id"]})
            else:
                self._request(f"/api/channels/{i['id']}/posts")
        self.soon.start()
        self.toast.emit("Отмечаю всё прочитанным")

    def _profile(self, u):
        own = u.get("id") == self.me
        phone = own or u.get("id") == 0 or u.get("rarity") not in (None, "", "common")
        birthday = str(u.get("birthday") or "")
        rows = [("Номер телефона", u.get("phone") if phone else "", "text"), ("О себе", u.get("bio"), "bio"),
                ("Username", "@" + u["username"] if u.get("username") else "", "accent"),
                ("День рождения", birthday_text(birthday), "text"), ("ID", str(u.get("id")), "id")]
        official = next((b for b in u.get("badges") or [] if isinstance(b, dict) and b.get("official")), None)
        if official:
            rows.append(("Официальный аккаунт", official.get("description") or official.get("title"), "text"))
        badges = [{"title": str(b.get("title") or ""), "about": str(b.get("description") or "Без описания"),
                   "icon": str(b.get("icon") or "workspace_premium"), "image": media_url(b.get("image")),
                   "left": b.get("side") == "left"} for b in u.get("badges") or [] if isinstance(b, dict)]
        wa_url = str(u.get("webapp_url") or u.get("bot_webapp_url") or "") if u.get("is_bot") else ""
        return {"id": u.get("id"), "giftsCount": u.get("gifts_count") or 0, "name": uname(u), "seen": self._seen(u), "avatar": media_url(u.get("avatar")), "own": own,
                "isBot": bool(u.get("is_bot")), "webappUrl": wa_url,
                "webappTitle": str(u.get("webapp_title") or u.get("bot_webapp_title") or "Open") if wa_url else "",
                "rows": [{"label": a, "value": str(b), "kind": k, "html": linkify(str(b)) if k == "bio" else ""}
                         for a, b, k in rows if b],
                "badges": badges, "first": u.get("first_name") or "", "last": u.get("last_name") or "",
                "nameColor": str(u.get("name_color") or ""),
                "rarity": str(u.get("rarity") or ""),
                "rarityPromo": bool(u.get("rarity_promo")),
                "username": u.get("username") or "", "bio": u.get("bio") or "", "birthday": birthday}

    @Slot(int)
    def showUserProfile(self, ident):
        path = "/api/me" if ident == self.me else f"/api/user/{ident}"
        self._request(path, lambda u: self.profileReady.emit(self._profile(u)))

    @Slot(int)
    def openUserChat(self, ident):
        if ident == self.me:
            return self.openSaved()
        self._request(f"/api/user/{ident}", lambda u: self._open(self._item("u", u, "")))

    @Slot()
    def startBot(self):
        c = self._cur
        if not c or c["type"] != "user":
            return
        key, bid = c["key"], c["id"]

        def done(_):
            if self._cur and self._cur["key"] == key:
                self._binfo = {**self._binfo, "id": bid, "started": True}
                self.peerChanged.emit()
                self._load_history()
            self.soon.start()

        self._request(f"/api/binfo/{bid}/start", done, {"payload": ""})

    @Slot()
    def stopBot(self):
        c = self._cur
        if not c or c["type"] != "user":
            return
        key, bid = c["key"], c["id"]

        def done(_):
            if self._cur and self._cur["key"] == key:
                self._binfo = {**self._binfo, "id": bid, "started": False}
                self.peerChanged.emit()
            self.toast.emit("Бот остановлен")

        self._request(f"/api/binfo/{bid}/start", done, method="DELETE")

    def _channel_view(self, c):
        kind = "group" if c.get("kind") == "group" else "channel"
        linked_id = int(c.get("linked") or 0)
        linked_title = ""
        if linked_id:
            hit = next((x for x in self._lists["c"] if x["id"] == linked_id), None)
            linked_title = hit["name"] if hit else f"ID {linked_id}"
        return {
            "id": int(c["id"]), "kind": kind,
            "title": str(c.get("title") or ""),
            "username": str(c.get("username") or ""),
            "about": str(c.get("about") or ""),
            "subs": int(c.get("subs") or 0),
            "joined": bool(c.get("joined")), "mine": bool(c.get("mine")),
            "linked": linked_id, "linkedTitle": linked_title,
            "avatar": media_url(c.get("avatar")),
        }

    @Slot()
    def showChannelInfo(self):
        c = self._cur
        if not c or c["type"] == "user":
            return
        key = c["key"]

        def done(data):
            if self._cur and self._cur["key"] == key:
                self._cur["o"] = data
                self._cur["name"] = str(data.get("title") or self._cur["name"])
                self.peerChanged.emit()
            self.channelReady.emit(self._channel_view(data))

        self._request(f"/api/channels/{c['id']}", done)

    @Slot(int, str, str, str)
    def saveChannel(self, cid, title, username, about):
        def done(data):
            if self._cur and self._cur["type"] != "user" and self._cur["id"] == cid:
                self._cur["o"] = data
                self._cur["name"] = str(data.get("title") or self._cur["name"])
                self.peerChanged.emit()
            self._load_lists()
            self.channelReady.emit(self._channel_view(data))
            self.toast.emit("Сохранено")

        self._request(f"/api/channels/{cid}", done,
                      {"title": title.strip(), "username": username.strip().lstrip("@"), "about": about.strip()},
                      method="PUT")

    @Slot(int, int)
    def linkGroup(self, cid, group_id):
        def done(data):
            if self._cur and self._cur["type"] != "user" and self._cur["id"] == cid:
                self._cur["o"] = data
                self.peerChanged.emit()
            self._load_lists()
            self.channelReady.emit(self._channel_view(data))
            self.toast.emit("Группа обсуждения привязана")

        self._request(f"/api/channels/{cid}/link", done, {"group_id": group_id})

    @Slot(result="QVariantList")
    def myOwnedGroups(self):
        return [{"id": i["id"], "name": i["name"], "username": str(i["o"].get("username") or "")}
                for i in self._lists["c"] if i["type"] == "group" and i["o"].get("mine")]

    @Slot(str)
    def setNameColor(self, color):
        c = color.strip()
        if c and not re.fullmatch(r"#[0-9a-fA-F]{6}", c):
            self.toast.emit("Формат цвета: #rrggbb")
            return
        def done(data):
            val = data.get("name_color")
            self._me["name_color"] = val
            self.profileChanged.emit(self._profile(self._me))
            self.chatsChanged.emit()
            self.toast.emit("Цвет имени обновлён" if val else "Цвет имени сброшен")
        self._request("/api/me/name_color", done, {"color": c}, method="PUT")

    @Slot(int)
    def loadPollVoters(self, poll_id):
        def done(data):
            opts = []
            for opt in data.get("options") or []:
                voters = [{**v, "avatar": media_url(v.get("avatar"))} for v in opt.get("voters") or []]
                opts.append({"idx": opt.get("idx"), "text": str(opt.get("text") or ""), "voters": voters})
            self.votersReady.emit({"pollId": poll_id, "options": opts})
        self._request(f"/api/polls/{poll_id}/voters", done)

    @Slot(bool)
    def showProfile(self, own):
        ident = self.me if own else self._cur["id"]
        path = "/api/me" if own else f"/api/user/{ident}"
        self._request(path, lambda u: self.profileReady.emit(self._profile(u)))

    @Slot(int, str)
    def launchWebApp(self, bot_id, url):
        self._request("/api/webapp/init", self.webappLaunchReady.emit, {"bot_id": bot_id, "url": url, "platform": "tdesktop"})

    @Slot(int, str, str)
    def sendWebAppData(self, bot_id, data, button_text):
        self._request("/api/webapp/data", lambda _: self._cur and self._load_history(),
                      {"bot_id": bot_id, "data": data, "button_text": button_text})

    @Slot(int, str)
    def botCallback(self, msg_id, data):
        self._request("/api/bcallback", lambda _: None, {"message_id": msg_id, "data": data})

    @Slot(int)
    def openBotById(self, bot_id):
        self._request(f"/api/user/{bot_id}", lambda u: self._open(self._item("u", u)))

    @Slot(str, str, str, str, str)
    def saveProfile(self, first, last, username, bio, birthday):
        def done(data):
            self._got_me(data)
            self.profileReady.emit(self._profile(data))     # форма закрывается только после успеха
            self.toast.emit("Профиль обновлён")

        self._request("/api/me", done, {"first_name": first, "last_name": last, "username": username,
                                        "bio": bio, "birthday": birthday or None}, method="PUT")

QML = r"""
import QtCore
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Dialogs
import QtMultimedia
import QtQuick.Effects
import QtQuick.Layouts
import QtQuick.Shapes

ApplicationWindow {
    id: win
    width: 1100; height: 720; minimumWidth: 360; minimumHeight: 520
    visible: true
    title: "MatSenger"
    flags: Qt.Window | Qt.FramelessWindowHint
    readonly property bool big: visibility === Window.Maximized || visibility === Window.FullScreen
    function toggleBig() { big ? showNormal() : showMaximized() }
    background: Rectangle { radius: win.big ? 0 : 20; color: win.cont; border.width: win.big ? 0 : 1; border.color: win.outlineVar }
    header: Item {
        implicitHeight: 34
        DragHandler { target: null; onActiveChanged: if (active) win.startSystemMove() }
        TapHandler { onDoubleTapped: win.toggleBig() }
        Text { anchors { left: parent.left; leftMargin: 18; verticalCenter: parent.verticalCenter }
            text: "MatSenger"; color: win.variant; font.pixelSize: 13; font.weight: Font.Medium }
        Row {
            anchors { right: parent.right; rightMargin: 8; verticalCenter: parent.verticalCenter }
            spacing: 2
            IconBtn { implicitWidth: 28; sym: "remove"; tip: "Свернуть"; onClicked: win.showMinimized() }
            IconBtn { implicitWidth: 28; sym: "crop_square"; tip: win.big ? "Восстановить" : "Развернуть"; onClicked: win.toggleBig() }
            IconBtn { implicitWidth: 28; sym: win.ic.close; tip: "Закрыть"; onClicked: win.close() }
        }
    }
    // изменение размера за края и углы
    Item {
        parent: Overlay.overlay; anchors.fill: parent; z: 200
    Repeater {
        model: [Qt.LeftEdge, Qt.RightEdge, Qt.TopEdge, Qt.BottomEdge,
                Qt.TopEdge | Qt.LeftEdge, Qt.TopEdge | Qt.RightEdge, Qt.BottomEdge | Qt.LeftEdge, Qt.BottomEdge | Qt.RightEdge]
        MouseArea {
            required property int modelData
            readonly property bool l: modelData & Qt.LeftEdge
            readonly property bool r: modelData & Qt.RightEdge
            readonly property bool t: modelData & Qt.TopEdge
            readonly property bool b: modelData & Qt.BottomEdge
            readonly property bool corner: (l || r) && (t || b)
            z: corner ? 1 : 0; visible: !win.big
            width: corner ? 12 : (l || r) ? 5 : win.width
            height: corner ? 12 : (t || b) ? 5 : win.height
            x: r ? win.width - width : 0
            y: b ? win.height - height : 0
            cursorShape: corner ? ((t && l) || (b && r) ? Qt.SizeFDiagCursor : Qt.SizeBDiagCursor) : (l || r) ? Qt.SizeHorCursor : Qt.SizeVerCursor
            onPressed: win.startSystemResize(modelData)
        }
    }
    }
    onActiveChanged: backend.setActive(active)
    onClosing: close => {
        if (backend.hasTray && !backend.quitRequested()) {
            close.accepted = false
            win.hide()
            backend.setActive(false)
            backend.windowHidden()
        }
    }

    Settings { id: cfg; property int mode: 0; property int wall: 0; property bool anim: true; property int palette: 1
               property int textSize: 15; property int radius: 20; property bool ctrlSend: false; property string wallImage: ""; property int sideWidth: 360
               property string emoTab: "emoji"; property bool vnoteMode: false; property real audioVolume: 1.0; property real audioRate: 1.0; property int audioRepeat: 0; property bool audioMuted: false }
    function ms(t) { return cfg.anim ? t : 0 }

    // обновляет модель на месте: строки не пересоздаются, поэтому анимации не обрываются
    function syncModel(model, items, keyOf) {
        const keys = new Set(items.map(keyOf))
        for (let i = model.count - 1; i >= 0; i--)
            if (!keys.has(model.get(i).key)) model.remove(i)
        items.forEach((item, i) => {
            const key = keyOf(item), json = JSON.stringify(item)
            let j = i
            while (j < model.count && model.get(j).key !== key) j++
            if (j >= model.count) { model.insert(i, { key: key, json: json }); return }
            if (j !== i) model.move(j, i, 1)
            if (model.get(i).json !== json) model.setProperty(i, "json", json)
        })
    }
    readonly property bool dark: cfg.mode === 2 || (cfg.mode === 0 && Qt.styleHints.colorScheme === Qt.ColorScheme.Dark)
    function c(l, d) { return dark ? d : l }
    // SEEDS из theme.js
    readonly property var seeds: [
        ({light: {"primary": "#6750A4", "on-primary": "#FFFFFF", "primary-container": "#EADDFF", "on-primary-container": "#21005D", "secondary": "#625B71", "on-secondary": "#FFFFFF", "secondary-container": "#E8DEF8", "on-secondary-container": "#1D192B", "tertiary": "#7D5260", "on-tertiary": "#FFFFFF", "tertiary-container": "#FFD8E4", "on-tertiary-container": "#31111D", "surface": "#FEF7FF", "on-surface": "#1D1B20", "on-surface-variant": "#49454F", "surface-container-lowest": "#FFFFFF", "surface-container-low": "#F7F2FA", "surface-container": "#F3EDF7", "surface-container-high": "#ECE6F0", "surface-container-highest": "#E6E0E9", "outline": "#79747E", "outline-variant": "#CAC4D0", "inverse-surface": "#322F35", "inverse-on-surface": "#F5EFF7", "inverse-primary": "#D0BCFF"}, dark: {"primary": "#D0BCFF", "on-primary": "#381E72", "primary-container": "#4F378B", "on-primary-container": "#EADDFF", "secondary": "#CCC2DC", "on-secondary": "#332D41", "secondary-container": "#4A4458", "on-secondary-container": "#E8DEF8", "tertiary": "#EFB8C8", "on-tertiary": "#492532", "tertiary-container": "#633B48", "on-tertiary-container": "#FFD8E4", "surface": "#141218", "on-surface": "#E6E0E9", "on-surface-variant": "#CAC4D0", "surface-container-lowest": "#0F0D13", "surface-container-low": "#1D1B20", "surface-container": "#211F26", "surface-container-high": "#2B2930", "surface-container-highest": "#36343B", "outline": "#938F99", "outline-variant": "#49454F", "inverse-surface": "#E6E0E9", "inverse-on-surface": "#322F35", "inverse-primary": "#6750A4"}}),
        ({light: {"primary": "#0061A4", "on-primary": "#FFFFFF", "primary-container": "#D1E4FF", "on-primary-container": "#001D36", "secondary": "#535F70", "on-secondary": "#FFFFFF", "secondary-container": "#D7E3F7", "on-secondary-container": "#101C2B", "tertiary": "#6B5778", "on-tertiary": "#FFFFFF", "tertiary-container": "#F2DAFF", "on-tertiary-container": "#251431", "surface": "#FDFBFF", "on-surface": "#1A1C1E", "on-surface-variant": "#43474E", "surface-container-lowest": "#FFFFFF", "surface-container-low": "#F4F3F7", "surface-container": "#EEEDF1", "surface-container-high": "#E8E8EC", "surface-container-highest": "#E2E2E6", "outline": "#73777F", "outline-variant": "#C3C7CF", "inverse-surface": "#2F3033", "inverse-on-surface": "#F1F0F4", "inverse-primary": "#9ECAFF"}, dark: {"primary": "#9ECAFF", "on-primary": "#003258", "primary-container": "#00497D", "on-primary-container": "#D1E4FF", "secondary": "#BBC7DB", "on-secondary": "#253140", "secondary-container": "#3B4858", "on-secondary-container": "#D7E3F7", "tertiary": "#D6BEE4", "on-tertiary": "#3B2948", "tertiary-container": "#523F5F", "on-tertiary-container": "#F2DAFF", "surface": "#111318", "on-surface": "#E2E2E6", "on-surface-variant": "#C3C7CF", "surface-container-lowest": "#0C0E13", "surface-container-low": "#191C20", "surface-container": "#1E2025", "surface-container-high": "#282A2F", "surface-container-highest": "#33353A", "outline": "#8D9199", "outline-variant": "#43474E", "inverse-surface": "#E2E2E6", "inverse-on-surface": "#2F3033", "inverse-primary": "#0061A4"}}),
        ({light: {"primary": "#146C2E", "on-primary": "#FFFFFF", "primary-container": "#A0F6A8", "on-primary-container": "#002108", "secondary": "#516351", "on-secondary": "#FFFFFF", "secondary-container": "#D4E8D1", "on-secondary-container": "#0F1F11", "tertiary": "#39656C", "on-tertiary": "#FFFFFF", "tertiary-container": "#BDEAF2", "on-tertiary-container": "#001F24", "surface": "#F8FAF5", "on-surface": "#191D19", "on-surface-variant": "#414941", "surface-container-lowest": "#FFFFFF", "surface-container-low": "#F2F5EF", "surface-container": "#ECEFEA", "surface-container-high": "#E6E9E4", "surface-container-highest": "#E0E3DE", "outline": "#727970", "outline-variant": "#C1C9BE", "inverse-surface": "#2E312D", "inverse-on-surface": "#F0F2EC", "inverse-primary": "#85D98E"}, dark: {"primary": "#85D98E", "on-primary": "#003913", "primary-container": "#00531E", "on-primary-container": "#A0F6A8", "secondary": "#B8CCB6", "on-secondary": "#243425", "secondary-container": "#3A4B3A", "on-secondary-container": "#D4E8D1", "tertiary": "#A1CED6", "on-tertiary": "#00363C", "tertiary-container": "#1F4D53", "on-tertiary-container": "#BDEAF2", "surface": "#101410", "on-surface": "#E0E3DE", "on-surface-variant": "#C1C9BE", "surface-container-lowest": "#0B0F0B", "surface-container-low": "#191D19", "surface-container": "#1D211D", "surface-container-high": "#272B27", "surface-container-highest": "#323632", "outline": "#8B9389", "outline-variant": "#414941", "inverse-surface": "#E0E3DE", "inverse-on-surface": "#2E312D", "inverse-primary": "#146C2E"}}),
        ({light: {"primary": "#7D5700", "on-primary": "#FFFFFF", "primary-container": "#FFDEAC", "on-primary-container": "#271900", "secondary": "#6D5C3F", "on-secondary": "#FFFFFF", "secondary-container": "#F7DFBB", "on-secondary-container": "#251A04", "tertiary": "#4D6544", "on-tertiary": "#FFFFFF", "tertiary-container": "#CFEBC1", "on-tertiary-container": "#0C2007", "surface": "#FFF8F3", "on-surface": "#201B13", "on-surface-variant": "#4E4539", "surface-container-lowest": "#FFFFFF", "surface-container-low": "#FAF2E7", "surface-container": "#F4ECE1", "surface-container-high": "#EFE7DC", "surface-container-highest": "#E9E1D6", "outline": "#807567", "outline-variant": "#D2C5B4", "inverse-surface": "#352F27", "inverse-on-surface": "#F9EFE4", "inverse-primary": "#F9BD48"}, dark: {"primary": "#F9BD48", "on-primary": "#422C00", "primary-container": "#5F4100", "on-primary-container": "#FFDEAC", "secondary": "#DAC4A0", "on-secondary": "#3C2E15", "secondary-container": "#54452A", "on-secondary-container": "#F7DFBB", "tertiary": "#B4CEA6", "on-tertiary": "#203619", "tertiary-container": "#364D2E", "on-tertiary-container": "#CFEBC1", "surface": "#17130B", "on-surface": "#E9E1D6", "on-surface-variant": "#D2C5B4", "surface-container-lowest": "#120E07", "surface-container-low": "#201B13", "surface-container": "#241F17", "surface-container-high": "#2E2921", "surface-container-highest": "#39342B", "outline": "#9B8F80", "outline-variant": "#4E4539", "inverse-surface": "#E9E1D6", "inverse-on-surface": "#352F27", "inverse-primary": "#7D5700"}}),
        ({light: {"primary": "#9C4146", "on-primary": "#FFFFFF", "primary-container": "#FFDAD9", "on-primary-container": "#410008", "secondary": "#775657", "on-secondary": "#FFFFFF", "secondary-container": "#FFDAD9", "on-secondary-container": "#2C1516", "tertiary": "#755A2F", "on-tertiary": "#FFFFFF", "tertiary-container": "#FFDDAF", "on-tertiary-container": "#281800", "surface": "#FFF8F7", "on-surface": "#221919", "on-surface-variant": "#524343", "surface-container-lowest": "#FFFFFF", "surface-container-low": "#FFF0EF", "surface-container": "#FCEAE9", "surface-container-high": "#F6E4E3", "surface-container-highest": "#F0DEDC", "outline": "#857373", "outline-variant": "#D7C1C1", "inverse-surface": "#382E2E", "inverse-on-surface": "#FFEDEC", "inverse-primary": "#FFB3B4"}, dark: {"primary": "#FFB3B4", "on-primary": "#5F131B", "primary-container": "#7E2930", "on-primary-container": "#FFDAD9", "secondary": "#E6BDBD", "on-secondary": "#44292A", "secondary-container": "#5D3F40", "on-secondary-container": "#FFDAD9", "tertiary": "#E4C18D", "on-tertiary": "#422C05", "tertiary-container": "#5B431A", "on-tertiary-container": "#FFDDAF", "surface": "#1A1111", "on-surface": "#F0DEDC", "on-surface-variant": "#D7C1C1", "surface-container-lowest": "#140C0C", "surface-container-low": "#221919", "surface-container": "#271D1D", "surface-container-high": "#322828", "surface-container-highest": "#3D3232", "outline": "#A08C8C", "outline-variant": "#524343", "inverse-surface": "#F0DEDC", "inverse-on-surface": "#382E2E", "inverse-primary": "#9C4146"}}),
        ({light: {"primary": "#006A6A", "on-primary": "#FFFFFF", "primary-container": "#9CF1F0", "on-primary-container": "#002020", "secondary": "#4A6363", "on-secondary": "#FFFFFF", "secondary-container": "#CCE8E7", "on-secondary-container": "#051F1F", "tertiary": "#4B607C", "on-tertiary": "#FFFFFF", "tertiary-container": "#D3E4FF", "on-tertiary-container": "#041C35", "surface": "#F4FBFA", "on-surface": "#161D1D", "on-surface-variant": "#3F4948", "surface-container-lowest": "#FFFFFF", "surface-container-low": "#EEF5F4", "surface-container": "#E9EFEF", "surface-container-high": "#E3E9E9", "surface-container-highest": "#DDE4E3", "outline": "#6F7979", "outline-variant": "#BEC9C8", "inverse-surface": "#2B3231", "inverse-on-surface": "#ECF2F1", "inverse-primary": "#80D5D4"}, dark: {"primary": "#80D5D4", "on-primary": "#003737", "primary-container": "#004F4F", "on-primary-container": "#9CF1F0", "secondary": "#B0CCCB", "on-secondary": "#1B3534", "secondary-container": "#324B4B", "on-secondary-container": "#CCE8E7", "tertiary": "#B3C8E8", "on-tertiary": "#1C314B", "tertiary-container": "#334863", "on-tertiary-container": "#D3E4FF", "surface": "#0E1514", "on-surface": "#DDE4E3", "on-surface-variant": "#BEC9C8", "surface-container-lowest": "#090F0F", "surface-container-low": "#161D1D", "surface-container": "#1A2121", "surface-container-high": "#252B2B", "surface-container-highest": "#2F3636", "outline": "#899392", "outline-variant": "#3F4948", "inverse-surface": "#DDE4E3", "inverse-on-surface": "#2B3231", "inverse-primary": "#006A6A"}})]
    readonly property var tk: (seeds[cfg.palette] || seeds[1])[dark ? "dark" : "light"]
    readonly property color primary: tk["primary"]
    readonly property color primaryText: tk["on-primary"]
    readonly property color primaryBox: tk["primary-container"]
    readonly property color primaryInk: tk["on-primary-container"]
    readonly property color secondaryBox: tk["secondary-container"]
    readonly property color secondaryInk: tk["on-secondary-container"]
    readonly property color surface: tk["surface"]
    readonly property color ink: tk["on-surface"]
    readonly property color variant: tk["on-surface-variant"]
    readonly property color lowest: tk["surface-container-lowest"]
    readonly property color low: tk["surface-container-low"]
    readonly property color cont: tk["surface-container"]
    readonly property color high: tk["surface-container-high"]
    readonly property color highest: tk["surface-container-highest"]
    readonly property color outline: tk["outline"]
    readonly property color outlineVar: tk["outline-variant"]
    readonly property color error: c("#B3261E", "#F2B8B5")
    function layer(col, a) { return Qt.alpha(col, a) }

    // chat-settings.css: фоны чата [свой, classic, day, night]
    readonly property var walls: [[lowest, lowest], ["#a9d78f", "#9fd08a"], ["#b9dcf5", "#bcd9f2"], ["#0a0a0c", "#0a0a0c"],
        ["#7f7fd5", "#91eae4"], ["#ff9a8b", "#ff99ac"], ["#134e5e", "#71b280"], ["#2193b0", "#6dd5ed"],
        ["#ffecd2", "#fcb69f"], ["#a18cd1", "#fbc2eb"], ["#0f2027", "#2c5364"]]
    readonly property color inBubble: cfg.wall === 1 ? "#ffffff" : high
    readonly property color outBubble: cfg.wall === 1 ? "#effdde" : primaryBox
    readonly property color inText: cfg.wall === 1 ? "#1a1a1a" : ink
    readonly property color outText: cfg.wall === 1 ? "#1a1a1a" : primaryInk

    readonly property bool narrow: width < 720
    readonly property int thirtyBars: 36
    property bool drawerOpen: false
    property bool fabOpen: false
    function soon() { snack.show("Это пока есть только в веб-версии") }
    function rarityMeta(r) {
        const k = String(r || "").toLowerCase()
        const map = {
            uncommon: { label: "Необычный", color: "#2ea64d" },
            rare: { label: "Редкий", color: "#2f7bff" },
            epic: { label: "Эпический", color: "#9b6cff" },
            legendary: { label: "Легендарный", color: "#ff9f1a" },
            mythic: { label: "Мифический", color: "#ff3b6b" },
            special: { label: "Особый", color: "#18c8ff" },
            admin: { label: "System", color: "#ff5c8a" }
        }
        if (!k || k === "common") return null
        return map[k] || { label: k[0].toUpperCase() + k.slice(1), color: String(win.primary) }
    }
    // значки Material Symbols
    readonly property var ic: ({more: "more_vert", poll: "bar_chart", menu: "menu", search: "search", forum: "forum", person: "person", group: "group", campaign: "campaign", add: "add", back: "arrow_back", call: "call", video: "videocam", chat: "chat_bubble", attach: "attach_file", send: "send", bookmark: "bookmark", done: "done_all", moon: "dark_mode", settings: "settings", logout: "logout", close: "close"})

    color: "transparent"
    font.family: "Roboto Flex"
    font.pixelSize: 14

    component Icon: Item {
        property string sym
        property color tint: win.variant
        property int size: 24
        property bool filled
        implicitWidth: size; implicitHeight: size
        Text {
            anchors.centerIn: parent
            text: parent.sym; textFormat: Text.PlainText; color: parent.tint
            font.family: "Material Symbols Rounded"; font.pixelSize: parent.size
            font.variableAxes: ({ "FILL": parent.filled ? 1 : 0, "wght": 400, "GRAD": 0, "opsz": Math.max(20, Math.min(48, parent.size)) })
        }
    }
    component IconBtn: AbstractButton {
        id: ib
        scale: down ? 0.92 : 1
        Behavior on scale { NumberAnimation { duration: win.ms(100) } }
        property string sym
        property string tip
        property bool filled
        property color tint: win.variant
        implicitWidth: filled ? 48 : 40; implicitHeight: implicitWidth
        hoverEnabled: true
        ToolTip.visible: hovered && tip !== ""; ToolTip.text: tip; ToolTip.delay: 600
        background: Rectangle {
            radius: ib.down ? 12 : height / 2
            color: ib.filled ? (ib.enabled ? win.primary : win.layer(win.ink, 0.12))
                             : win.layer(win.ink, ib.hovered || ib.visualFocus ? 0.08 : 0)
            Behavior on radius { NumberAnimation { duration: win.ms(180) } }
            Behavior on color { ColorAnimation { duration: win.ms(150) } }
        }
        contentItem: Item {
            Icon {
                anchors.centerIn: parent; sym: ib.sym; filled: ib.filled
                tint: ib.filled ? (ib.enabled ? win.primaryText : win.layer(win.ink, 0.38)) : ib.tint
            }
        }
    }
    component Pill: AbstractButton {
        id: pill
        property bool flat
        scale: down ? 0.97 : 1
        Behavior on scale { NumberAnimation { duration: win.ms(100) } }
        implicitHeight: 40; Layout.fillWidth: true
        hoverEnabled: true
        opacity: enabled ? 1 : 0.38
        background: Rectangle {
            radius: pill.down ? 12 : 20
            color: pill.flat ? win.layer(win.primary, pill.hovered ? 0.08 : 0)
                             : pill.hovered ? Qt.lighter(win.primary, 1.08) : win.primary
            border.width: pill.visualFocus ? 3 : 0; border.color: win.variant
            Behavior on radius { NumberAnimation { duration: win.ms(180) } }
            Behavior on color { ColorAnimation { duration: win.ms(150) } }
        }
        contentItem: Text {
            text: pill.text; font.family: win.font.family; font.pixelSize: 14; font.weight: Font.Medium
            color: pill.flat ? win.primary : win.primaryText
            horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter
        }
    }
    component Field: TextField {
        id: f
        property string label
        Layout.fillWidth: true; implicitHeight: 56
        leftPadding: 16; rightPadding: 16; verticalAlignment: TextInput.AlignVCenter
        font.pixelSize: 16; color: win.ink; selectionColor: win.primaryBox
        selectedTextColor: win.primaryInk
        background: Rectangle {
            radius: 8; color: "transparent"
            border.width: f.activeFocus ? 2 : 1; border.color: f.activeFocus ? win.primary : win.outline
        }
        Rectangle {
            readonly property bool up: f.activeFocus || f.text !== ""
            x: 12; y: up ? -8 : 18
            width: lbl.implicitWidth + 8; height: lbl.implicitHeight
            color: win.low
            Behavior on y { NumberAnimation { duration: 180 } }
            Text {
                id: lbl; x: 4; text: f.label
                font.pixelSize: parent.up ? 12 : 15
                color: f.activeFocus ? win.primary : win.variant
            }
        }
    }
    component Avatar: Rectangle {
        id: av
        property string name
        property string source
        property int size: 50
        property int corner: size / 2
        implicitWidth: size; implicitHeight: size; radius: corner
        color: ["#6750A4", "#7D5260", "#1A73E8", "#1E8E3E", "#C2410C", "#00796B"]
               [(name.charCodeAt(0) + name.length || 0) % 6]
        Text {
            anchors.centerIn: parent; textFormat: Text.PlainText; visible: photo.status !== Image.Ready
            text: av.name ? String.fromCodePoint(av.name.codePointAt(0)).toUpperCase() : ""
            color: "white"; font.pixelSize: av.size * 0.4; font.weight: Font.Medium
        }
        Image { id: photo; anchors.fill: parent; source: av.source; fillMode: Image.PreserveAspectCrop; visible: false; sourceSize.width: 160 }
        Rectangle { id: mask; anchors.fill: parent; radius: av.radius; layer.enabled: true; visible: false }
        MultiEffect { anchors.fill: parent; source: photo; maskEnabled: true; maskSource: mask; visible: photo.status === Image.Ready }
    }
    component Row_: AbstractButton {
        id: dr
        property string sym
        property bool danger
        implicitHeight: 52; Layout.fillWidth: true; hoverEnabled: true
        background: Rectangle { radius: 26; color: win.layer(win.ink, dr.hovered || dr.visualFocus ? 0.08 : 0) }
        contentItem: RowLayout {
            spacing: 16
            Icon { Layout.leftMargin: 16; sym: dr.sym; tint: dr.danger ? win.error : win.variant }
            Text { Layout.fillWidth: true; text: dr.text; font.pixelSize: 14; font.weight: Font.Medium; color: dr.danger ? win.error : win.ink }
        }
    }
    component Morph: Item {
        id: morph
        property var fills: [win.primary, win.variant, win.secondaryInk]
        property bool running: visible
        property int shape: 0
        property real clock: 0
        property string outline
        readonly property var shapes: [
            t => 0.74 + 0.24 * Math.pow((Math.cos(12 * t) + 1) / 2, 1.5),
            t => 0.9 + 0.09 * Math.cos(9 * t),
            t => { const a = 2 * Math.PI / 5, m = (((t + Math.PI / 2) % a) + a) % a; return 0.5 * Math.cos(a / 2) / Math.cos(m - a / 2) * 1.04 + 0.45 },
            t => Math.pow(Math.pow(Math.abs(Math.cos(t)), 3) + Math.pow(Math.abs(Math.sin(t)) / 0.7, 3), -1 / 3),
            t => 0.82 + 0.16 * Math.pow((Math.cos(8 * t) + 1) / 2, 0.8),
            t => 0.78 + 0.2 * Math.cos(4 * t),
            t => 1 / Math.sqrt(Math.pow(Math.cos(t) / 0.74, 2) + Math.pow(Math.sin(t), 2))
        ]
        // 650 мс пауза, 700 мс переход с лёгким перелётом, как в веб-версии
        function draw() {
            const u = Math.max(0, clock - 650) / 700, x = Math.min(1, u) - 1
            const e = u > 0 ? 1 + 2.4 * x * x * x + 1.4 * x * x : 0
            const a = shapes[shape], b = shapes[(shape + 1) % shapes.length], c = width / 2
            let d = ""
            for (let k = 0; k < 96; k++) {
                const t = k * Math.PI / 48, r = (a(t) + (b(t) - a(t)) * e) * c / 1.1
                d += (k ? "L" : "M") + (c + r * Math.cos(t)).toFixed(2) + " " + (c + r * Math.sin(t)).toFixed(2)
            }
            outline = d + "Z"
        }
        Component.onCompleted: draw()
        FrameAnimation {
            running: morph.running && cfg.anim && win.visible
            onTriggered: {
                morph.clock += Math.min(frameTime, 0.1) * 1000
                if (morph.clock >= 1350) { morph.clock = 0; morph.shape = (morph.shape + 1) % morph.shapes.length }
                morph.rotation = (morph.rotation + frameTime * 40) % 360
                morph.draw()
            }
        }
        Shape {
            anchors.fill: parent; preferredRendererType: Shape.CurveRenderer
            ShapePath {
                strokeWidth: -1; fillColor: morph.fills[morph.shape % morph.fills.length]
                Behavior on fillColor { ColorAnimation { duration: 600 } }
                PathSvg { path: morph.outline }
            }
        }
    }
    component Divider: Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: win.outlineVar }

    // ---------- вход ----------
    Item {
        anchors.fill: parent
        visible: backend.page !== "main"
        Rectangle { anchors.fill: parent; anchors.margins: 6; radius: 20; color: win.surface }
        Rectangle {
            anchors.centerIn: parent
            width: 400; height: form.implicitHeight + 56; radius: 28
            color: win.low; border.color: win.outlineVar
            ColumnLayout {
                id: form
                anchors { fill: parent; margins: 28 }
                spacing: 16
                Item {
                    Layout.alignment: Qt.AlignHCenter
                    implicitWidth: 104; implicitHeight: 104
                    Morph { anchors.fill: parent }
                    Icon { anchors.centerIn: parent; size: 38; filled: true; sym: "send"; tint: win.primaryText }
                }
                Text { Layout.alignment: Qt.AlignHCenter; text: "MatSenger"; font.pixelSize: 28; font.weight: Font.Medium; color: win.ink }
                Text {
                    Layout.fillWidth: true; wrapMode: Text.Wrap; horizontalAlignment: Text.AlignHCenter; color: win.variant
                    text: backend.page === "code" ? "Код подтверждения отправлен в Telegram-бота."
                          : backend.hasKeys ? "Введите номер телефона" : "api_id и api_hash выдаются в MatSenger Core"
                }
                Field { id: apiId; label: "api_id"; visible: backend.page === "login" && !backend.hasKeys }
                Field { id: apiHash; label: "api_hash"; echoMode: TextInput.Password; visible: apiId.visible }
                Field { id: phone; label: "Номер телефона (+422…)"; visible: backend.page === "login" }
                Field { id: code; label: "Код"; visible: backend.page === "code"; onAccepted: backend.signIn(text) }
                Text {
                    Layout.fillWidth: true; visible: text !== ""; text: backend.error
                    textFormat: Text.PlainText; wrapMode: Text.Wrap; color: win.error
                }
                Pill {
                    text: backend.page === "login" ? "Далее" : "Войти"
                    enabled: !backend.busy
                    onClicked: backend.page === "login" ? backend.sendCode(apiId.text, apiHash.text, phone.text) : backend.signIn(code.text)
                }
                Pill { flat: true; text: "Изменить номер"; visible: backend.page === "code"; onClicked: backend.back() }
            }
        }
    }

    // ---------- общие элементы ----------
    component Sheet: Popup {
        id: sh
        property string title
        default property alias body: col.data
        parent: Overlay.overlay; anchors.centerIn: parent; modal: true; padding: 20
        width: Math.min(440, win.width - 24)
        height: Math.min(col.implicitHeight + 92, win.height - 24)
        background: Rectangle { radius: 28; color: win.low; border.color: win.outlineVar }
        enter: Transition {
            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: win.ms(160) }
            NumberAnimation { property: "scale"; from: 0.88; to: 1; duration: win.ms(300); easing.type: Easing.OutBack }
        }
        exit: Transition {
            NumberAnimation { property: "opacity"; to: 0; duration: win.ms(120) }
            NumberAnimation { property: "scale"; to: 0.94; duration: win.ms(120) }
        }
        contentItem: ColumnLayout {
            spacing: 12
            RowLayout {
                Text { Layout.fillWidth: true; text: sh.title; textFormat: Text.PlainText; elide: Text.ElideRight; color: win.ink; font.pixelSize: 22 }
                IconBtn { sym: win.ic.close; tip: "Закрыть"; onClicked: sh.close() }
            }
            ScrollView {
                id: sv
                Layout.fillWidth: true; Layout.fillHeight: true; contentWidth: availableWidth; clip: true
                ColumnLayout { id: col; width: sv.availableWidth; spacing: 12 }
            }
        }
    }
    component Check: CheckBox {
        id: ck
        Layout.fillWidth: true
        contentItem: Text { leftPadding: ck.indicator.width + 8; text: ck.text; color: win.ink; verticalAlignment: Text.AlignVCenter }
    }

    property var menuMsg: ({})
    property var profile: ({ rows: [], badges: [] })
    property string lastSent: ""

    function ask(title, text, action, withInput) {
        confirm.title = title; confirmText.text = text; confirm.action = action
        confirm.withInput = withInput === true; confirmInput.clear(); confirm.open()
    }
    property var selected: []
    function toggleSelect(id) { selected = selected.includes(id) ? selected.filter(i => i !== id) : selected.concat([id]) }
    function picked() { return backend.messages.filter(m => selected.includes(m.id)) }
    function followLink(href) {
        if (!backend.openLink(href)) win.ask("Переход по ссылке", href, () => Qt.openUrlExternally(href))
    }
    function askWebApp(botId, botName, botUser, url) {
        if (!url) return
        const trusted = cfg.value("wa_trust_" + botId, false)
        if (trusted === true || trusted === "true") { backend.launchWebApp(botId, url); return }
        waWarn.botId = botId; waWarn.url = url
        waWarnDesc.text = "MatSenger не ручается за содержимое сторонних WebApp. Приложению бота " + botName + (botUser ? " (@" + botUser + ")" : "") + " будут переданы ваше имя, username, ID и аватар.\n\n" + url
        waWarnSkip.checked = false; waWarn.open()
    }
    Connections { target: backend; function onGiftOpened(g) { win.openGift(g) } }
    Shortcut { sequence: "Escape"; enabled: win.selected.length > 0 && !forwardSheet.opened && !confirm.opened; onActivated: win.selected = [] }
    Shortcut { sequences: ["Ctrl+K", "Ctrl+Л"]; enabled: backend.page === "main"; onActivated: search.forceActiveFocus() }
    function stepReply(delta) {
        const m = backend.messages
        if (!m.length) return
        const curId = backend.peer.replyId || 0
        let idx = curId ? m.findIndex(x => x.id === curId) : -1
        if (idx < 0) {
            if (delta < 0) idx = m.length - 1
            else return
        } else {
            idx += delta
            if (idx >= m.length) { backend.reply(-1); return }
            if (idx < 0) idx = 0
        }
        backend.reply(m[idx].id)
        history.positionViewAtIndex(idx, ListView.Contain)
        input.forceActiveFocus()
    }
    Shortcut { sequence: "Ctrl+Up"; enabled: backend.peer.canSend === true; onActivated: win.stepReply(-1) }
    Shortcut { sequence: "Ctrl+Down"; enabled: backend.peer.canSend === true; onActivated: win.stepReply(1) }
    Shortcut { sequence: "Escape"; enabled: (backend.peer.replyId || 0) > 0 && win.selected.length === 0 && win.editing === null; onActivated: backend.reply(-1) }
    property var editing: null
    property string draft: ""
    function startEdit(m) {
        if (!editing) draft = input.text
        backend.reply(-1)
        editing = m; input.text = m.text; input.cursorPosition = input.length; input.forceActiveFocus()
    }
    function stopEdit() { editing = null; input.text = draft; draft = "" }
    Connections { target: backend; function onEditDone(id) { if (win.editing && win.editing.id === id) win.stopEdit() } }
    Shortcut { sequence: "Escape"; enabled: win.editing !== null; onActivated: win.stopEdit() }
    function closeAll() {
        selected = []; drawerOpen = false; fabOpen = false; audio.close(); viewer.close()
        for (const p of [pixelsSheet, emoPop, studio, settings, confirm, msgMenu, chatCtx, chatMenu, createSheet, pollSheet, badgeSheet, profileSheet, giftListSheet, shopSheet, giftSheet, transferSheet, forwardSheet, channelSheet, votersSheet]) p.close()
    }


    // ---------- эмодзи и стикеры ----------
    readonly property var emojis: ("😀 😃 😄 😁 😆 😅 😂 🤣 🥲 😊 😇 🙂 🙃 😉 😌 😍 🥰 😘 😗 😚 😋 😛 😜 🤪 😝 🤑 🤗 🤭 🤫 🤔 🤐 🤨 " +
        "😐 😑 😶 😏 😒 🙄 😬 😮‍💨 🤥 😔 😪 🤤 😴 😷 🤒 🤕 🤢 🤮 🤧 🥵 🥶 🥴 😵 🤯 🤠 🥳 😎 🤓 🧐 😕 😟 🙁 😮 😯 " +
        "😲 😳 🥺 😦 😧 😨 😰 😥 😢 😭 😱 😖 😣 😞 😓 😩 😫 🥱 😤 😡 😠 🤬 😈 👿 💀 💩 🤡 👻 👽 🤖 🙈 🙉 " +
        "👍 👎 👌 ✌️ 🤞 🤟 🤘 🤙 👈 👉 👆 👇 ✋ 👋 👏 🙌 🤝 🙏 💪 👀 " +
        "❤️ 🧡 💛 💚 💙 💜 🖤 🤍 💔 💕 💯 💥 💫 💤 🔥 ✨ 🎉 🎁 ⭐ ✅ ❌ ❓ ❗ 🚀 " +
        "🐱 🐶 🦊 🐻 🐼 🐸 🐵 🦄 🍎 🍕 🍔 🍟 🍩 🍪 🎂 ☕ 🍺 ⚽ 🎮 🎧 💻 📱 💡 💰").split(" ")

    function insertEmoji(e) {
        if (input.selectionStart !== input.selectionEnd) input.remove(input.selectionStart, input.selectionEnd)
        input.forceActiveFocus()
        input.insert(input.cursorPosition, e)
    }

    component StickerMedia: Item {
        id: sm
        property string url
        property bool video
        property bool gif
        // пропорции загруженной картинки или видео; 0, пока неизвестны
        readonly property real ratio: media.item && media.item.implicitWidth > 0 && media.item.implicitHeight > 0
                                      ? media.item.implicitWidth / media.item.implicitHeight : 0
        Loader { id: media; anchors.fill: parent; sourceComponent: sm.video ? clipView : sm.gif ? gifView : picView }
        Component { id: picView; Image { source: sm.url; fillMode: Image.PreserveAspectFit; sourceSize.width: 512; asynchronous: true } }
        Component { id: gifView; AnimatedImage { source: sm.url; fillMode: Image.PreserveAspectFit; asynchronous: true; playing: win.visible } }
        Component {
            id: clipView
            Item {
                implicitWidth: out.sourceRect.width; implicitHeight: out.sourceRect.height
                VideoOutput { id: out; anchors.fill: parent; fillMode: VideoOutput.PreserveAspectFit }
                MediaPlayer { source: sm.url; videoOutput: out; loops: MediaPlayer.Infinite; Component.onCompleted: play() }
            }
        }
    }
    component StickerGrid: Grid {
        id: sg
        property var items: []
        property bool removable
        signal picked(var sticker)
        signal removed(var sticker)
        columns: 4; spacing: 6
        readonly property real cell: Math.floor((width - 18) / 4)
        Repeater {
            model: sg.items
            AbstractButton {
                id: sc
                required property var modelData
                width: sg.cell; height: sg.cell; padding: 4; hoverEnabled: true
                scale: hovered ? 1.06 : 1
                Behavior on scale { NumberAnimation { duration: win.ms(160) } }
                ToolTip.visible: hovered && modelData.emoji !== ""; ToolTip.text: modelData.emoji; ToolTip.delay: 600
                onClicked: sg.picked(modelData)
                background: Rectangle { radius: 12; color: win.layer(win.ink, sc.hovered ? 0.08 : 0) }
                contentItem: StickerMedia { url: sc.modelData.url; video: sc.modelData.video; gif: sc.modelData.gif }
                IconBtn {
                    z: 2; visible: sg.removable; anchors { top: parent.top; right: parent.right }
                    implicitWidth: 24; sym: win.ic.close; tint: win.error; tip: "Удалить стикер"
                    onClicked: sg.removed(sc.modelData)
                }
            }
        }
    }
    component SmallPill: Pill { Layout.fillWidth: false; Layout.preferredWidth: implicitContentWidth + 32; width: implicitContentWidth + 32 }

    component EmojiPanel: Popup {
        id: ep
        width: Math.min(360, win.width - 28); height: Math.min(340, win.height * 0.55)
        x: parent.width - width; y: -height - 8; margins: 8; padding: 8
        closePolicy: Popup.CloseOnEscape | Popup.CloseOnPressOutsideParent
        background: Rectangle { radius: 28; color: win.high; border.color: win.outlineVar }
        onAboutToShow: if (cfg.emoTab === "stickers") backend.loadStickers()
        enter: Transition { NumberAnimation { property: "opacity"; from: 0; to: 1; duration: win.ms(180) } }
        contentItem: ColumnLayout {
            spacing: 6
            RowLayout {
                spacing: 4
                Repeater {
                    model: [["emoji", "😀 Эмодзи"], ["stickers", "✨ Стикеры"]]
                    Pill {
                        required property var modelData
                        implicitHeight: 34; flat: cfg.emoTab !== modelData[0]; text: modelData[1]
                        onClicked: { cfg.emoTab = modelData[0]; if (modelData[0] === "stickers") backend.loadStickers() }
                    }
                }
            }
            Divider {}
            GridView {
                visible: cfg.emoTab !== "stickers"
                Layout.fillWidth: true; Layout.fillHeight: true; clip: true
                cellWidth: Math.floor(width / 8); cellHeight: 40
                model: win.emojis
                ScrollBar.vertical: ScrollBar {}
                delegate: AbstractButton {
                    id: em
                    required property string modelData
                    width: GridView.view.cellWidth; height: 40; hoverEnabled: true
                    background: Rectangle { radius: 8; color: win.layer(win.ink, em.hovered ? 0.08 : 0) }
                    contentItem: Text { text: em.modelData; font.pixelSize: 22; color: win.ink; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter }
                    onClicked: win.insertEmoji(modelData)
                }
            }
            ColumnLayout {
                visible: cfg.emoTab === "stickers"; spacing: 6
                Flow {
                    Layout.fillWidth: true; spacing: 4
                    SmallPill { implicitHeight: 34; text: "+ Создать"; onClicked: { ep.close(); studio.start("list") } }
                    SmallPill { implicitHeight: 34; flat: true; text: "Найти паки"; onClicked: { ep.close(); studio.start("search") } }
                    SmallPill { implicitHeight: 34; flat: true; text: "@stickers"; onClicked: { ep.close(); backend.openStickerBot() } }
                }
                ListView {
                    id: packList
                    Layout.fillWidth: true; Layout.fillHeight: true; clip: true; spacing: 10
                    // закрытая панель не держит картинки и видео в памяти
                    model: ep.visible && cfg.emoTab === "stickers" ? backend.stickerPacks.filter(p => p.count > 0) : []
                    ScrollBar.vertical: ScrollBar {}
                    delegate: Column {
                        id: pk
                        required property var modelData
                        width: packList.width - 8; spacing: 6
                        RowLayout {
                            width: parent.width
                            Text { Layout.fillWidth: true; text: pk.modelData.title; textFormat: Text.PlainText; elide: Text.ElideRight; color: win.variant; font.pixelSize: 12; font.weight: Font.DemiBold }
                            SmallPill { visible: pk.modelData.mine; flat: true; implicitHeight: 24; text: "Изменить"; onClicked: { studio.edit(pk.modelData.id); ep.close() } }
                        }
                        StickerGrid { width: parent.width; items: pk.modelData.stickers; onPicked: s => { backend.sendSticker(s.file_id); ep.close() } }
                    }
                    Text {
                        anchors.centerIn: parent; width: parent.width - 24; visible: packList.count === 0
                        horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap; color: win.variant
                        text: "У тебя пока нет стикеров. Нажми «+ Создать», чтобы сделать свой пак, или открой бота @stickers."
                    }
                }
            }
        }
    }

    property bool recLocked: false
    Shortcut { sequence: "Escape"; enabled: recorder.active; onActivated: recorder.stop(false) }
    function recTime(ms) { const s = Math.floor(ms / 1000); return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0") }

    component RecButton: IconBtn {
        filled: true
        enabled: !recorder.busy
        sym: recorder.active ? win.ic.send : cfg.vnoteMode ? "videocam" : "mic"
        tip: recorder.active ? "Отправить" : "Нажмите, чтобы переключить. Зажмите, чтобы записать"
        MouseArea {
            anchors.fill: parent; preventStealing: true
            id: recArea; property point from
            property bool held: false
            property bool cancel: false
            Timer {
                id: hold; interval: 190
                onTriggered: recArea.held = recorder.start(cfg.vnoteMode)
            }
            onPressed: mouse => {
                from = Qt.point(mouse.x, mouse.y); held = false; cancel = false
                if (!recorder.active) { win.recLocked = false; hold.start() }
            }
            onPositionChanged: mouse => {
                if (!held || win.recLocked) return
                cancel = mouse.x - from.x < -70
                if (!cancel && mouse.y - from.y < -55) win.recLocked = true
            }
            onReleased: {
                if (hold.running) { hold.stop(); cfg.vnoteMode = !cfg.vnoteMode }
                else if (held) { if (cancel) recorder.stop(false); else if (!win.recLocked) recorder.stop(true) }
                else if (recorder.active) recorder.stop(true)
                held = false
            }
            onCanceled: { hold.stop(); if (recorder.active) win.recLocked = true; held = false }
        }
    }

    component RoundVideo: Item {
        id: rv
        property Item source
        Rectangle { id: round; anchors.fill: parent; radius: width / 2; visible: false; layer.enabled: true }
        MultiEffect { anchors.fill: parent; source: rv.source; maskEnabled: true; maskSource: round }
    }

    component VNote: Item {
        id: vn
        property string url
        VideoOutput { id: out; anchors.fill: parent; fillMode: VideoOutput.PreserveAspectCrop; visible: false; layer.enabled: true }
        Rectangle { anchors.fill: parent; radius: width / 2; color: "black" }
        RoundVideo { anchors.fill: parent; source: out }
        MediaPlayer { id: clip; source: vn.url; videoOutput: out; audioOutput: AudioOutput { device: devices.speaker } }
        Component.onCompleted: clip.pause()
        Icon { anchors.centerIn: parent; visible: clip.playbackState !== MediaPlayer.PlayingState; sym: "play_circle"; size: 56; filled: true; tint: "white" }
        MouseArea {
            anchors.fill: parent
            onClicked: {
                if (clip.playbackState === MediaPlayer.PlayingState) return clip.pause()
                if (clip.mediaStatus === MediaPlayer.EndOfMedia) clip.position = 0
                audio.pause(); clip.play()
            }
        }
    }

    Item {
        parent: Overlay.overlay; anchors.centerIn: parent; z: 90
        width: 240; height: 240
        visible: recorder.active && recorder.video && !recorder.busy
        Rectangle { anchors.fill: parent; anchors.margins: -6; radius: width / 2; color: win.error }
        VideoOutput { id: camView; anchors.fill: parent; fillMode: VideoOutput.PreserveAspectCrop; visible: false; layer.enabled: true
            Component.onCompleted: recorder.setSink(camView.videoSink) }
        RoundVideo { anchors.fill: parent; source: camView; transform: Scale { origin.x: 120; xScale: -1 } }
    }

    // ---------- основной экран ----------
    RowLayout {
        anchors { fill: parent; margins: win.narrow ? 6 : 12 }
        spacing: 0
        visible: backend.page === "main"

        Rectangle {
            id: side
            property string tab: "all"
            property bool archive: false
            readonly property int archived: backend.chats.filter(x => x.archived).length
            onArchivedChanged: if (archived === 0 && search.text.trim() === "") archive = false
            property var tabs: []
            function updateTabs() {
                const icons = { user: "person", group: "group", channel: "campaign" }
                const own = backend.folders.map(f => [f.title,
                    (f.types || []).length === 1 ? icons[f.types[0]] : "bookmark", "f:" + f.id])
                const next = own.length ? [["Все чаты", "forum", "all"]].concat(own)
                    : [["Все", "forum", "all"], ["Личные", "person", "user"],
                       ["Группы", "group", "group"], ["Каналы", "campaign", "channel"]]
                if (JSON.stringify(next) !== JSON.stringify(tabs)) tabs = next
                if (!next.some(t => t[2] === tab)) tab = "all"
            }
            Component.onCompleted: updateTabs()
            Connections { target: backend; function onChatsChanged() { side.updateTabs() } }
            function match(x) {
                if (search.text.trim() !== "" || tab === "all") return true
                if (!tab.startsWith("f:")) return x.type === tab
                const f = backend.folders.find(v => "f:" + v.id === tab)
                if (!f) return true
                const types = f.types || [], picked = f.chats || []
                let ok = (!types.length && !picked.length) || types.includes(x.type)
                         || picked.includes((x.type === "user" ? "u" : "c") + "|" + x.id)
                return ok && (!f.unread || x.unread > 0)
            }
            visible: !win.narrow || backend.peer.key === ""
            Layout.fillWidth: win.narrow
            Layout.preferredWidth: Math.max(280, Math.min(cfg.sideWidth, win.width - 400)); Layout.fillHeight: true
            color: win.surface; radius: 28; border.color: win.outlineVar

            ColumnLayout {
                anchors { fill: parent; margins: 1 }
                spacing: 0
                Rectangle {
                    Layout.fillWidth: true; Layout.margins: 12; implicitHeight: 52; radius: 26
                    color: search.activeFocus ? win.highest : win.high
                    RowLayout {
                        anchors { fill: parent; leftMargin: 6; rightMargin: 16 }
                        IconBtn { tip: "Меню"; sym: win.ic.menu; onClicked: win.drawerOpen = true }
                        TextField {
                            id: search
                            Layout.fillWidth: true; background: null; font.pixelSize: 16
                            color: win.ink; placeholderText: "Поиск чатов и каналов"; placeholderTextColor: win.variant
                            onTextChanged: searchDelay.restart()
                            Timer { id: searchDelay; interval: 300; onTriggered: backend.search(search.text) }
                        }
                        Icon { sym: win.ic.search }
                    }
                }
                Text {
                    Layout.leftMargin: 20; visible: backend.status !== "В сети"
                    text: backend.status; color: win.primary; font.pixelSize: 12
                }
                ListView {
                    id: topTabs
                    Layout.fillWidth: true; implicitHeight: 62; orientation: ListView.Horizontal; clip: true
                    boundsBehavior: Flickable.StopAtBounds
                    readonly property int countTabs: Math.max(1, side.tabs.length)
                    readonly property real availW: Math.max(240, width)
                    readonly property bool scrollable: countTabs * 86 > availW
                    readonly property real activeIdx: {
                        for (let i = 0; i < side.tabs.length; i++) if (side.tabs[i][2] === side.tab) return i
                        return -1
                    }
                    // Активная вкладка растягивается (1.38x), остальные делят остаток на 100% ширины
                    readonly property real weightSum: (countTabs - (activeIdx >= 0 ? 1 : 0)) + (activeIdx >= 0 ? 1.38 : 0)
                    model: side.tabs
                    WheelHandler {
                        enabled: topTabs.scrollable
                        onWheel: ev => {
                            const maxX = Math.max(0, topTabs.contentWidth - topTabs.width)
                            topTabs.contentX = Math.max(0, Math.min(maxX, topTabs.contentX - (ev.angleDelta.y || ev.angleDelta.x) * 0.6))
                        }
                    }
                    delegate: AbstractButton {
                        id: tb
                        required property var modelData
                        required property int index
                        readonly property bool on: side.tab === modelData[2]
                        readonly property real weight: on ? 1.38 : 1.0
                        width: topTabs.scrollable ? (on ? 124 : 92) : (topTabs.availW * weight / topTabs.weightSum)
                        height: 62; hoverEnabled: true
                        Behavior on width { NumberAnimation { duration: win.ms(260); easing.type: Easing.OutCubic } }
                        onClicked: {
                            side.tab = modelData[2]
                            if (topTabs.scrollable) topTabs.positionViewAtIndex(index, ListView.Contain)
                        }
                        background: Item {
                            Rectangle {
                                anchors { fill: parent; topMargin: 8; bottomMargin: 10; leftMargin: 4; rightMargin: 4 }
                                radius: 16
                                color: tb.on ? win.layer(win.primaryBox, 0.55) : win.layer(win.ink, tb.hovered ? 0.08 : 0)
                                Behavior on color { ColorAnimation { duration: win.ms(180) } }
                            }
                        }
                        contentItem: ColumnLayout {
                            spacing: 2
                            Icon {
                                Layout.alignment: Qt.AlignHCenter
                                sym: win.ic[tb.modelData[1]] || tb.modelData[1]
                                size: tb.on ? 23 : 21
                                filled: tb.on
                                tint: tb.on ? win.primary : win.variant
                            }
                            Text {
                                Layout.fillWidth: true; Layout.leftMargin: 6; Layout.rightMargin: 6
                                horizontalAlignment: Text.AlignHCenter; elide: Text.ElideRight
                                text: tb.modelData[0]; textFormat: Text.PlainText
                                font.pixelSize: 12; font.weight: tb.on ? Font.DemiBold : Font.Medium
                                color: tb.on ? win.primary : win.variant
                            }
                        }
                        Rectangle {
                            anchors { bottom: parent.bottom; horizontalCenter: parent.horizontalCenter }
                            width: tb.on ? Math.min(parent.width - 20, parent.width * 0.68) : 0
                            height: 3; radius: 2; color: win.primary
                            Behavior on width { NumberAnimation { duration: win.ms(280); easing.type: Easing.OutBack } }
                        }
                    }
                }
                Divider {}
                Row_ {
                    Layout.leftMargin: 8; Layout.rightMargin: 8
                    visible: search.text.trim() === "" && (side.archive || side.archived > 0)
                    sym: side.archive ? win.ic.back : "archive"
                    text: side.archive ? "Назад из архива" : "Архив · " + side.archived
                    onClicked: side.archive = !side.archive
                }
                ListView {
                    id: list
                    Layout.fillWidth: true; Layout.fillHeight: true; Layout.margins: 8
                    clip: true; spacing: 2
                    model: ListModel { id: chatModel }
                    readonly property var wanted: backend.chats.filter(x => side.match(x) && (search.text.trim() !== "" || x.archived === side.archive))
                    onWantedChanged: win.syncModel(chatModel, wanted, x => x.key)
                    Component.onCompleted: win.syncModel(chatModel, wanted, x => x.key)
                    add: Transition {
                        NumberAnimation { property: "opacity"; from: 0; to: 1; duration: win.ms(220) }
                        NumberAnimation { property: "x"; from: -24; to: 0; duration: win.ms(260); easing.type: Easing.OutCubic }
                    }
                    move: Transition { NumberAnimation { properties: "x,y"; duration: win.ms(300); easing.type: Easing.OutCubic } }
                    displaced: Transition {
                        NumberAnimation { properties: "x,y"; duration: win.ms(300); easing.type: Easing.OutCubic }
                        NumberAnimation { property: "opacity"; to: 1; duration: win.ms(120) }
                    }
                    ScrollBar.vertical: ScrollBar {}
                    delegate: AbstractButton {
                        id: row
                        required property string json
                        readonly property var modelData: JSON.parse(json)
                        readonly property bool on: modelData.key === backend.peer.key
                        width: list.width; height: 70; hoverEnabled: true; padding: 10; leftPadding: 14; rightPadding: 14
                        onClicked: backend.openChat(modelData.key)
                        TapHandler { acceptedButtons: Qt.RightButton; onTapped: eventPoint => chatCtx.openFor(row, eventPoint.position, row.modelData) }
                        background: Rectangle {
                            radius: row.on || row.down ? 28 : 16
                            color: row.on ? win.secondaryBox : win.layer(win.ink, row.hovered ? 0.08 : 0)
                            Behavior on radius { NumberAnimation { duration: win.ms(220) } }
                            Behavior on color { ColorAnimation { duration: win.ms(180) } }
                        }
                        contentItem: RowLayout {
                            spacing: 14
                            Avatar { name: row.modelData.name; source: row.modelData.avatar; corner: row.on ? 16 : 25; Behavior on corner { NumberAnimation { duration: win.ms(220) } } }
                            ColumnLayout {
                                spacing: 2
                                Text {
                                    Layout.fillWidth: true; text: row.modelData.name; textFormat: Text.PlainText; elide: Text.ElideRight
                                    font.pixelSize: 16; font.weight: Font.Medium; color: row.on ? win.secondaryInk : (row.modelData.nameColor || win.ink)
                                }
                                Text {
                                    Layout.fillWidth: true; text: row.modelData.last; textFormat: Text.PlainText; elide: Text.ElideRight
                                    maximumLineCount: 1; color: win.variant
                                }
                            }
                            AbstractButton {
                                visible: (row.modelData.webappUrl || "") !== ""
                                implicitHeight: 28; leftPadding: 10; rightPadding: 10
                                onClicked: win.askWebApp(row.modelData.id, row.modelData.name, (row.modelData.o && row.modelData.o.username) || "", row.modelData.webappUrl)
                                background: Rectangle { radius: 14; color: win.primaryBox }
                                contentItem: Text { text: row.modelData.webappTitle || "Open"; color: win.primaryInk; font.pixelSize: 12; font.weight: Font.DemiBold; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter }
                            }
                            Rectangle {
                                readonly property var rm: win.rarityMeta(row.modelData.rarity)
                                visible: rm !== null; implicitWidth: 8; implicitHeight: 8; radius: 4
                                color: rm ? rm.color : "transparent"
                                ToolTip.visible: rh.hovered && rm !== null; ToolTip.text: rm ? "Номер: " + rm.label : ""
                                HoverHandler { id: rh }
                            }
                            Icon { visible: row.modelData.muted === true; sym: "volume_off"; size: 16 }
                            Icon { visible: row.modelData.pinned === true && row.modelData.unread === 0; sym: "push_pin"; size: 16 }
                            Rectangle {
                                visible: row.modelData.unread > 0
                                implicitWidth: Math.max(20, n.implicitWidth + 12); implicitHeight: 20; radius: 10; color: row.modelData.muted ? win.outline : win.primary
                                Text { id: n; anchors.centerIn: parent; text: row.modelData.unread; color: win.primaryText; font.pixelSize: 11; font.bold: true }
                            }
                        }
                    }
                    Text { anchors.centerIn: parent; visible: list.count === 0; text: "Здесь пока пусто"; color: win.variant }
                }
            }

            // FAB «Создать»
            ColumnLayout {
                anchors { right: parent.right; bottom: parent.bottom; margins: 16 }
                spacing: 8
                Repeater {
                    model: win.fabOpen ? [["Новая группа", "group"], ["Новый канал", "campaign"], ["Избранное", "bookmark"]] : []
                    AbstractButton {
                        id: mini
                        required property var modelData
                        required property int index
                        NumberAnimation on opacity { from: 0; to: 1; duration: win.ms(160 + (2 - mini.index) * 50) }
                        NumberAnimation on scale { from: 0.6; to: 1; duration: win.ms(220 + (2 - mini.index) * 50); easing.type: Easing.OutBack }
                        Layout.alignment: Qt.AlignRight; implicitHeight: 48; leftPadding: 16; rightPadding: 20
                        background: Rectangle { radius: 24; color: win.secondaryBox }
                        contentItem: RowLayout {
                            spacing: 10
                            Icon { sym: win.ic[mini.modelData[1]]; tint: win.secondaryInk }
                            Text { text: mini.modelData[0]; color: win.secondaryInk; font.pixelSize: 14; font.weight: Font.Medium }
                        }
                        onClicked: {
                            const what = modelData[1]
                            win.fabOpen = false
                            what === "bookmark" ? backend.openSaved() : createSheet.start(what === "group" ? "group" : "channel")
                        }
                    }
                }
                AbstractButton {
                    id: fab
                    Layout.alignment: Qt.AlignRight; implicitHeight: 56; leftPadding: 18; rightPadding: 22
                    onClicked: win.fabOpen = !win.fabOpen
                    background: Rectangle { radius: fab.down ? 28 : 16; color: win.primaryBox; Behavior on radius { NumberAnimation { duration: win.ms(180) } } }
                    contentItem: RowLayout {
                        spacing: 10
                        Icon { sym: win.ic.add; tint: win.primaryInk; rotation: win.fabOpen ? 45 : 0; Behavior on rotation { NumberAnimation { duration: win.ms(250); easing.type: Easing.OutBack } } }
                        Text { text: "Создать"; color: win.primaryInk; font.pixelSize: 14; font.weight: Font.Medium }
                    }
                }
            }

            // выдвижное меню
            Rectangle {
                anchors.fill: parent; radius: side.radius; color: "#66000000"
                opacity: win.drawerOpen ? 1 : 0; visible: opacity > 0
                Behavior on opacity { NumberAnimation { duration: win.ms(220) } }
                MouseArea { anchors.fill: parent; hoverEnabled: true; onClicked: win.drawerOpen = false; onWheel: {} }
                Rectangle {
                    width: Math.min(300, parent.width - 40); height: parent.height; radius: 28; color: win.low
                    x: win.drawerOpen ? 0 : -width
                    Behavior on x { NumberAnimation { duration: win.ms(280); easing.type: Easing.OutCubic } }
                    MouseArea { anchors.fill: parent }
                    ScrollView {
                        id: drawerScroll
                        anchors { fill: parent; margins: 12 }
                        contentWidth: availableWidth; clip: true
                        ColumnLayout {
                            width: drawerScroll.availableWidth; spacing: 2
                            Avatar { Layout.leftMargin: 12; size: 64; name: backend.my.name; source: backend.my.avatar }
                            Text { Layout.leftMargin: 12; Layout.topMargin: 8; text: backend.my.name; textFormat: Text.PlainText; color: win.ink; font.pixelSize: 16; font.weight: Font.Medium }
                            Text { Layout.leftMargin: 12; Layout.bottomMargin: 8; text: backend.my.phone; color: win.variant }
                            Divider {}
                            Row_ { sym: win.ic.person; text: "Мой профиль"; onClicked: { win.drawerOpen = false; backend.showProfile(true) } }
                            Row_ { sym: win.ic.group; text: "Новая группа"; onClicked: { win.drawerOpen = false; createSheet.start("group") } }
                            Row_ { sym: win.ic.campaign; text: "Новый канал"; onClicked: { win.drawerOpen = false; createSheet.start("channel") } }
                            Divider {}
                            Row_ { sym: win.ic.bookmark; text: "Избранное"; onClicked: { win.drawerOpen = false; backend.openSaved() } }
                            Row_ { sym: win.ic.done; text: "Прочитать на сервере"; onClicked: { win.drawerOpen = false; backend.readAll() } }
                            Row_ { sym: win.ic.moon; text: win.dark ? "Ночной режим: вкл" : "Ночной режим: выкл"; onClicked: cfg.mode = win.dark ? 1 : 2 }
                            Row_ { sym: "toll"; text: "Pixels"; onClicked: { win.drawerOpen = false; pixelsSheet.start() } }
                            Row_ { sym: win.ic.settings; text: "Настройки"; onClicked: { win.drawerOpen = false; settings.open() } }
                            Divider {}
                            Row_ { sym: win.ic.logout; text: "Выйти"; danger: true; onClicked: backend.logout() }
                            Text { Layout.leftMargin: 12; Layout.topMargin: 8; text: "MatSenger Material 3\nDesktop"; color: win.variant; font.pixelSize: 12 }
                        }
                    }
                }
            }
        }

        Item {
            visible: !win.narrow
            implicitWidth: 12; Layout.fillHeight: true
            Rectangle {
                anchors.centerIn: parent; width: 4; radius: 2
                height: grip.pressed || grip.containsMouse ? 64 : 32
                color: grip.pressed || grip.containsMouse ? win.primary : win.outlineVar
                Behavior on height { NumberAnimation { duration: win.ms(150) } }
            }
            MouseArea {
                id: grip
                property real fromX
                property real fromW
                anchors.fill: parent; hoverEnabled: true; cursorShape: Qt.SplitHCursor; preventStealing: true
                onPressed: mouse => { fromX = mapToItem(null, mouse.x, 0).x; fromW = side.width }
                onPositionChanged: mouse => { if (pressed) cfg.sideWidth = Math.max(280, Math.min(win.width - 400, fromW + mapToItem(null, mouse.x, 0).x - fromX)) }
                onDoubleClicked: cfg.sideWidth = 360
            }
        }

        Rectangle {
            visible: !win.narrow || backend.peer.key !== ""
            Layout.fillWidth: true; Layout.fillHeight: true
            color: win.surface; radius: 28; border.color: win.outlineVar
            transform: Translate { id: slide }
    // Глобальная панель аудио — только внутри правой панели чата.
    Rectangle {
        id: playerBar
        z: 20
        anchors.left: parent.left
        anchors.right: parent.right
        visible: backend.page === "main" && (audio.ident !== "" || audio.wanted !== "")
        x: 0
        y: 0
        width: parent.width
        height: 52
        color: win.high
        Rectangle { anchors { left: parent.left; right: parent.right; bottom: parent.bottom } height: 1; color: win.outlineVar }
        RowLayout {
            anchors { fill: parent; leftMargin: 12; rightMargin: 12; topMargin: 2; bottomMargin: 4 }
            spacing: 5
            IconBtn { implicitWidth: 30; sym: "skip_previous"; tip: "Предыдущий трек"; enabled: audio.queueIndex > 0 || audio.repeatMode === 1; onClicked: audio.previous() }
            IconBtn { implicitWidth: 30; sym: audio.playing ? "pause" : "play_arrow"; tip: audio.playing ? "Пауза" : "Воспроизвести"; enabled: audio.ident !== ""; onClicked: audio.playing ? audio.pause() : audio.play() }
            IconBtn { implicitWidth: 30; sym: "skip_next"; tip: "Следующий трек"; enabled: audio.queueIndex < audio.queue.length - 1 || audio.repeatMode === 1; onClicked: audio.next() }
            Text {
                Layout.fillWidth: true; Layout.minimumWidth: 40
                text: audio.wanted !== "" ? "Загрузка аудио…" : audio.label
                textFormat: Text.PlainText; elide: Text.ElideMiddle
                color: win.ink; font.pixelSize: 13; font.weight: Font.Medium
            }
            Text { text: audio.time(audio.position); color: win.variant; font.pixelSize: 11; Layout.alignment: Qt.AlignVCenter }
            IconBtn { visible: !win.narrow; implicitWidth: 28; sym: audioOut.muted || audioOut.volume === 0 ? "volume_off" : "volume_up"; tip: "Звук"; onClicked: { audioOut.muted = !audioOut.muted; cfg.audioMuted = audioOut.muted } }
            Slider { visible: !win.narrow; Layout.preferredWidth: 72; Layout.maximumWidth: 84; from: 0; to: 1; value: audioOut.volume; onMoved: { audioOut.volume = value; cfg.audioVolume = value; audioOut.muted = false; cfg.audioMuted = false } }
            IconBtn { implicitWidth: 30; sym: audio.repeatMode === 2 ? "repeat_one" : "repeat"; tint: audio.repeatMode ? win.primary : win.variant; tip: "Повтор"; onClicked: { audio.repeatMode = (audio.repeatMode + 1) % 3; cfg.audioRepeat = audio.repeatMode } }
            AbstractButton {
                implicitWidth: 34; implicitHeight: 30
                onClicked: audio.cycleSpeed()
                contentItem: Text { text: audio.speed.toFixed(2).replace(/0+$/, "").replace(/\.$/, "") + "X"; color: win.ink; font.pixelSize: 11; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter }
                background: Rectangle { color: "transparent" }
            }
            IconBtn { implicitWidth: 28; sym: win.ic.close; tip: "Закрыть плеер"; onClicked: audio.close() }
        }
        Rectangle {
            x: 0; y: parent.height - 3; height: 3
            width: audio.duration > 0 ? parent.width * Math.min(1, audio.position / audio.duration) : 0
            color: win.primary
        }
        MouseArea {
            anchors { left: parent.left; right: parent.right; bottom: parent.bottom }
            height: 12; cursorShape: Qt.PointingHandCursor
            onClicked: if (audio.duration > 0) audio.position = Math.max(0, Math.min(1, mouse.x / width)) * audio.duration
            onPositionChanged: if (pressed && audio.duration > 0) audio.position = Math.max(0, Math.min(1, mouse.x / width)) * audio.duration
        }
    }

            onVisibleChanged: if (visible && win.narrow) slideIn.restart()
            NumberAnimation { id: slideIn; target: slide; property: "x"; from: win.width * 0.3; to: 0; duration: win.ms(260); easing.type: Easing.OutCubic }
            ColumnLayout {
                anchors { fill: parent; margins: 1; topMargin: playerBar.visible ? 53 : 1 }
                spacing: 0
                RowLayout {
                    Layout.fillWidth: true; Layout.preferredHeight: 64; Layout.leftMargin: 12; Layout.rightMargin: 8; spacing: 8
                    visible: backend.peer.key !== ""
                    IconBtn { visible: win.narrow; sym: win.ic.back; tip: "Назад"; onClicked: backend.closeChat() }
                    Avatar {
                        size: 42; name: backend.peer.name; source: backend.peer.avatar
                        TapHandler { onTapped: backend.peer.type === "user" ? backend.showProfile(false) : backend.showChannelInfo() }
                        HoverHandler { cursorShape: Qt.PointingHandCursor }
                    }
                    AbstractButton {
                        Layout.fillWidth: true
                        onClicked: backend.peer.type === "user" ? backend.showProfile(false) : backend.showChannelInfo()
                        contentItem: ColumnLayout {
                            spacing: 0
                            Text { Layout.fillWidth: true; text: backend.peer.name; textFormat: Text.PlainText; elide: Text.ElideRight; font.pixelSize: 18; font.weight: Font.Medium; color: backend.peer.nameColor || win.ink }
                            Text { Layout.fillWidth: true; text: backend.peer.sub; textFormat: Text.PlainText; elide: Text.ElideRight; font.pixelSize: 13; color: win.variant }
                        }
                    }
                    IconBtn { visible: backend.peer.canCall === true; sym: win.ic.call; tip: "Аудиозвонок"; onClicked: win.soon() }
                    IconBtn { visible: backend.peer.canCall === true; sym: win.ic.video; tip: "Видеозвонок"; onClicked: win.soon() }
                    IconBtn { visible: backend.peer.canLink === true; sym: win.ic.chat; tip: "Обсуждение"; onClicked: backend.openLinked() }
                    IconBtn {
                        visible: backend.peer.key !== ""
                        sym: win.ic.more; tip: "Ещё"; onClicked: chatMenu.open()
                    }
                }
                Divider { visible: backend.peer.key !== "" }
                Rectangle {
                    Layout.fillWidth: true; Layout.fillHeight: true; Layout.margins: 6
                    radius: 22
                    gradient: Gradient {
                        GradientStop { position: 0; color: win.walls[cfg.wall][0] }
                        GradientStop { position: 1; color: win.walls[cfg.wall][1] }
                    }
                    Image {
                        id: wallArt
                        anchors.fill: parent; asynchronous: true; fillMode: Image.PreserveAspectCrop; clip: true
                        visible: false; layer.enabled: true; source: cfg.wallImage; sourceSize.width: 1600
                    }
                    Rectangle { id: wallMask; anchors.fill: parent; radius: 22; visible: false; layer.enabled: true }
                    MultiEffect {
                        anchors.fill: parent; source: wallArt; maskEnabled: true; maskSource: wallMask
                        visible: cfg.wall === 0 && wallArt.status === Image.Ready
                    }
                    ListView {
                        id: history
                        property string shown: ""
                        property bool live: false
                        anchors { top: parent.top; bottom: parent.bottom; horizontalCenter: parent.horizontalCenter; margins: 12 }
                        width: Math.min(760, parent.width - 24)
                        clip: true; spacing: 6; cacheBuffer: 4000
                        ScrollBar.vertical: ScrollBar {}
                        model: ListModel { id: messageModel }
                        // поле ввода выросло (превью, ответ): остаёмся внизу
                        onHeightChanged: if (contentHeight - contentY - height < 160) Qt.callLater(positionViewAtEnd)
                        function reload() {
                            const same = shown === backend.peer.key && count > 0
                            const end = !same || atYEnd
                            shown = backend.peer.key
                            if (!same) { live = false; messageModel.clear() }
                            win.syncModel(messageModel, backend.messages, m => String(m.id))
                            forceLayout()
                            if (end) Qt.callLater(positionViewAtEnd)
                            Qt.callLater(() => history.live = history.count > 0)
                        }
                        add: Transition {
                            enabled: history.live && cfg.anim
                            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: 200 }
                            NumberAnimation { property: "scale"; from: 0.85; to: 1; duration: 300; easing.type: Easing.OutBack }
                        }
                        displaced: Transition {
                            NumberAnimation { property: "y"; duration: win.ms(220); easing.type: Easing.OutCubic }
                            NumberAnimation { properties: "opacity,scale"; to: 1; duration: win.ms(120) }
                        }
                        delegate: Item {
                            id: line
                            required property string json
                            readonly property var modelData: JSON.parse(json)
                            readonly property bool mine: modelData.mine
                            width: history.width; height: stack.height
                            Rectangle { anchors.fill: parent; radius: 12; color: win.layer(win.primary, 0.18); visible: win.selected.includes(line.modelData.id) }
                            Rectangle { anchors.fill: parent; anchors.margins: -2; radius: 14; color: win.layer(win.primary, 0.16); border.width: 1; border.color: win.layer(win.primary, 0.45); visible: (backend.peer.replyId || 0) === line.modelData.id && !win.selected.includes(line.modelData.id) }
                            MouseArea { anchors.fill: parent; z: 5; visible: win.selected.length > 0; onClicked: win.toggleSelect(line.modelData.id) }

                            Avatar {
                                z: 2; size: 30
                                visible: backend.peer.type === "group" && !line.mine && (line.modelData.senderId || 0) > 0
                                anchors { left: parent.left; bottom: stack.bottom }
                                name: line.modelData.author || ""
                                source: line.modelData.senderAvatar || ""
                                TapHandler { onTapped: backend.showUserProfile(line.modelData.senderId) }
                                HoverHandler { cursorShape: Qt.PointingHandCursor }
                            }
                            Column {
                                id: stack
                                width: parent.width; spacing: 6
                                Rectangle {
                                    visible: line.modelData.day !== ""
                                    anchors.horizontalCenter: parent.horizontalCenter
                                    width: dayText.implicitWidth + 24; height: 26; radius: 13; color: win.secondaryBox
                                    Text { id: dayText; anchors.centerIn: parent; text: line.modelData.day; color: win.secondaryInk; font.pixelSize: 12 }
                                }
                                Rectangle {
                                    id: bubble
                                    readonly property bool bare: line.modelData.files.length === 1 && line.modelData.files[0].sticker === true
                                                                 && line.modelData.text === "" && line.modelData.quote === ""
                                    property real stickerWidth: 192
                                    Binding on width {
                                        when: bubble.bare
                                        value: Math.max(bubble.stickerWidth, who.implicitWidth, fwdLabel.visible ? Math.min(240, fwdLabel.implicitWidth) : 0, meta.implicitWidth) + 28
                                    }
                                    readonly property bool groupSender: backend.peer.type === "group" && !line.mine && (line.modelData.senderId || 0) > 0
                                    x: line.mine ? parent.width - width : (groupSender ? 38 : 0)
                                    width: Math.min(480, line.width * 0.86 - (groupSender ? 38 : 0))
                                    // короткий текст без вложений сужает пузырь
                                    Binding on width {
                                        when: line.modelData.files.length === 0 && line.modelData.poll.id === undefined
                                        value: Math.min(line.width * 0.86, 520, Math.max(probe.implicitWidth, who.implicitWidth, quote.implicitWidth, meta.implicitWidth) + 30)
                                    }
                                    height: inner.implicitHeight + 16; radius: cfg.radius
                                    bottomLeftRadius: line.mine ? cfg.radius : 6
                                    bottomRightRadius: line.mine ? 6 : cfg.radius
                                    color: bare ? "transparent" : line.mine ? win.outBubble : win.inBubble
                                    readonly property color fg: bare ? win.ink : line.mine ? win.outText : win.inText
                                    Text { id: probe; visible: false; text: line.modelData.text; textFormat: Text.PlainText; font.pixelSize: cfg.textSize }
                                    TapHandler {
                                        acceptedButtons: Qt.RightButton
                                        onTapped: eventPoint => msgMenu.openFor(bubble, eventPoint.position, line.modelData)
                                    }
                                    TapHandler { onLongPressed: msgMenu.openFor(bubble, point.position, line.modelData) }
                                    ColumnLayout {
                                        id: inner
                                        x: 14; y: 8; width: parent.width - 28; spacing: 4
                                        Text { id: who; Layout.fillWidth: true; visible: text !== ""; text: line.modelData.author; textFormat: Text.PlainText; elide: Text.ElideRight; color: line.modelData.nameColor || win.primary; font.pixelSize: 13; font.weight: Font.DemiBold
                                            TapHandler { onTapped: if (backend.peer.type === "group" && (line.modelData.senderId || 0) > 0) backend.showUserProfile(line.modelData.senderId) }
                                            HoverHandler { cursorShape: backend.peer.type === "group" && (line.modelData.senderId || 0) > 0 ? Qt.PointingHandCursor : Qt.ArrowCursor }
                                            Rectangle { z: -1; visible: bubble.bare; x: -8; y: -3; width: parent.contentWidth + 16; height: parent.height + 6; radius: 12; color: win.high } }
                                        Text { id: fwdLabel; Layout.fillWidth: true; visible: line.modelData.fwd !== ""; text: "Переслано от " + line.modelData.fwd; textFormat: Text.PlainText; elide: Text.ElideRight; color: win.primary; font.pixelSize: 12
                                            Rectangle { z: -1; visible: bubble.bare; x: -8; y: -3; width: parent.contentWidth + 16; height: parent.height + 6; radius: 12; color: win.high } }
                                        Text { id: quote; Layout.fillWidth: true; visible: text !== ""; text: line.modelData.quote; textFormat: Text.PlainText; elide: Text.ElideRight; maximumLineCount: 1; color: bubble.fg; opacity: 0.65; font.pixelSize: 13 }
                                        Repeater {
                                            model: line.modelData.files.length
                                            ColumnLayout {
                                                id: att
                                                required property int index
                                                readonly property var modelData: line.modelData.files[index] || ({ image: "" })
                                                readonly property bool sound: /^(Аудио|Голосовое)$/.test(modelData.label) || /\.(mp3|m4a|ogg|oga|opus|flac|wav)$/i.test(modelData.name)
                                                Layout.fillWidth: true
                                                Loader {
                                                    id: stickerBox
                                                    active: att.modelData.sticker === true; visible: active
                                                    // рамка по пропорциям стикера, длинная сторона 192, без пустых полей
                                                    readonly property real ratio: (item && item.ratio)
                                                        || (att.modelData.w > 0 && att.modelData.h > 0 ? att.modelData.w / att.modelData.h : 1)
                                                    Layout.preferredWidth: Math.round(ratio >= 1 ? 192 : 192 * ratio)
                                                    Layout.preferredHeight: Math.round(ratio >= 1 ? 192 / ratio : 192)
                                                    Layout.alignment: line.mine ? Qt.AlignRight : Qt.AlignLeft
                                                    Binding { target: bubble; property: "stickerWidth"; value: stickerBox.Layout.preferredWidth; when: att.modelData.sticker === true }
                                                    sourceComponent: StickerMedia {
                                                        url: att.modelData.video || att.modelData.image
                                                        video: att.modelData.video !== ""; gif: att.modelData.gif === true
                                                        TapHandler { onTapped: backend.openPackByFile(att.modelData.id) }
                                                    }
                                                }
                                                Loader {
                                                    active: !!att.modelData.vnote; visible: active
                                                    Layout.preferredWidth: 220; Layout.preferredHeight: 220
                                                    sourceComponent: VNote { url: att.modelData.vnote }
                                                }
                                                Image {
                                                    visible: att.modelData.image !== "" && att.modelData.sticker !== true
                                                    Layout.fillWidth: true; Layout.preferredHeight: 220
                                                    source: att.modelData.sticker === true ? "" : att.modelData.image; fillMode: Image.PreserveAspectFit; sourceSize.width: 900; asynchronous: true
                                                    TapHandler { onTapped: viewer.show_(att.modelData.id) }
                                                }
                                                RowLayout {
                                                    id: track
                                                    visible: att.sound; Layout.fillWidth: true; spacing: 6
                                                    readonly property bool mine: audio.ident === att.modelData.id
                                                    IconBtn {
                                                        filled: true; implicitWidth: 40
                                                        sym: track.mine && audio.playing ? "pause" : "play_arrow"
                                                        onClicked: audio.toggle(att.modelData.id, att.modelData.name)
                                                    }
                                                    ColumnLayout {
                                                        spacing: 2
                                                        Text { Layout.fillWidth: true; Layout.preferredWidth: 0; text: att.modelData.name; textFormat: Text.PlainText; elide: Text.ElideMiddle; color: bubble.fg }
                                                        Slider {
                                                            id: seek
                                                            Layout.fillWidth: true; enabled: track.mine && audio.duration > 0
                                                            implicitHeight: 30
                                                            from: 0; to: track.mine ? Math.max(1, audio.duration) : 1
                                                            onMoved: audio.position = value
                                                            background: Item {
                                                                x: seek.leftPadding
                                                                y: seek.topPadding + (seek.availableHeight - height) / 2
                                                                width: seek.availableWidth
                                                                height: 28
                                                                Row {
                                                                    anchors.centerIn: parent
                                                                    spacing: 3
                                                                    Repeater {
                                                                        model: win.thirtyBars
                                                                        Rectangle {
                                                                            required property int index
                                                                            readonly property real level: 0.22 + Math.abs(Math.sin(index * 12.9898) * Math.cos(index * 0.71)) * 0.78
                                                                            width: Math.max(2, (seek.availableWidth - 3 * (win.thirtyBars - 1)) / win.thirtyBars)
                                                                            height: 5 + level * 19
                                                                            radius: 2
                                                                            y: (parent.height - height) / 2
                                                                            color: track.mine && index / win.thirtyBars <= (audio.duration > 0 ? audio.position / audio.duration : 0)
                                                                                   ? win.primary : win.layer(bubble.fg, 0.28)
                                                                        }
                                                                    }
                                                                }
                                                            }
                                                        }
                                                        Binding { target: seek; property: "value"; value: track.mine ? audio.position : 0; when: !seek.pressed }
                                                        RowLayout {
                                                            Layout.fillWidth: true
                                                            Text { text: track.mine ? audio.time(audio.position) + " / " + audio.time(audio.duration) : audio.wanted === att.modelData.id ? "Загрузка…" : att.modelData.size; color: bubble.fg; opacity: 0.68; font.pixelSize: 11 }
                                                            Item { Layout.fillWidth: true }
                                                            Pill {
                                                                flat: true
                                                                Layout.fillWidth: false; Layout.preferredWidth: 48
                                                                implicitWidth: 48; implicitHeight: 28
                                                                text: track.mine ? audio.speed.toFixed(2).replace(/0+$/, "").replace(/\.$/, "") + "×" : "1×"
                                                                onClicked: if (track.mine) audio.cycleSpeed()
                                                            }
                                                        }
                                                    }
                                                    IconBtn { implicitWidth: 32; sym: "download"; tip: "Скачать"; onClicked: backend.download(att.modelData.id, att.modelData.name) }
                                                }
                                                Pill {
                                                    visible: att.modelData.image === "" && !att.sound && !att.modelData.vnote && att.modelData.sticker !== true; flat: true
                                                    text: "⬇  " + att.modelData.label + " · " + att.modelData.size
                                                    onClicked: backend.download(att.modelData.id, att.modelData.name)
                                                }
                                            }
                                        }
                                        ColumnLayout {
                                            id: poll
                                            readonly property var p: line.modelData.poll
                                            visible: p.id !== undefined; Layout.fillWidth: true
                                            Text { Layout.fillWidth: true; text: poll.p.question || ""; textFormat: Text.PlainText; wrapMode: Text.Wrap; color: bubble.fg; font.pixelSize: 15; font.weight: Font.DemiBold }
                                            Repeater {
                                                model: (poll.p.options || []).length
                                                AbstractButton {
                                                    id: opt
                                                    required property int index
                                                    readonly property var modelData: (poll.p.options || [])[index] || ({ pct: 0, text: "" })
                                                    Layout.fillWidth: true; implicitHeight: Math.max(36, optText.implicitHeight + 14)
                                                    enabled: !poll.p.closed
                                                    onClicked: backend.vote(poll.p.id, modelData.idx)
                                                    background: Rectangle {
                                                        radius: 12; color: win.layer(win.primary, 0.08)
                                                        border.width: opt.modelData.on ? 2 : 0; border.color: win.primary
                                                        Rectangle { width: parent.width * opt.modelData.pct / 100; height: parent.height; radius: 12; color: win.layer(win.primary, 0.18); Behavior on width { NumberAnimation { duration: win.ms(350); easing.type: Easing.OutCubic } } }
                                                    }
                                                    contentItem: RowLayout {
                                                        Text { id: optText; Layout.fillWidth: true; Layout.leftMargin: 8; text: opt.modelData.text; textFormat: Text.PlainText; wrapMode: Text.Wrap; color: bubble.fg }
                                                        Text { Layout.rightMargin: 8; text: opt.modelData.pct + "%"; color: bubble.fg }
                                                    }
                                                }
                                            }
                                            Text { text: (poll.p.closed ? "Опрос завершён · " : "") + (poll.p.anonymous ? "Анонимный · " : "Публичный · ") + "голосов: " + (poll.p.total || 0); color: bubble.fg; opacity: 0.65; font.pixelSize: 12 }
                                            Pill { flat: true; visible: poll.p.canSeeVoters === true && (poll.p.total || 0) > 0; text: "Кто проголосовал"; onClicked: backend.loadPollVoters(poll.p.id) }
                                            Pill { flat: true; visible: poll.p.own === true && !poll.p.closed; text: "Завершить опрос"; onClicked: { const id = poll.p.id; win.ask("Завершить опрос?", "Голосовать после этого будет нельзя.", () => backend.closePoll(id)) } }
                                        }
                                        TextEdit {
                                            Layout.fillWidth: true; visible: line.modelData.text !== ""
                                            readOnly: true; selectByMouse: true; textFormat: TextEdit.RichText; wrapMode: TextEdit.Wrap
                                            text: (line.modelData.html || "").replace(/<a /g, '<a style="color:' + win.primary + '" ')
                                            font.pixelSize: cfg.textSize; color: bubble.fg
                                            onLinkActivated: href => win.followLink(href)
                                            HoverHandler { cursorShape: parent.hoveredLink !== "" ? Qt.PointingHandCursor : Qt.IBeamCursor }
                                        }
                                        ColumnLayout {
                                            Layout.fillWidth: true; spacing: 4
                                            visible: !!(line.modelData.markup && line.modelData.markup.inline_keyboard && line.modelData.markup.inline_keyboard.length)
                                            Repeater {
                                                model: (line.modelData.markup && line.modelData.markup.inline_keyboard) || []
                                                RowLayout {
                                                    required property var modelData
                                                    Layout.fillWidth: true; spacing: 4
                                                    Repeater {
                                                        model: modelData
                                                        AbstractButton {
                                                            required property var modelData
                                                            Layout.fillWidth: true; implicitHeight: 34; hoverEnabled: true
                                                            background: Rectangle { radius: 10; color: win.layer(win.primary, parent.hovered ? 0.22 : 0.14); border.width: 1; border.color: win.outlineVar }
                                                            contentItem: Text { text: modelData.text || ""; textFormat: Text.PlainText; elide: Text.ElideRight; color: bubble.fg; font.pixelSize: 13; font.weight: Font.Medium; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter }
                                                            onClicked: {
                                                                if (modelData.web_app && modelData.web_app.url) win.askWebApp(backend.peer.o.id || parseInt(backend.peer.key.slice(2)), backend.peer.name, backend.peer.o.username || "", modelData.web_app.url)
                                                                else if (modelData.callback_data) backend.botCallback(line.modelData.id, modelData.callback_data)
                                                                else if (modelData.url) win.followLink(modelData.url)
                                                            }
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                        Flow {
                                            Layout.fillWidth: true; spacing: 4; visible: line.modelData.rx.length > 0
                                            Repeater {
                                                model: line.modelData.rx.length
                                                AbstractButton {
                                                    id: chip
                                                    required property int index
                                                    readonly property var modelData: line.modelData.rx[index] || ({ e: "", n: 0 })
                                                    NumberAnimation on scale { from: 0.4; to: 1; duration: win.ms(260); easing.type: Easing.OutBack }
                                                    padding: 5; leftPadding: 9; rightPadding: 9
                                                    onClicked: backend.react(line.modelData.id, modelData.e)
                                                    background: Rectangle { radius: height / 2; color: win.layer(win.primary, chip.modelData.me ? 0.3 : 0.1) }
                                                    contentItem: Text { text: chip.modelData.e + " " + chip.modelData.n; textFormat: Text.PlainText; color: bubble.fg; font.pixelSize: 13 }
                                                }
                                            }
                                        }
                                        Text { id: meta; Layout.alignment: Qt.AlignRight; Layout.rightMargin: bubble.bare ? 8 : 0; text: line.modelData.time; color: bubble.bare ? "white" : bubble.fg; opacity: bubble.bare ? 1 : 0.6; font.pixelSize: 11
                                            Rectangle { z: -1; visible: bubble.bare; x: -8; y: -2; width: parent.width + 16; height: parent.height + 4; radius: height / 2; color: "#6b000000" } }
                                    }
                                }
                            }
                        }
                    }
                    Rectangle {
                        anchors.centerIn: parent
                        visible: backend.peer.botNeedsStart === true && history.count === 0
                        width: Math.min(360, parent.width - 32); height: botStartCol.implicitHeight + 40
                        radius: 24; color: win.low; border.color: win.outlineVar
                        ColumnLayout {
                            id: botStartCol; anchors { fill: parent; margins: 20 }
                            spacing: 10
                            Avatar { Layout.alignment: Qt.AlignHCenter; size: 68; name: backend.peer.name; source: backend.peer.avatar }
                            Text { Layout.alignment: Qt.AlignHCenter; text: backend.peer.name; color: win.ink; font.pixelSize: 19; font.weight: Font.Medium }
                            Text { Layout.alignment: Qt.AlignHCenter; text: "Что умеет этот бот?"; color: win.primary; font.pixelSize: 13; font.weight: Font.DemiBold }
                            Text {
                                Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap; color: win.variant; font.pixelSize: 14
                                text: backend.peer.botDesc || "Нажмите START, чтобы запустить бота и начать переписку."
                            }
                        }
                    }
                    Rectangle {
                        anchors.centerIn: parent; visible: backend.peer.key === ""
                        width: hint.implicitWidth + 48; height: 44; radius: 22; color: win.secondaryBox
                        Text { id: hint; anchors.centerIn: parent; text: "👋 Выбери, кому написать"; color: win.secondaryInk; font.weight: Font.Medium }
                    }
                }

                // превью вставленных картинок
                Row {
                    Layout.leftMargin: 20; spacing: 8; visible: (backend.peer.thumbs || []).length > 0
                    Repeater {
                        model: backend.peer.thumbs || []
                        Image {
                            required property string modelData
                            width: 72; height: 72; source: modelData; fillMode: Image.PreserveAspectCrop; sourceSize.width: 160
                            NumberAnimation on scale { from: 0.5; to: 1; duration: win.ms(260); easing.type: Easing.OutBack }
                        }
                    }
                }

                RowLayout {
                    visible: win.editing !== null; Layout.fillWidth: true; Layout.leftMargin: 20; Layout.rightMargin: 8
                    Text { Layout.fillWidth: true; text: "✎ Изменение: " + (win.editing ? win.editing.text.replace(/\n/g, " ") : ""); textFormat: Text.PlainText; elide: Text.ElideRight; color: win.primary }
                    IconBtn { sym: win.ic.close; tip: "Отменить изменение"; onClicked: win.stopEdit() }
                }
                // ответ и выбранные файлы
                Repeater {
                    model: [backend.peer.reply || "", (backend.peer.files || []).join(", ")]
                    RowLayout {
                        id: strip
                        required property string modelData
                        required property int index
                        visible: modelData !== ""; Layout.fillWidth: true; Layout.leftMargin: 20; Layout.rightMargin: 8
                        Text { Layout.fillWidth: true; text: (strip.index ? "📎 " : "↩ ") + strip.modelData; textFormat: Text.PlainText; elide: Text.ElideRight; color: win.variant }
                        IconBtn { sym: win.ic.close; tip: "Убрать"; onClicked: strip.index ? backend.clearFiles() : backend.reply(-1) }
                    }
                }
                RowLayout {
                    visible: win.selected.length > 0
                    Layout.fillWidth: true; Layout.margins: 10; Layout.leftMargin: 20; spacing: 4
                    Text { Layout.fillWidth: true; text: "Выбрано: " + win.selected.length; color: win.ink; font.weight: Font.Medium; elide: Text.ElideRight }
                    IconBtn {
                        sym: "content_copy"; tip: "Копировать"
                        onClicked: { const t = win.picked().map(m => m.text).filter(Boolean).join("\n\n"); if (t) backend.copy(t); win.selected = [] }
                    }
                    IconBtn { sym: "forward"; tip: "Переслать"; onClicked: forwardSheet.open() }
                    IconBtn {
                        sym: "delete"; tip: "Удалить"; tint: win.error
                        enabled: win.picked().every(m => m.canDelete); opacity: enabled ? 1 : 0.35
                        onClicked: {
                            const ids = win.selected.slice()
                            win.ask("Удалить выбранные сообщения?", "Это действие нельзя отменить.", () => { ids.forEach(i => backend.deleteMessage(i)); win.selected = [] })
                        }
                    }
                    IconBtn { sym: win.ic.close; tip: "Отмена"; onClicked: win.selected = [] }
                }
                Item {
                    Layout.fillWidth: true; visible: backend.peer.key !== "" && win.selected.length === 0
                    implicitHeight: composer.visible ? composer.implicitHeight + 20 : 68
                    Rectangle {
                        visible: recorder.active; z: 5; radius: 24; color: win.high
                        anchors { left: composer.left; right: composer.right; rightMargin: 52; top: composer.top; bottom: composer.bottom }
                        MouseArea { anchors.fill: parent }
                        RowLayout {
                            anchors { fill: parent; leftMargin: 8; rightMargin: 8 }
                            IconBtn { sym: "delete"; tip: "Отменить запись"; enabled: !recorder.busy; onClicked: recorder.stop(false) }
                            Rectangle { implicitWidth: 10; implicitHeight: 10; radius: 5; color: win.error; opacity: recorder.paused ? 0.4 : 1 }
                            Text { text: win.recTime(recorder.ms); color: win.ink; font.weight: Font.DemiBold }
                            Text {
                                Layout.fillWidth: true; elide: Text.ElideRight; color: win.variant
                                text: recorder.busy ? "Отправка…" : win.recLocked ? (recorder.video ? "Кружок (до 1:00)" : "Идёт запись") : "← отмена · ↑ закрепить"
                            }
                            IconBtn { visible: win.recLocked && !recorder.busy; sym: recorder.paused ? "mic" : "pause"; tip: recorder.paused ? "Продолжить" : "Пауза"; onClicked: recorder.togglePause() }
                        }
                    }
                    RowLayout { id: composer; anchors.centerIn: parent; width: Math.min(760, parent.width - 16); spacing: 4
                        visible: backend.peer.canSend === true
                        function submit() {
                            const text = input.text
                            if (win.editing) {
                                if (text.trim() === win.editing.text.trim()) win.stopEdit()
                                else backend.editMessage(win.editing.id, text)
                            } else if (backend.send(text)) input.clear()
                        }
                        AbstractButton {
                            visible: (backend.peer.webappUrl || "") !== ""
                            Layout.alignment: Qt.AlignBottom; Layout.bottomMargin: 6
                            implicitHeight: 36; leftPadding: 12; rightPadding: 14; hoverEnabled: true
                            onClicked: win.askWebApp(backend.peer.o.id || parseInt(backend.peer.key.slice(2)), backend.peer.name, backend.peer.o.username || "", backend.peer.webappUrl)
                            background: Rectangle { radius: 18; color: win.secondaryBox }
                            contentItem: RowLayout { spacing: 5; Icon { sym: "web_asset"; size: 18; tint: win.secondaryInk } Text { text: backend.peer.webappTitle || "Open"; color: win.secondaryInk; font.pixelSize: 13; font.weight: Font.DemiBold } }
                        }
                        IconBtn { Layout.alignment: Qt.AlignBottom; Layout.bottomMargin: 4; sym: win.ic.attach; tip: "Прикрепить файл"; onClicked: picker.open() }
                        IconBtn { Layout.alignment: Qt.AlignBottom; Layout.bottomMargin: 4; sym: win.ic.poll; tip: "Опрос"; onClicked: pollSheet.start() }
                        ScrollView {
                            Layout.fillWidth: true
                            Layout.preferredHeight: Math.max(48, Math.min(140, input.implicitHeight))
                            TextArea {
                                id: input
                                leftPadding: 20; rightPadding: 20; topPadding: 14; bottomPadding: 14
                                wrapMode: TextEdit.Wrap; textFormat: TextEdit.PlainText
                                font.pixelSize: 15; color: win.ink
                                placeholderText: backend.peer.type === "channel" ? "Написать пост…" : "Сообщение"
                                placeholderTextColor: win.variant
                                background: Rectangle { radius: 24; color: input.activeFocus ? win.highest : win.high }
                                onTextChanged: if (activeFocus && text !== "") backend.userTyped()
                                Keys.onPressed: event => {
                                    if (event.key === Qt.Key_Up && !(event.modifiers & Qt.ControlModifier) && input.text === "" && !win.editing) {
                                        const own = backend.messages.filter(m => m.canEdit && m.mine && m.text !== "")
                                        if (own.length) { win.startEdit(own[own.length - 1]); event.accepted = true; return }
                                    }
                                    // 0x41C/0x43C: клавиша V (М/м) в русской раскладке; VK_V (0x56) на Windows
                                    const isV = event.key === Qt.Key_V || event.key === 0x41C || event.key === 0x43C
                                                || (Qt.platform.os === "windows" && event.nativeVirtualKey === 0x56)
                                    const paste = event.matches(StandardKey.Paste)
                                                  || ((event.modifiers & Qt.ControlModifier) && !(event.modifiers & Qt.AltModifier) && isV)
                                    if (paste) {
                                        if (backend.pasteFiles()) event.accepted = true
                                        else if (!event.matches(StandardKey.Paste)) { input.paste(); event.accepted = true }
                                    } else if ((event.key === Qt.Key_Return || event.key === Qt.Key_Enter) && (cfg.ctrlSend ? (event.modifiers & Qt.ControlModifier) : !(event.modifiers & Qt.ShiftModifier))) {
                                        composer.submit(); event.accepted = true
                                    }
                                }
                            }
                        }
                        IconBtn {
                            id: emoBtn
                            Layout.alignment: Qt.AlignBottom; Layout.bottomMargin: 4; tip: "Эмодзи и стикеры"
                            sym: "mood"
                            onClicked: emoPop.opened ? emoPop.close() : emoPop.open()
                            EmojiPanel { id: emoPop }
                        }
                        RecButton {
                            id: micBtn
                            Layout.alignment: Qt.AlignBottom
                            visible: recorder.active || (!win.editing && input.text.trim() === "" && (backend.peer.files || []).length === 0)
                        }
                        IconBtn {
                            visible: !micBtn.visible
                            Layout.alignment: Qt.AlignBottom; filled: true; sym: win.ic.send; tip: "Отправить"
                            enabled: win.editing !== null || backend.peer.sending !== true && (input.text.trim() !== "" || (backend.peer.files || []).length > 0)
                            onClicked: composer.submit()
                        }
                    }
                    Pill {
                        anchors.centerIn: parent; width: Math.min(360, parent.width - 32)
                        visible: backend.peer.showJoin === true && backend.peer.botNeedsStart !== true; text: backend.peer.joinText || ""; onClicked: backend.join()
                    }
                    Pill {
                        anchors.centerIn: parent; width: Math.min(360, parent.width - 32)
                        visible: backend.peer.botNeedsStart === true; text: "START"; onClicked: backend.startBot()
                    }
                }
            }
        }
    }

    DropArea {
        anchors.fill: parent
        enabled: backend.page === "main" && backend.peer.canSend === true
        onEntered: drag => drag.accepted = drag.hasUrls
        onDropped: drop => { backend.attach(drop.urls.map(u => u.toString()).filter(u => u.startsWith("file:"))); drop.accept() }
        Rectangle {
            anchors { fill: parent; margins: 12 }
            radius: 28; color: win.layer(win.primary, 0.12); border.width: 2; border.color: win.primary
            opacity: parent.containsDrag ? 1 : 0; visible: opacity > 0
            Behavior on opacity { NumberAnimation { duration: win.ms(150) } }
            Text { anchors.centerIn: parent; text: "Отпусти, чтобы прикрепить"; color: win.primary; font.pixelSize: 20 }
        }
    }

    // ---------- окна ----------
    Window {
        id: viewer
        property var photos: []
        property int at: 0
        property real zoom: 1
        property int angle: 0
        property real panX: 0
        property real panY: 0
        property bool sized: false
        readonly property var photo: photos[at] || ({ id: "", name: "", image: "" })
        readonly property bool big: visibility === Window.Maximized
        readonly property bool turned: angle % 180 !== 0
        transientParent: null
        flags: Qt.Window | Qt.FramelessWindowHint
        color: "transparent"
        title: "Просмотр фото"
        width: 720; height: 560; minimumWidth: 420; minimumHeight: 300

        function show_(id) {
            let list = []
            for (const m of backend.messages) for (const f of m.files) if (f.image && !f.sticker) list.push(f)
            let i = list.findIndex(f => f.id === id)
            if (i < 0) {
                const s = store.items.find(f => f.id === id)
                if (!s) return
                list = [{ id: id, name: s.name, image: s.thumb }]; i = 0
            }
            if (!visible) sized = false
            photos = list; at = i; reset()
            big ? showMaximized() : showNormal(); raise(); requestActivate()
            Qt.callLater(fit)
        }
        function reset() { zoom = 1; angle = 0; panX = 0; panY = 0 }
        function step(d) { if (photos.length > 1) { at = (at + d + photos.length) % photos.length; reset() } }
        function setZoom(z) { zoom = Math.max(1, Math.min(8, z)); if (zoom === 1) { panX = 0; panY = 0 } }
        // только при открытии подбираем размер окна под пропорции фото
        function fit() {
            if (sized || big || !screen || pic.status !== Image.Ready) return
            sized = true
            const k = Math.min(1, screen.width * 0.75 / pic.implicitWidth, (screen.height * 0.75 - 96) / pic.implicitHeight)
            width = Math.max(minimumWidth, pic.implicitWidth * k + 16); height = Math.max(minimumHeight, pic.implicitHeight * k + 96)
        }

        Shortcut { sequence: "Escape"; onActivated: viewer.close() }
        Shortcut { sequence: "Left"; onActivated: viewer.step(-1) }
        Shortcut { sequence: "Right"; onActivated: viewer.step(1) }

        Rectangle {
            anchors.fill: parent; radius: viewer.big ? 0 : 18
            color: Qt.alpha(win.high, 0.86); border.width: viewer.big ? 0 : 1; border.color: win.outlineVar
        }
        Item {
            id: bar
            width: parent.width; height: 38
            DragHandler { target: null; onActiveChanged: if (active) viewer.startSystemMove() }
            Text {
                anchors { left: parent.left; leftMargin: 16; right: winButtons.left; verticalCenter: parent.verticalCenter }
                text: viewer.photo.name + (viewer.photos.length > 1 ? "  " + (viewer.at + 1) + " из " + viewer.photos.length : "")
                textFormat: Text.PlainText; elide: Text.ElideMiddle; color: win.ink; font.pixelSize: 13
            }
            Row {
                id: winButtons
                anchors { right: parent.right; rightMargin: 8; verticalCenter: parent.verticalCenter }
                IconBtn { implicitWidth: 30; sym: "remove"; tip: "Свернуть"; onClicked: viewer.showMinimized() }
                IconBtn { implicitWidth: 30; sym: "crop_square"; tip: "Развернуть"; onClicked: viewer.big ? viewer.showNormal() : viewer.showMaximized() }
                IconBtn { implicitWidth: 30; sym: win.ic.close; tip: "Закрыть"; onClicked: viewer.close() }
            }
        }
        Item {
            id: area
            anchors { left: parent.left; right: parent.right; top: bar.bottom; bottom: tools.top; margins: 8 }
            clip: true
            Image {
                id: pic
                width: viewer.turned ? area.height : area.width
                height: viewer.turned ? area.width : area.height
                x: (area.width - width) / 2 + viewer.panX
                y: (area.height - height) / 2 + viewer.panY
                rotation: viewer.angle; scale: viewer.zoom
                source: viewer.photo.image; fillMode: Image.PreserveAspectFit; asynchronous: true
                onStatusChanged: viewer.fit()
            }
            Text { anchors.centerIn: parent; visible: pic.status !== Image.Ready; text: pic.status === Image.Error ? "Не удалось открыть фото" : "Загрузка…"; color: win.ink }
            MouseArea {
                property point last
                anchors.fill: parent
                onPressed: mouse => last = Qt.point(mouse.x, mouse.y)
                onPositionChanged: mouse => {
                    if (viewer.zoom > 1) { viewer.panX += mouse.x - last.x; viewer.panY += mouse.y - last.y; last = Qt.point(mouse.x, mouse.y) }
                }
                onDoubleClicked: viewer.setZoom(viewer.zoom > 1 ? 1 : 2)
                onWheel: wheel => viewer.setZoom(viewer.zoom * (wheel.angleDelta.y > 0 ? 1.2 : 1 / 1.2))
            }
        }
        Row {
            id: tools
            anchors { horizontalCenter: parent.horizontalCenter; bottom: parent.bottom; bottomMargin: 6 }
            spacing: 2
            IconBtn { enabled: viewer.photos.length > 1; opacity: enabled ? 1 : 0.35; sym: win.ic.back; tip: "Предыдущее"; onClicked: viewer.step(-1) }
            IconBtn { sym: "remove"; tip: "Уменьшить"; onClicked: viewer.setZoom(viewer.zoom / 1.25) }
            Text { width: 48; anchors.verticalCenter: parent.verticalCenter; horizontalAlignment: Text.AlignHCenter; color: win.ink; text: Math.round(viewer.zoom * 100) + "%" }
            IconBtn { sym: win.ic.add; tip: "Увеличить"; onClicked: viewer.setZoom(viewer.zoom * 1.25) }
            IconBtn { sym: "fit_screen"; tip: "По размеру окна"; onClicked: viewer.reset() }
            IconBtn { sym: "rotate_left"; tip: "Повернуть"; onClicked: { viewer.angle = (viewer.angle + 270) % 360; viewer.panX = 0; viewer.panY = 0 } }
            IconBtn { sym: "download"; tip: "Скачать"; onClicked: backend.download(viewer.photo.id, viewer.photo.name) }
            IconBtn { enabled: viewer.photos.length > 1; opacity: enabled ? 1 : 0.35; sym: "arrow_forward"; tip: "Следующее"; onClicked: viewer.step(1) }
        }
        Repeater {
            model: [Qt.LeftEdge, Qt.RightEdge, Qt.BottomEdge, Qt.BottomEdge | Qt.LeftEdge, Qt.BottomEdge | Qt.RightEdge]
            MouseArea {
                required property int modelData
                readonly property bool l: modelData & Qt.LeftEdge
                readonly property bool r: modelData & Qt.RightEdge
                readonly property bool b: modelData & Qt.BottomEdge
                readonly property bool corner: b && (l || r)
                z: corner ? 2 : 1; visible: !viewer.big
                width: corner ? 14 : b ? viewer.width : 6
                height: corner ? 14 : b ? 6 : viewer.height
                x: r ? viewer.width - width : 0
                y: b ? viewer.height - height : 0
                cursorShape: corner ? (r ? Qt.SizeFDiagCursor : Qt.SizeBDiagCursor) : b ? Qt.SizeVerCursor : Qt.SizeHorCursor
                onPressed: viewer.startSystemResize(modelData)
            }
        }
    }

    MediaPlayer {
        id: audio
        property string ident: ""
        property string wanted: ""
        property string chatKey: ""
        property string label: ""
        property real speed: cfg.audioRate
        property int repeatMode: cfg.audioRepeat // 0 — выкл., 1 — весь список, 2 — один трек
        property var queue: []
        property int queueIndex: -1
        readonly property bool playing: playbackState === MediaPlayer.PlayingState
        audioOutput: AudioOutput { id: audioOut; device: devices.speaker; volume: cfg.audioVolume; muted: cfg.audioMuted }
        onSourceChanged: playbackRate = speed

        function audioQueue() {
            const list = []
            for (const message of backend.messages) {
                for (const file of (message.files || [])) {
                    if (/^(Аудио|Голосовое)$/.test(file.label) || /\.(mp3|m4a|ogg|oga|opus|flac|wav|aac|wma)$/i.test(file.name)) list.push(file)
                }
            }
            return list
        }
        function close() {
            stop()
            ident = ""; wanted = ""; chatKey = ""; label = ""; source = ""
            queue = []; queueIndex = -1; position = 0
        }
        function cycleSpeed() {
            const rates = [1, 1.5, 2, 0.75]
            let i = rates.indexOf(speed)
            speed = rates[(i + 1) % rates.length]
            playbackRate = speed
            cfg.audioRate = speed
        }
        function loadIndex(index) {
            if (index < 0 || index >= queue.length) return false
            queueIndex = index
            const file = queue[index]
            stop(); ident = ""; wanted = file.id; label = file.performer ? file.performer + " — " + (file.title || file.name) : (file.title || file.name)
            chatKey = backend.peer.key
            store.load(file.id, file.name, backend.peer.name)
            return true
        }
        function toggle(id, name) {
            if (ident === id) {
                if (playing) pause()
                else if (mediaStatus === MediaPlayer.EndOfMedia) { position = 0; play() }
                else play()
                return
            }
            const list = audioQueue()
            const index = list.findIndex(file => file.id === id)
            queue = list
            if (index >= 0) loadIndex(index)
            else { queue = [{id: id, name: name, label: "Аудио"}]; loadIndex(0) }
        }
        function previous() {
            if (position > 3000) { position = 0; return }
            let n = queueIndex - 1
            if (n < 0) { if (repeatMode !== 1 || queue.length < 1) return; n = queue.length - 1 }
            loadIndex(n)
        }
        function next() {
            let n = queueIndex + 1
            if (n >= queue.length) { if (repeatMode !== 1 || queue.length < 1) { pause(); position = 0; return }; n = 0 }
            loadIndex(n)
        }
        function time(ms) {
            const s = Math.floor(Math.max(0, ms) / 1000)
            const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), sec = s % 60
            return h ? h + ":" + String(m).padStart(2, "0") + ":" + String(sec).padStart(2, "0") : m + ":" + String(sec).padStart(2, "0")
        }
        onMediaStatusChanged: {
            if (mediaStatus !== MediaPlayer.EndOfMedia) return
            if (repeatMode === 2) { position = 0; play(); return }
            next()
        }
        onErrorOccurred: (error, text) => {
            snack.show("Не удалось воспроизвести: " + text)
            ident = ""; wanted = ""
        }
    }
    Connections {
        target: store
        function onReady(id, url) {
            if (id !== audio.wanted || audio.chatKey !== backend.peer.key) return
            audio.wanted = ""
            if (url === "") return snack.show("Не удалось скачать аудио")
            audio.ident = id
            audio.source = url
            audio.playbackRate = audio.speed
            audio.play()
        }
    }
    Connections {
        target: backend
        function onPeerChanged() {
            if (audio.chatKey !== "" && audio.chatKey !== backend.peer.key) audio.close()
        }
    }

    FileDialog {
        id: picker
        title: "Выберите файлы"; fileMode: FileDialog.OpenFiles
        onAccepted: backend.attach(selectedFiles.map(u => u.toString()))
    }

    component Choice: Flow {
        id: ch
        property var options
        property var value
        signal picked(var v)
        Layout.fillWidth: true; spacing: 4
        Repeater {
            model: ch.options
            Pill { required property var modelData; width: implicitContentWidth + 32; text: modelData[1]; flat: ch.value !== modelData[0]; onClicked: ch.picked(modelData[0]) }
        }
    }
    component Card: Rectangle {
        default property alias body: cardBody.data
        Layout.fillWidth: true; implicitHeight: cardBody.implicitHeight + 24; radius: 16; color: win.high
        ColumnLayout { id: cardBody; x: 12; y: 12; width: parent.width - 24; spacing: 8 }
    }
    component Limit: ColumnLayout {
        id: lim
        property string label
        property var steps
        property var names
        property int value
        signal picked(int v)
        readonly property int at: Math.max(0, steps.indexOf(value))
        Layout.fillWidth: true; spacing: 0
        RowLayout {
            Text { Layout.fillWidth: true; text: lim.label; color: win.ink }
            Text { text: lim.names[Math.round(sl.value)]; color: win.primary }
        }
        Slider {
            id: sl
            Layout.fillWidth: true; from: 0; to: lim.steps.length - 1; stepSize: 1; snapMode: Slider.SnapAlways; value: lim.at
            // применяем после отпускания: уменьшение лимита удаляет файлы
            onPressedChanged: if (!pressed) lim.picked(lim.steps[Math.round(value)])
            onMoved: if (!pressed) lim.picked(lim.steps[Math.round(value)])
        }
    }
    component Head: Text { Layout.topMargin: 8; color: win.primary; font.pixelSize: 13; font.weight: Font.Medium }

    FileDialog { id: wallPicker; nameFilters: ["Картинки (*.png *.jpg *.jpeg *.webp)"]; onAccepted: { cfg.wallImage = selectedFile.toString(); cfg.wall = 0 } }
    FileDialog { id: avaPicker; nameFilters: ["Картинки (*.png *.jpg *.jpeg *.webp)"]; onAccepted: backend.setAvatar(selectedFile.toString()) }

    Sheet {
        id: settings
        property string section: "main"
        property var priv: ({})
        property var sess: ({})
        z: 50
        Overlay.modal: Rectangle { color: settings.section === "about" ? "transparent" : "#52000000" }
        readonly property var names: ({ main: "Настройки", about: "", notify: "Уведомления", privacy: "Конфиденциальность", sessions: "Устройства", chat: "Настройки чатов", folders: "Папки с чатами", storage: "Хранилище", devices: "Динамики и камера" })
        title: names[section]
        onAboutToShow: section = "main"

        function go(s) {
            section = s
            if (s === "about") splash.loadAboutCat()
            if (s === "privacy") backend.call("GET", "privacy", "")
            if (s === "sessions") { sess = ({}); backend.call("GET", "sessions", "") }
        }
        function setPriv(key, v) {
            const p = { seen: priv.seen || "everybody", phone: priv.phone || "nobody", calls: priv.calls || "everybody" }
            p[key] = v
            backend.call("PUT", "privacy", JSON.stringify(p))
        }
        function saveFolders(list) { backend.call("PUT", "folders", JSON.stringify({ folders: list })) }

        Connections {
            target: backend
            function onApiDone(tag, json) {
                const data = JSON.parse(json)
                if (tag === "GET privacy" || tag === "PUT privacy") settings.priv = data
                else if (tag === "GET sessions") settings.sess = data
                else if (tag.indexOf("sessions") > 0) backend.call("GET", "sessions", "")
            }
        }

        Row_ { visible: settings.section !== "main"; sym: win.ic.back; text: "Назад"; onClicked: settings.section = "main" }

        ColumnLayout {
            visible: settings.section === "about"
            spacing: 8
            Item {
                Layout.alignment: Qt.AlignHCenter; Layout.topMargin: 4
                implicitWidth: 88; implicitHeight: 88
                Morph { anchors.fill: parent; running: settings.opened && settings.section === "about" }
                Icon { anchors.centerIn: parent; sym: "send"; size: 32; filled: true; tint: win.primaryText }
            }
            Text {
                Layout.alignment: Qt.AlignHCenter; Layout.topMargin: 4
                text: "MatSenger Desktop v" + splash.version
                color: win.ink; font.pixelSize: 22; font.weight: Font.Bold
            }
            Text {
                Layout.fillWidth: true; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap
                text: "Настольный клиент для MatSenger\n(PySide6, Material Design 3)."
                color: win.variant; font.pixelSize: 13
            }
            Divider { Layout.topMargin: 8 }
            Head { text: "Категории" }
            Row_ { sym: win.ic.person; text: "Мой аккаунт"; onClicked: { settings.close(); backend.showProfile(true) } }
            Row_ { sym: win.ic.campaign; text: "Уведомления и звуки"; onClicked: settings.go("notify") }
            Row_ { sym: win.ic.done; text: "Конфиденциальность"; onClicked: settings.go("privacy") }
            Row_ { sym: win.ic.video; text: "Устройства"; onClicked: settings.go("sessions") }
            Row_ { sym: win.ic.chat; text: "Настройки чатов"; onClicked: settings.go("chat") }
            Row_ { sym: win.ic.bookmark; text: "Папки с чатами"; onClicked: settings.go("folders") }
            Row_ { sym: "speaker"; text: "Динамики и камера"; onClicked: settings.go("devices") }
            Row_ { sym: win.ic.attach; text: "Хранилище"; onClicked: settings.go("storage") }
            Row_ { sym: "toll"; text: "Pixels"; onClicked: { settings.close(); pixelsSheet.start() } }
            Divider { Layout.topMargin: 6 }
            Head { text: "Ссылки" }
            Repeater {
                model: [
                    ["campaign", "Канал", "@MatSenger", "in:@matsenger"],
                    ["forum", "Чат", "@MatSengerChat", "in:@matsengerchat"],
                    ["menu_book", "Документация", "m.quadlegacy.cyou/auth/docs", "ext:https://m.quadlegacy.cyou/auth/docs"],
                    ["favorite", "Тилькайо", "@latni", "ext:" + splash.aboutAuthorUrl]
                ]
                AbstractButton {
                    id: lr
                    required property var modelData
                    Layout.fillWidth: true; implicitHeight: 46; hoverEnabled: true
                    background: Rectangle { radius: 14; color: win.layer(win.ink, lr.hovered || lr.visualFocus ? 0.08 : 0) }
                    onClicked: {
                        const target = modelData[3]
                        if (target.startsWith("in:")) { settings.close(); win.followLink(target.slice(3)) }
                        else Qt.openUrlExternally(target.slice(4))
                    }
                    contentItem: RowLayout {
                        spacing: 14
                        Icon { Layout.leftMargin: 12; sym: lr.modelData[0]; size: 22; tint: win.variant }
                        Text { Layout.fillWidth: true; text: lr.modelData[1]; color: win.ink; font.pixelSize: 14; font.weight: Font.Medium }
                        Text { Layout.rightMargin: 12; text: lr.modelData[2]; color: win.primary; font.pixelSize: 13; font.weight: Font.Medium; elide: Text.ElideMiddle }
                    }
                }
            }
        }

        ColumnLayout {
            visible: settings.section === "main"; spacing: 4
            Avatar { Layout.alignment: Qt.AlignHCenter; size: 80; name: backend.my.name; source: backend.my.avatar }
            Text { Layout.fillWidth: true; Layout.preferredWidth: 0; horizontalAlignment: Text.AlignHCenter; elide: Text.ElideRight; text: backend.my.name; textFormat: Text.PlainText; color: win.ink; font.pixelSize: 20 }
            Text { Layout.alignment: Qt.AlignHCenter; text: backend.my.phone; color: win.variant }
            Pill { flat: true; text: "Сменить фото"; onClicked: avaPicker.open() }
            Row_ { sym: "desktop_windows"; text: "MatSenger Desktop"; onClicked: settings.go("about") }
            Divider {}
            Row_ { sym: win.ic.person; text: "Мой аккаунт"; onClicked: { settings.close(); backend.showProfile(true) } }
            Row_ { sym: win.ic.campaign; text: "Уведомления и звуки"; onClicked: settings.go("notify") }
            Row_ { sym: win.ic.done; text: "Конфиденциальность"; onClicked: settings.go("privacy") }
            Row_ { sym: win.ic.video; text: "Устройства"; onClicked: settings.go("sessions") }
            Row_ { sym: win.ic.chat; text: "Настройки чатов"; onClicked: settings.go("chat") }
            Row_ { sym: win.ic.bookmark; text: "Папки с чатами"; onClicked: settings.go("folders") }
            Row_ { sym: "speaker"; text: "Динамики и камера"; onClicked: settings.go("devices") }
            Row_ { sym: win.ic.attach; text: "Хранилище"; onClicked: settings.go("storage") }
            Row_ { sym: "toll"; text: "Pixels"; onClicked: { settings.close(); pixelsSheet.start() } }
            Row_ { sym: win.ic.logout; text: "Выйти"; danger: true; onClicked: win.ask("Выйти из аккаунта?", "Для входа снова понадобится код.", () => backend.logout()) }
        }

        ColumnLayout {
            visible: settings.section === "notify"
            Check { text: "Уведомления на рабочем столе"; checked: backend.notifications; onToggled: backend.notifications = checked }
            Repeater {
                model: [["name", "Показывать имя"], ["text", "Показывать текст"], ["user", "Личные чаты"], ["group", "Группы"], ["channel", "Каналы"]]
                Check { required property var modelData; text: modelData[1]; checked: backend.flag(modelData[0]); onToggled: backend.setFlag(modelData[0], checked) }
            }
        }

        ColumnLayout {
            visible: settings.section === "privacy"
            Head { text: "Номер телефона" }
            Choice { options: [["everybody", "Все"], ["nobody", "Никто"]]; value: settings.priv.phone; onPicked: v => settings.setPriv("phone", v) }
            Head { text: "Время захода и онлайн" }
            Choice { options: [["everybody", "Все"], ["recent", "Был(а) недавно"], ["long_ago", "Очень давно"]]; value: settings.priv.seen; onPicked: v => settings.setPriv("seen", v) }
            Head { text: "Звонки" }
            Choice { options: [["everybody", "Все"], ["nobody", "Никто"]]; value: settings.priv.calls; onPicked: v => settings.setPriv("calls", v) }
        }

        ColumnLayout {
            visible: settings.section === "sessions"
            Head { text: "Это устройство" }
            Text { Layout.fillWidth: true; textFormat: Text.PlainText; wrapMode: Text.Wrap; color: win.ink
                   text: settings.sess.current ? [settings.sess.current.device_name, settings.sess.current.app_name, settings.sess.current.location].filter(Boolean).join("\n") : "Загрузка…" }
            Head { text: "Другие сеансы (нажмите, чтобы завершить)" }
            Repeater {
                model: settings.sess.others || []
                Row_ {
                    required property var modelData
                    sym: win.ic.close; text: [modelData.device_name, modelData.app_name, modelData.location].filter(Boolean).join(", ")
                    onClicked: { const key = modelData.token_key; win.ask("Завершить сеанс?", text, () => backend.call("DELETE", "sessions/" + key, "")) }
                }
            }
            Pill { flat: true; text: "Завершить все остальные"; onClicked: win.ask("Завершить все остальные сеансы?", "Вы выйдете со всех других устройств.", () => backend.call("DELETE", "sessions/other", "")) }
            Head { text: "Завершать неактивные через (месяцев)" }
            Choice { options: [[1, "1"], [3, "3"], [6, "6"], [12, "12"]]; value: settings.sess.ttl_months; onPicked: v => backend.call("PUT", "sessions/ttl", JSON.stringify({ months: v })) }
        }

        ColumnLayout {
            visible: settings.section === "chat"
            Head { text: "Тема" }
            Choice { options: [[0, "Системная"], [1, "Светлая"], [2, "Тёмная"]]; value: cfg.mode; onPicked: v => cfg.mode = v }
            Head { text: "Цвет" }
            Choice { options: [[0, "Лаванда"], [1, "Океан"], [2, "Изумруд"], [3, "Янтарь"], [4, "Терракота"], [5, "Бирюза"]]; value: cfg.palette; onPicked: v => cfg.palette = v }
            Head { text: "Размер текста: " + cfg.textSize }
            Slider { Layout.fillWidth: true; from: 12; to: 20; stepSize: 1; value: cfg.textSize; onMoved: cfg.textSize = value }
            Head { text: "Скругление пузырей: " + cfg.radius }
            Slider { Layout.fillWidth: true; from: 4; to: 28; stepSize: 1; value: cfg.radius; onMoved: cfg.radius = value }
            Head { text: "Обои" }
            Choice { options: ["Свой", "Классика", "День", "Ночь", "Aurora", "Sunset", "Forest", "Ocean", "Peach", "Lavender", "Midnight"].map((n, i) => [i, n]); value: cfg.wall; onPicked: v => cfg.wall = v }
            Pill { flat: true; text: "Картинка из файла"; onClicked: wallPicker.open() }
            Pill { flat: true; text: "Убрать картинку"; visible: cfg.wallImage !== ""; onClicked: cfg.wallImage = "" }
            Head { text: "Отправка сообщения" }
            Choice { options: [[false, "Enter"], [true, "Ctrl+Enter"]]; value: cfg.ctrlSend; onPicked: v => cfg.ctrlSend = v }
            Check { text: "Анимации"; checked: cfg.anim; onToggled: cfg.anim = checked }
        }

        ColumnLayout {
            id: files
            visible: settings.section === "storage"
            spacing: 12
            property var picked: ({})
            property var off: ({})
            property bool list: false
            readonly property var chosen: Object.keys(picked).filter(k => picked[k])
            readonly property var cats: store.cats
            readonly property var used: cats.filter(c => c.bytes > 0)
            readonly property var sel: used.filter(c => !off[c.key])
            readonly property var sizes: [100, 250, 500, 1024, 2048, 5120, 10240, 20480, 51200, 102400]
            readonly property var sizeNames: ["100 МБ", "250 МБ", "500 МБ", "1 ГБ", "2 ГБ", "5 ГБ", "10 ГБ", "20 ГБ", "50 ГБ", "100 ГБ"]
            function mb(n) { return n >= 1073741824 ? (n / 1073741824).toFixed(2) + " ГБ" : (n / 1048576).toFixed(1) + " МБ" }
            function flip(obj, k) { const p = Object.assign({}, obj); p[k] = !p[k]; return p }
            onVisibleChanged: { picked = ({}); off = ({}); files.list = false }
            onCatsChanged: donut.requestPaint()

            Canvas {
                id: donut
                Layout.alignment: Qt.AlignHCenter; implicitWidth: 190; implicitHeight: 190
                onVisibleChanged: requestPaint()
                onPaint: {
                    const g = getContext("2d"); g.reset(); g.lineWidth = 40
                    let from = -Math.PI / 2
                    const ring = (a, b, color) => { g.beginPath(); g.strokeStyle = color; g.arc(95, 95, 72, a, b); g.stroke() }
                    if (!files.used.length) ring(0, 2 * Math.PI, win.highest)
                    for (const c of files.used) {
                        const to = from + c.share * 2 * Math.PI
                        ring(from, to - (files.used.length > 1 ? Math.min(0.025, c.share) : 0), c.color)
                        if (c.share >= 0.05) {
                            const m = (from + to) / 2
                            g.fillStyle = "white"; g.font = "bold 14px sans-serif"; g.textAlign = "center"; g.textBaseline = "middle"
                            g.fillText(Math.round(c.share * 100) + "%", 95 + 72 * Math.cos(m), 95 + 72 * Math.sin(m))
                        }
                        from = to
                    }
                }
                Text { anchors.centerIn: parent; text: store.total.replace(" ", "\n"); horizontalAlignment: Text.AlignHCenter; color: win.ink; font.pixelSize: 22; font.weight: Font.DemiBold }
            }
            Text { Layout.alignment: Qt.AlignHCenter; color: win.variant; text: "MatSenger занимает " + (store.disk < 0.1 ? "<0.1" : store.disk.toFixed(1)) + "% диска" }

            Card {
                Repeater {
                    model: files.used
                    AbstractButton {
                        id: cat
                        required property var modelData
                        readonly property bool on: !files.off[modelData.key]
                        Layout.fillWidth: true; implicitHeight: 36
                        onClicked: files.off = files.flip(files.off, modelData.key)
                        contentItem: RowLayout {
                            spacing: 12
                            Rectangle {
                                implicitWidth: 20; implicitHeight: 20; radius: 10
                                color: cat.on ? cat.modelData.color : "transparent"; border.width: 2; border.color: cat.modelData.color
                                Text { anchors.centerIn: parent; text: cat.on ? "✓" : ""; color: "white"; font.pixelSize: 13 }
                            }
                            Text { text: cat.modelData.label; color: win.ink }
                            Text { Layout.fillWidth: true; text: Math.round(cat.modelData.share * 100) + "%"; color: win.ink; font.bold: true }
                            Text { text: cat.modelData.size; color: win.primary }
                        }
                    }
                }
                Text { visible: !files.used.length; text: "В кэше пока пусто"; color: win.variant }
                Pill {
                    text: (files.sel.length === files.used.length ? "Очистить всё  " : "Очистить  ") + files.mb(files.sel.reduce((s, c) => s + c.bytes, 0))
                    enabled: files.sel.length > 0
                    onClicked: { const keys = files.sel.map(c => c.key); win.ask("Очистить кэш?", "Файлы на сервере и в «Загрузках» останутся.", () => store.removeCats(keys)) }
                }
            }
            Text { Layout.fillWidth: true; wrapMode: Text.Wrap; color: win.variant; font.pixelSize: 12; text: "Файлы останутся на сервере MatSenger, при необходимости их можно скачать снова." }

            Card {
                Head { text: "Управление лимитами" }
                Limit { label: "Общий лимит размера"; steps: files.sizes; names: files.sizeNames; value: store.limit; onPicked: v => store.limit = v }
                Limit { label: "Лимит кэша медиа"; steps: files.sizes; names: files.sizeNames; value: store.media; onPicked: v => store.media = v }
                Limit { label: "Удалять неиспользуемые дольше"; steps: [1, 3, 7, 30, 0]; names: ["1 дня", "3 дней", "1 недели", "1 месяца", "Никогда"]; value: store.days; onPicked: v => store.days = v }
            }
            Text { Layout.fillWidth: true; wrapMode: Text.Wrap; color: win.variant; font.pixelSize: 12; text: "При превышении лимита самые давно не использованные файлы удаляются с устройства." }

            Pill { flat: true; text: files.list ? "Скрыть файлы" : "Посмотреть файлы (" + store.items.length + ")"; onClicked: files.list = !files.list }
            Repeater {
                model: settings.visible && files.visible && files.list ? store.items : []
                RowLayout {
                    id: entry
                    required property var modelData
                    Layout.fillWidth: true
                    CheckBox { checked: files.picked[entry.modelData.id] === true; onToggled: files.picked = files.flip(files.picked, entry.modelData.id) }
                    Pill {
                        flat: true; Layout.preferredWidth: 0; clip: true
                        text: entry.modelData.name.slice(0, 28) + "  " + entry.modelData.size
                        ToolTip.visible: hovered; ToolTip.text: entry.modelData.name + " — " + entry.modelData.chat
                        onClicked: entry.modelData.thumb !== "" ? viewer.show_(entry.modelData.id) : store.open(entry.modelData.id)
                    }
                }
            }
            Pill { visible: files.chosen.length > 0; text: "Удалить выбранные (" + files.chosen.length + ")"; onClicked: { store.remove(files.chosen); files.picked = ({}) } }
        }

        ColumnLayout {
            id: av
            visible: settings.section === "devices"
            spacing: 8
            onVisibleChanged: if (!visible) devices.test(false)
            Repeater {
                model: [["mic", "Микрофон"], ["speaker", "Динамики"], ["camera", "Камера"]]
                ColumnLayout {
                    id: dev
                    required property var modelData
                    Layout.fillWidth: true
                    Head { text: dev.modelData[1] }
                    ComboBox {
                        id: box
                        Layout.fillWidth: true
                        function refill() { model = devices.names(dev.modelData[0]); currentIndex = devices.index(dev.modelData[0]) }
                        Component.onCompleted: refill()
                        onActivated: i => devices.choose(dev.modelData[0], i)
                        Connections { target: devices; function onChanged() { box.refill() } }
                    }
                }
            }
            Head { text: "Проверка микрофона" }
            ProgressBar { Layout.fillWidth: true; value: Math.sqrt(devices.level) }
            Pill { text: devices.testing ? "Остановить" : "Проверить микрофон"; onClicked: devices.test(!devices.testing) }
            MediaPlayer { id: beeper; audioOutput: AudioOutput { device: devices.speaker } }
            Pill { flat: true; text: "Проверить звук"; onClicked: { beeper.stop(); beeper.source = devices.beep(); beeper.play() } }
        }

        ColumnLayout {
            visible: settings.section === "folders"
            Repeater {
                model: backend.folders
                Row_ {
                    required property var modelData
                    sym: win.ic.close; text: modelData.title
                    onClicked: { const id = modelData.id; win.ask("Удалить папку?", "Сами чаты не пострадают.", () => settings.saveFolders(backend.folders.filter(f => f.id !== id))) }
                }
            }
            Head { text: "Новая папка" }
            Field { id: folderName; label: "Название"; maximumLength: 24 }
            Check { id: fUser; text: "Личные чаты" }
            Check { id: fGroup; text: "Группы" }
            Check { id: fChannel; text: "Каналы" }
            Check { id: fUnread; text: "Только непрочитанные" }
            Pill {
                text: "Создать"
                enabled: folderName.text.trim() !== "" && backend.folders.length < 20 && (fUser.checked || fGroup.checked || fChannel.checked || fUnread.checked)
                onClicked: {
                    const types = [fUser.checked && "user", fGroup.checked && "group", fChannel.checked && "channel"].filter(Boolean)
                    settings.saveFolders(backend.folders.concat([{ id: "f" + Math.random().toString(36).slice(2, 10), title: folderName.text.trim(), types: types, chats: [], unread: fUnread.checked }]))
                    folderName.clear()
                }
            }
        }
    }

    FileDialog {
        id: stickerPicker
        property int pack: 0
        property string emoji
        title: "Картинки для стикеров"; fileMode: FileDialog.OpenFiles
        nameFilters: ["Картинки и WebM (*.png *.jpg *.jpeg *.webp *.gif *.bmp *.webm)"]
        onAccepted: backend.addStickers(pack, selectedFiles.map(u => u.toString()), emoji)
    }

    Sheet {
        id: studio
        property string mode: "list"
        readonly property var pack: backend.stickerPack
        readonly property bool hasPack: pack.id !== undefined
        title: mode === "list" ? "Мои стикерпаки" : mode === "search" ? "Поиск стикерпаков"
               : mode === "create" ? "Новый стикерпак" : (pack.title || "Стикеры")

        function start(m) { show_(m); backend.loadStickers(); open() }
        function show_(m) {
            mode = m
            if (m === "create") { packTitle.clear(); packShort.clear() }
            if (m === "search") { packQuery.clear(); backend.searchPacks("") }
        }
        function view(id) { backend.selectPack(id); show_("view") }
        function edit(id) { backend.selectPack(id); show_("edit"); open() }

        Connections { target: backend; function onPackOpened(m) { studio.show_(m); studio.open() } }

        Row_ { visible: studio.mode !== "list"; sym: win.ic.back; text: "Назад"; onClicked: studio.show_("list") }

        ColumnLayout {
            visible: studio.mode === "list"; spacing: 8
            Flow {
                Layout.fillWidth: true; spacing: 4
                SmallPill { text: "+ Создать стикерпак"; onClicked: studio.show_("create") }
                SmallPill { flat: true; text: "Найти паки"; onClicked: studio.show_("search") }
                SmallPill { flat: true; text: "Открыть @stickers"; onClicked: { studio.close(); backend.openStickerBot() } }
            }
            Text { visible: backend.stickerPacks.length === 0; Layout.fillWidth: true; wrapMode: Text.Wrap; color: win.variant; text: "Пока нет ни одного пака. Нажми «+ Создать стикерпак»." }
            Repeater {
                model: studio.visible && studio.mode === "list" ? backend.stickerPacks : []
                PackRow {
                    action: modelData.mine ? "Изменить" : "Открыть"
                    onTriggered: modelData.mine ? studio.edit(modelData.id) : studio.view(modelData.id)
                }
            }
        }

        ColumnLayout {
            visible: studio.mode === "search"; spacing: 8
            Field { id: packQuery; label: "Название или short_name"; onTextEdited: packDelay.restart() }
            Timer { id: packDelay; interval: 300; onTriggered: backend.searchPacks(packQuery.text) }
            Text { visible: backend.stickerResults.length === 0; color: win.variant; text: "Ничего не найдено" }
            Repeater {
                model: studio.visible && studio.mode === "search" ? backend.stickerResults : []
                PackRow {
                    action: modelData.installed ? "Открыть" : "Добавить"
                    onTriggered: {
                        const id = modelData.id, add = !modelData.installed
                        // studio.view меняет режим и уничтожает эту строку, поэтому он последний
                        if (add) backend.installPack(id, true)
                        studio.view(id)
                    }
                }
            }
        }

        ColumnLayout {
            visible: studio.mode === "create"; spacing: 12
            Field { id: packTitle; label: "Название"; maximumLength: 48 }
            Field { id: packShort; label: "Короткое имя (a-z, 0-9, _)"; maximumLength: 32 }
            Pill {
                text: "Создать и добавить стикеры"
                enabled: packTitle.text.trim() !== "" && packShort.text.trim() !== ""
                onClicked: backend.createPack(packTitle.text, packShort.text)
            }
        }

        ColumnLayout {
            visible: studio.mode === "edit" && studio.hasPack; spacing: 12
            Text { textFormat: Text.PlainText; color: win.variant; text: "Короткое имя: " + studio.pack.short_name + " · " + studio.pack.count + " / 120" }
            RowLayout {
                spacing: 8
                Field { id: stickerEmoji; label: "Эмодзи"; text: "😀"; maximumLength: 8; Layout.fillWidth: false; Layout.preferredWidth: 90 }
                Pill {
                    text: backend.stickerAdding ? "Загрузка…" : "+ Загрузить картинки"
                    enabled: !backend.stickerAdding
                    onClicked: { stickerPicker.pack = studio.pack.id; stickerPicker.emoji = stickerEmoji.text; stickerPicker.open() }
                }
            }
            StickerGrid {
                Layout.fillWidth: true; removable: true
                items: studio.visible && studio.mode === "edit" ? (studio.pack.stickers || []) : []
                onRemoved: s => backend.deleteSticker(studio.pack.id, s.id)
            }
            Pill {
                flat: true; text: "Удалить весь стикерпак"
                onClicked: {
                    const id = studio.pack.id
                    win.ask("Удалить стикерпак?", "Стикерпак «" + studio.pack.title + "» будет удалён.", () => { backend.deletePack(id); studio.show_("list") })
                }
            }
        }

        ColumnLayout {
            visible: studio.mode === "view" && studio.hasPack; spacing: 12
            Text { textFormat: Text.PlainText; color: win.variant; text: studio.pack.count + " стикеров · " + studio.pack.short_name }
            StickerGrid {
                Layout.fillWidth: true
                items: studio.visible && studio.mode === "view" ? (studio.pack.stickers || []) : []
                onPicked: s => { backend.sendSticker(s.file_id); studio.close() }
            }
            Pill {
                flat: studio.pack.installed === true
                text: studio.pack.installed ? "Удалить из моих стикеров" : "Добавить стикерпак"
                onClicked: backend.installPack(studio.pack.id, !studio.pack.installed)
            }
            Pill { flat: true; visible: studio.pack.mine === true; text: "Редактировать пак"; onClicked: studio.show_("edit") }
        }
    }

    component PackRow: Rectangle {
        id: pr
        required property var modelData
        property string action
        signal triggered()
        Layout.fillWidth: true; implicitHeight: 64; radius: 16; color: win.high
        RowLayout {
            anchors { fill: parent; margins: 10 }
            spacing: 12
            StickerMedia {
                readonly property var first: pr.modelData.stickers[0] || ({ url: "", video: false, gif: false })
                implicitWidth: 44; implicitHeight: 44
                url: first.url; video: first.video; gif: first.gif
            }
            ColumnLayout {
                spacing: 0
                Text { Layout.fillWidth: true; text: pr.modelData.title; textFormat: Text.PlainText; elide: Text.ElideRight; color: win.ink; font.weight: Font.Medium }
                Text { Layout.fillWidth: true; text: pr.modelData.count + " стик. · " + pr.modelData.short_name; textFormat: Text.PlainText; elide: Text.ElideRight; color: win.variant; font.pixelSize: 12 }
            }
            SmallPill { text: pr.action; onClicked: pr.triggered() }
        }
    }

    Sheet {
        id: waWarn
        property int botId: 0
        property string url: ""
        title: "Открыть WebApp?"
        Text { id: waWarnDesc; Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText; color: win.variant }
        Check { id: waWarnSkip; text: "Больше не предупреждать для этого бота" }
        Pill { text: "Открыть"; onClicked: { if (waWarnSkip.checked) cfg.setValue("wa_trust_" + waWarn.botId, true); waWarn.close(); backend.launchWebApp(waWarn.botId, waWarn.url) } }
    }
    Sheet {
        id: confirm
        property var action
        property bool withInput
        Text { id: confirmText; Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText; color: win.variant }
        Field { id: confirmInput; label: "Причина"; visible: confirm.withInput }
        Pill { text: "Подтвердить"; onClicked: { confirm.close(); confirm.action(confirmInput.text) } }
    }

    component CtxMenu: Popup {
        id: cm
        property real atX
        property real atY
        readonly property int m: 12     // поле под тень
        function showAt(src, pos) {
            const p = src.mapToItem(parent, pos.x, pos.y)
            atX = p.x; atY = p.y; open()
        }
        parent: Overlay.overlay; padding: 0; focus: true; background: null
        x: Math.max(8, Math.min(atX, parent.width - width + m - 8)) - m
        y: Math.max(8, Math.min(atY, parent.height - height + m - 8)) - m
        enter: Transition {
            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: win.ms(180) }
            NumberAnimation { property: "scale"; from: 0.9; to: 1; duration: win.ms(180); easing.type: Easing.OutCubic }
        }
    }
    component CtxCard: Rectangle {
        id: cc
        default property alias body: ccBody.data
        property int padX: 6
        Layout.fillWidth: true; implicitHeight: ccBody.implicitHeight + 14
        radius: 12; color: win.high; border.color: win.outlineVar
        layer.enabled: true
        layer.effect: MultiEffect { shadowEnabled: true; shadowColor: "#66000000"; shadowBlur: 0.5; shadowVerticalOffset: 3 }
        ColumnLayout { id: ccBody; x: cc.padX + 1; y: 7; width: cc.width - 2 * x; spacing: 0 }
    }
    component CtxRow: AbstractButton {
        id: cr
        property string sym
        property bool danger
        Layout.fillWidth: true; implicitHeight: 40; hoverEnabled: true
        background: Rectangle { radius: 8; color: win.layer(win.ink, cr.hovered || cr.visualFocus ? 0.08 : 0) }
        contentItem: RowLayout {
            spacing: 14
            Icon { Layout.leftMargin: 14; sym: cr.sym; size: 20 }
            Text { Layout.fillWidth: true; Layout.rightMargin: 14; text: cr.text; font.pixelSize: 14; font.weight: Font.Medium; color: cr.danger ? win.error : win.ink; elide: Text.ElideRight }
        }
    }
    component CtxEmoji: AbstractButton {
        id: ce
        implicitWidth: 39; implicitHeight: 39; hoverEnabled: true
        scale: hovered ? 1.25 : 1
        Behavior on scale { NumberAnimation { duration: win.ms(180); easing.type: Easing.OutBack } }
        background: Rectangle { radius: height / 2; color: win.layer(win.ink, ce.hovered || ce.visualFocus ? 0.08 : 0) }
        contentItem: Text { text: ce.text; font.pixelSize: 23; color: win.ink; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter }
    }

    // меню чата в списке (chatMenu веб-версии)
    CtxMenu {
        id: chatCtx
        property var item: ({ key: "", type: "", name: "", o: ({}) })
        function openFor(src, pos, data) { item = data; showAt(src, pos) }
        width: 224 + 2 * m
        contentItem: Item {
          implicitHeight: chatCard.implicitHeight + 2 * chatCtx.m
          CtxCard {
            id: chatCard
            x: chatCtx.m; y: chatCtx.m; width: parent.width - 2 * chatCtx.m
            CtxRow { visible: chatCtx.item.type === "user"; sym: "person"; text: "Профиль"; onClicked: { const id = chatCtx.item.id; chatCtx.close(); backend.showUserProfile(id) } }
            CtxRow { sym: "push_pin"; text: chatCtx.item.pinned ? "Открепить" : "Закрепить"; onClicked: { backend.toggleChat("pinned", chatCtx.item.key); chatCtx.close() } }
            CtxRow { sym: chatCtx.item.muted ? "volume_up" : "volume_off"; text: chatCtx.item.muted ? "Включить звук" : "Без звука"; onClicked: { backend.toggleChat("muted", chatCtx.item.key); chatCtx.close() } }
            CtxRow { sym: "done_all"; text: "Прочитано"; onClicked: { backend.markRead(chatCtx.item.key); chatCtx.close() } }
            CtxRow { sym: chatCtx.item.archived ? "unarchive" : "archive"; text: chatCtx.item.archived ? "Вернуть из архива" : "В архив"; onClicked: { backend.toggleChat("archived", chatCtx.item.key); chatCtx.close() } }
            CtxRow {
                visible: chatCtx.item.type === "user"; sym: "delete"; text: "Удалить чат"; danger: true
                onClicked: {
                    const it = chatCtx.item; chatCtx.close()
                    win.ask("Удалить чат?", it.name === "Избранное"
                            ? "Все сообщения в Избранном будут удалены. Это действие нельзя отменить."
                            : "Диалог с «" + it.name + "» будет удалён у обеих сторон. Восстановить его будет нельзя.",
                            () => backend.removeChat(it.key))
                }
            }
            CtxRow {
                visible: chatCtx.item.type !== "user" && chatCtx.item.o.joined == true && !chatCtx.item.o.mine
                sym: "logout"; danger: true; text: chatCtx.item.type === "group" ? "Выйти из чата" : "Выйти из канала"
                onClicked: {
                    const it = chatCtx.item; chatCtx.close()
                    win.ask(it.type === "group" ? "Выйти из чата?" : "Выйти из канала?", "«" + it.name + "»", () => backend.removeChat(it.key))
                }
            }
          }
        }
    }

    // меню сообщения (picker веб-версии)
    CtxMenu {
        id: msgMenu
        property bool expanded
        readonly property var quick: ["👍", "❤️", "👎", "🔥", "🥰", "👏", "😁"]
        readonly property var all: ("❤️ 👍 👎 🔥 🥰 👏 😁 🤔 🤯 😱 🤬 😢 🎉 🤩 🤮 💩 🙏 👌 🕊 🤡 🥱 🥴 😍 🐳 ❤️‍🔥 🌚 🌭 💯 🤣 ⚡ 🍌 🏆 💔 🤨 😐 🍓 🍾 💋 🖕 😈 😴 😭 🤓 👻 👨‍💻 👀 🎃 🙈 " +
            "😇 😨 🤝 ✍ 🤗 🫡 🎅 🎄 ☃ 💅 🤪 🗿 🆒 💘 🙉 🦄 😘 💊 🙊 😎 👾 🤷‍♂ 🤷 🤷‍♀ 😡").split(" ")
        function openFor(src, pos, data) { win.menuMsg = data; expanded = false; msgFlick.contentY = 0; showAt(src, pos) }
        function react(e) { backend.react(win.menuMsg.id, e); close() }
        width: 360 + 2 * m
        contentItem: Flickable {
            id: msgFlick
            implicitHeight: Math.min(msgCol.implicitHeight + 2 * msgMenu.m, win.height - 16 + 2 * msgMenu.m)
            contentHeight: msgCol.implicitHeight + 2 * msgMenu.m; clip: true; boundsBehavior: Flickable.StopAtBounds
            ColumnLayout {
                id: msgCol
                x: msgMenu.m; y: msgMenu.m; width: msgFlick.width - 2 * msgMenu.m; spacing: 8
                CtxCard {
                    radius: 28; padX: 9
                    Row {
                        spacing: 4
                        Repeater {
                            model: msgMenu.quick
                            CtxEmoji { required property string modelData; text: modelData; onClicked: msgMenu.react(modelData) }
                        }
                        CtxEmoji {
                            text: msgMenu.expanded ? "expand_less" : "expand_more"
                            contentItem: Item { Icon { anchors.centerIn: parent; sym: parent.parent.text; size: 20 } }
                            onClicked: msgMenu.expanded = !msgMenu.expanded
                        }
                    }
                    Divider { visible: msgMenu.expanded; Layout.topMargin: 8; Layout.bottomMargin: 8 }
                    GridView {
                        visible: msgMenu.expanded; Layout.fillWidth: true; Layout.preferredHeight: 260; clip: true
                        cellWidth: Math.floor(width / 8); cellHeight: 41
                        model: msgMenu.expanded ? msgMenu.all : []
                        ScrollBar.vertical: ScrollBar {}
                        delegate: CtxEmoji {
                            required property string modelData
                            width: GridView.view.cellWidth; text: modelData; onClicked: msgMenu.react(modelData)
                        }
                    }
                }
                CtxCard {
                CtxRow { visible: backend.peer.canSend === true; sym: "reply"; text: "Ответить"; onClicked: { backend.reply(win.menuMsg.id); msgMenu.close(); input.forceActiveFocus() } }
                CtxRow { visible: win.menuMsg.canEdit === true; sym: "edit"; text: "Изменить"; onClicked: { const m = win.menuMsg; msgMenu.close(); win.startEdit(m) } }
                CtxRow { visible: (win.menuMsg.files || []).length > 0; sym: "download"; text: "Скачать файл"; onClicked: { win.menuMsg.files.forEach(f => backend.download(f.id, f.name)); msgMenu.close() } }
                CtxRow { visible: (win.menuMsg.text || "") !== ""; sym: "content_copy"; text: "Копировать текст"; onClicked: { backend.copy(win.menuMsg.text); msgMenu.close() } }
                CtxRow { visible: backend.peer.type !== "user"; sym: "link"; text: "Копировать ссылку"; onClicked: { backend.copyLink(win.menuMsg.id); msgMenu.close() } }
                CtxRow {
                    visible: (win.menuMsg.link || "") !== ""; sym: "open_in_new"; text: "Открыть ссылку"
                    onClicked: { const url = win.menuMsg.link; msgMenu.close(); win.followLink(url) }
                }
                CtxRow { sym: "forward"; text: "Переслать"; onClicked: { msgMenu.close(); forwardSheet.open() } }
                CtxRow {
                    visible: win.menuMsg.mine === false; sym: "flag"; text: "Пожаловаться"
                    onClicked: { const id = win.menuMsg.id; msgMenu.close(); win.ask("Пожаловаться", "Опишите причину жалобы.", t => backend.report(id, t), true) }
                }
                CtxRow {
                    visible: win.menuMsg.canDelete === true; sym: "delete"; text: "Удалить"
                    onClicked: { const id = win.menuMsg.id; msgMenu.close(); win.ask("Удалить сообщение?", "Это действие нельзя отменить.", () => backend.deleteMessage(id)) }
                }
                CtxRow { visible: backend.peer.type === "group" && (win.menuMsg.senderId || 0) > 0; sym: "person"; text: "Профиль автора"; onClicked: { const id = win.menuMsg.senderId; msgMenu.close(); backend.showUserProfile(id) } }
                CtxRow { sym: "check_circle"; text: "Выбрать"; onClicked: { win.toggleSelect(win.menuMsg.id); msgMenu.close() } }
                CtxRow { visible: backend.peer.type === "user" && win.menuMsg.mine === false; sym: "done_all"; text: "Прочитано"; onClicked: { backend.readMessage(win.menuMsg.id); msgMenu.close() } }
                }
            }
        }
    }

    Sheet {
        id: chatMenu
        title: backend.peer.name
        Row_ {
            visible: backend.peer.type !== "user" && backend.peer.key !== ""
            sym: backend.peer.type === "group" ? win.ic.group : win.ic.campaign
            text: backend.peer.type === "group" ? "Информация о группе" : "Информация о канале"
            onClicked: { chatMenu.close(); backend.showChannelInfo() }
        }
        Row_ {
            visible: backend.peer.botCanStop === true; sym: "stop_circle"; text: "Остановить бота"; danger: true
            onClicked: { chatMenu.close(); win.ask("Остановить бота?", "Бот не сможет писать вам, пока вы снова не нажмёте START.", () => backend.stopBot()) }
        }
        Row_ {
            visible: backend.peer.type === "user"; sym: win.ic.person; text: "Профиль"
            onClicked: { chatMenu.close(); backend.showProfile(false) }
        }
        Row_ {
            visible: backend.peer.type === "user"; sym: win.ic.close; text: "Удалить чат"; danger: true
            onClicked: { chatMenu.close(); win.ask("Удалить чат?", "Диалог «" + backend.peer.name + "» будет удалён у обеих сторон. Восстановить его нельзя.", () => backend.deleteChat()) }
        }
        Row_ {
            visible: backend.peer.canLeave === true; sym: win.ic.logout; text: "Выйти"; danger: true
            onClicked: { chatMenu.close(); win.ask("Выйти?", "«" + backend.peer.name + "»", () => backend.leave()) }
        }
    }

    Popup {
        id: forwardSheet
        parent: Overlay.overlay; anchors.centerIn: parent; modal: true; padding: 18
        width: Math.min(440, win.width - 24)
        height: Math.min(560, win.height - 32)
        Overlay.modal: Rectangle { color: "#52000000" }
        background: Rectangle { radius: 28; color: win.low; border.color: win.outlineVar }
        enter: Transition {
            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: win.ms(160) }
            NumberAnimation { property: "scale"; from: 0.9; to: 1; duration: win.ms(260); easing.type: Easing.OutBack }
        }
        exit: Transition {
            NumberAnimation { property: "opacity"; to: 0; duration: win.ms(120) }
            NumberAnimation { property: "scale"; to: 0.95; duration: win.ms(120) }
        }
        onAboutToShow: { fwdSearch.clear(); fwdSearch.forceActiveFocus() }

        readonly property var targets: {
            if (!opened) return []
            const q = fwdSearch.text.trim().toLowerCase()
            const writable = backend.chats.filter(x => x.type === "user" || (x.type === "group" && (x.o.joined || x.o.linked)) || x.o.mine)
            const myKey = "u:" + backend.my.id
            const hasSaved = writable.some(x => x.key === myKey)
            const all = hasSaved ? writable : [{ key: myKey, id: backend.my.id, type: "user", name: "Избранное", avatar: "", o: ({}) }].concat(writable)
            if (!q) return all
            return all.filter(x => (x.name || "").toLowerCase().includes(q) || ((x.o && x.o.username) || "").toLowerCase().includes(q))
        }

        contentItem: ColumnLayout {
            spacing: 12
            RowLayout {
                Layout.fillWidth: true
                Text {
                    Layout.fillWidth: true
                    text: win.selected.length > 1 ? "Переслать · " + win.selected.length : "Переслать"
                    color: win.ink; font.pixelSize: 21; font.weight: Font.Medium; elide: Text.ElideRight
                }
                IconBtn { sym: win.ic.close; tip: "Закрыть"; onClicked: forwardSheet.close() }
            }
            Rectangle {
                Layout.fillWidth: true; implicitHeight: 44; radius: 22
                color: fwdSearch.activeFocus ? win.highest : win.high
                RowLayout {
                    anchors { fill: parent; leftMargin: 14; rightMargin: 6 }
                    spacing: 8
                    Icon { sym: win.ic.search; size: 20 }
                    TextField {
                        id: fwdSearch
                        Layout.fillWidth: true; background: null; font.pixelSize: 15
                        color: win.ink; placeholderText: "Поиск чата или канала…"; placeholderTextColor: win.variant
                    }
                    IconBtn { visible: fwdSearch.text !== ""; implicitWidth: 32; sym: win.ic.close; tip: "Очистить"; onClicked: fwdSearch.clear() }
                }
            }
            ListView {
                id: fwdList
                Layout.fillWidth: true; Layout.fillHeight: true
                clip: true; spacing: 4; boundsBehavior: Flickable.StopAtBounds
                ScrollBar.vertical: ScrollBar {}
                model: forwardSheet.targets
                delegate: AbstractButton {
                    id: frow
                    required property var modelData
                    readonly property bool saved: modelData.id === backend.my.id
                    width: fwdList.width; height: 58; hoverEnabled: true; padding: 8; leftPadding: 10; rightPadding: 12
                    background: Rectangle {
                        radius: 16
                        color: win.layer(win.ink, frow.down ? 0.12 : frow.hovered || frow.visualFocus ? 0.08 : 0)
                    }
                    onClicked: {
                        if (win.selected.length) { backend.forwardMany(win.selected, modelData.key); win.selected = [] }
                        else backend.forward(win.menuMsg.id, modelData.key)
                        forwardSheet.close()
                    }
                    contentItem: RowLayout {
                        spacing: 12
                        Rectangle {
                            visible: frow.saved
                            implicitWidth: 42; implicitHeight: 42; radius: 21; color: win.primaryBox
                            Icon { anchors.centerIn: parent; sym: win.ic.bookmark; size: 20; tint: win.primaryInk; filled: true }
                        }
                        Avatar { visible: !frow.saved; size: 42; name: frow.modelData.name; source: frow.modelData.avatar }
                        ColumnLayout {
                            Layout.fillWidth: true; spacing: 1
                            Text {
                                Layout.fillWidth: true
                                text: frow.saved ? "Избранное" : frow.modelData.name
                                textFormat: Text.PlainText; elide: Text.ElideRight
                                color: win.ink; font.pixelSize: 15; font.weight: Font.Medium
                            }
                            Text {
                                Layout.fillWidth: true
                                text: frow.saved ? "Сохранённые сообщения"
                                    : (frow.modelData.type === "user" ? "Личный чат" : frow.modelData.type === "group" ? "Группа" : "Канал")
                                      + (frow.modelData.o && frow.modelData.o.username ? " · @" + frow.modelData.o.username : "")
                                textFormat: Text.PlainText; elide: Text.ElideRight
                                color: win.variant; font.pixelSize: 12
                            }
                        }
                        Icon { sym: "send"; size: 18; tint: win.primary; opacity: frow.hovered ? 1 : 0.35 }
                    }
                }
                Text { anchors.centerIn: parent; visible: fwdList.count === 0; text: "Ничего не найдено"; color: win.variant }
            }
        }
    }

    Sheet {
        id: createSheet
        property string kind: "group"
        function start(k) { kind = k; chTitle.clear(); chUser.clear(); chAbout.clear(); open() }
        title: kind === "group" ? "Новая группа" : "Новый канал"
        Field { id: chTitle; label: "Название" }
        Field { id: chUser; label: "username (a-z, 0-9, _)" }
        Field { id: chAbout; label: "Описание (необязательно)" }
        Pill { text: "Создать"; enabled: chTitle.text.trim() !== ""; onClicked: { backend.createChannel(createSheet.kind, chTitle.text, chUser.text, chAbout.text); createSheet.close() } }
    }

    Sheet {
        id: pollSheet
        function start() { pollQ.clear(); pollOpts.clear(); pollErr.text = ""; open() }
        title: "Новый опрос"
        Field { id: pollQ; label: "Вопрос"; maximumLength: 255 }
        TextArea { id: pollOpts; Layout.fillWidth: true; Layout.preferredHeight: 120; placeholderText: "Варианты ответа, каждый с новой строки"; color: win.ink; placeholderTextColor: win.variant; background: Rectangle { radius: 8; color: "transparent"; border.color: win.outline } }
        Check { id: pollAnon; text: "Анонимное голосование"; checked: true }
        Check { id: pollMulti; text: "Несколько ответов" }
        Text { id: pollErr; visible: text !== ""; color: win.error }
        Pill { text: "Создать"; onClicked: { pollErr.text = backend.createPoll(pollQ.text, pollOpts.text, pollAnon.checked, pollMulti.checked); if (pollErr.text === "") pollSheet.close() } }
    }

    component ProfRow: AbstractButton {
        id: pr_
        property string sym
        property string count
        Layout.fillWidth: true; implicitHeight: 56; hoverEnabled: true
        background: Rectangle { color: win.layer(win.ink, pr_.down || pr_.visualFocus ? 0.10 : pr_.hovered ? 0.08 : 0) }
        contentItem: RowLayout {
            spacing: 12
            Icon { Layout.leftMargin: 16; sym: pr_.sym; size: 22 }
            Text { Layout.fillWidth: true; text: pr_.text; color: win.ink; font.weight: Font.Medium }
            Rectangle {
                visible: pr_.count !== ""; Layout.rightMargin: 16
                implicitWidth: countText.implicitWidth + 20; implicitHeight: 22; radius: 11; color: win.secondaryBox
                Text { id: countText; anchors.centerIn: parent; text: pr_.count; color: win.secondaryInk; font.pixelSize: 12; font.weight: Font.DemiBold }
            }
        }
    }
    component Section: Rectangle {
        default property alias body: sectionBody.data
        Layout.fillWidth: true; Layout.leftMargin: 12; Layout.rightMargin: 12; Layout.bottomMargin: 12
        implicitHeight: sectionBody.implicitHeight + 14
        radius: 16; color: win.surface; border.color: win.outlineVar
        ColumnLayout { id: sectionBody; x: 1; y: 7; width: parent.width - 2; spacing: 0 }
    }
    component BadgeStrip: Row {
        id: strip_
        property bool onLeft
        readonly property var list: (win.profile.badges || []).filter(b => b.left === onLeft)
        visible: list.length > 0; spacing: 3
        Repeater {
            model: strip_.list.slice(0, 3)
            AbstractButton {
                id: bd
                required property var modelData
                implicitWidth: 20; implicitHeight: 20
                scale: hovered ? 1.15 : 1; hoverEnabled: true
                ToolTip.visible: hovered; ToolTip.text: modelData.title
                onClicked: badgeSheet.open()
                contentItem: Item {
                    Icon { anchors.fill: parent; visible: bd.modelData.image === ""; sym: bd.modelData.icon; size: 20; filled: true; tint: win.primary }
                    Avatar { visible: bd.modelData.image !== ""; size: 20; source: bd.modelData.image; color: "transparent" }
                }
            }
        }
    }

    Popup {
        id: profileSheet
        property bool editing
        parent: Overlay.overlay; anchors.centerIn: parent; modal: true; padding: 0
        // не меньше веб-карточки (420), на широком окне растёт, оставляя по 30% слева и справа
        width: Math.min(win.width - 24, Math.max(420, win.width * 0.4))
        height: Math.min(win.height - 24, 52 + (editing ? editForm.implicitHeight : viewColumn.implicitHeight))
        Overlay.modal: Rectangle { color: "#52000000" }
        background: Rectangle { radius: 28; color: win.low; border.color: win.outlineVar }
        enter: Transition {
            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: win.ms(180) }
            NumberAnimation { property: "scale"; from: 0.96; to: 1; duration: win.ms(260); easing.type: Easing.OutCubic }
        }
        exit: Transition { NumberAnimation { property: "opacity"; to: 0; duration: win.ms(120) } }

        contentItem: ColumnLayout {
            spacing: 0
            RowLayout {
                Layout.fillWidth: true; Layout.topMargin: 12; Layout.rightMargin: 12; spacing: 4
                Item { Layout.fillWidth: true }
                IconBtn { visible: win.profile.own === true && !profileSheet.editing; sym: "edit"; tip: "Редактировать"; onClicked: profileSheet.editing = true }
                IconBtn { sym: "close"; tip: "Закрыть"; onClicked: profileSheet.close() }
            }

            ScrollView {
                id: profView
                visible: !profileSheet.editing
                Layout.fillWidth: true; Layout.fillHeight: true; contentWidth: availableWidth; clip: true
                ColumnLayout {
                    id: viewColumn
                    width: profView.availableWidth; spacing: 0
                    Item {
                        Layout.alignment: Qt.AlignHCenter; Layout.topMargin: 4; Layout.bottomMargin: 12
                        implicitWidth: 104; implicitHeight: 104
                        Avatar { size: 104; name: win.profile.name || ""; source: win.profile.avatar || "" }
                        AbstractButton {
                            id: cam
                            visible: win.profile.own === true
                            x: 104 - width + 2; y: 104 - height + 2; width: 38; height: 38; hoverEnabled: true
                            ToolTip.visible: hovered; ToolTip.text: "Сменить фото"
                            onClicked: avaPicker.open()
                            background: Rectangle { radius: 19; color: cam.hovered ? Qt.lighter(win.primaryBox, 1.12) : win.primaryBox; border.width: 3; border.color: win.low }
                            contentItem: Item { Icon { anchors.centerIn: parent; sym: "photo_camera"; size: 20; tint: win.primaryInk } }
                        }
                    }
                    RowLayout {
                        Layout.alignment: Qt.AlignHCenter; Layout.fillWidth: false; Layout.leftMargin: 20; Layout.rightMargin: 20; spacing: 6
                        Layout.maximumWidth: viewColumn.width - 40
                        BadgeStrip { onLeft: true }
                        Text { Layout.fillWidth: true; Layout.maximumWidth: implicitWidth + 1; text: win.profile.name || ""; textFormat: Text.PlainText; elide: Text.ElideRight; color: win.profile.nameColor || win.ink; font.pixelSize: 22; font.weight: Font.Medium }
                        BadgeStrip { onLeft: false }
                    }
                    Text { Layout.alignment: Qt.AlignHCenter; Layout.bottomMargin: win.rarityMeta(win.profile.rarity) ? 8 : 20; text: win.profile.seen || ""; color: win.variant }
                    Row {
                        readonly property var rm: win.rarityMeta(win.profile.rarity)
                        visible: rm !== null; Layout.alignment: Qt.AlignHCenter; Layout.bottomMargin: 16; spacing: 6
                        Rectangle {
                            implicitWidth: rLbl.implicitWidth + 20; implicitHeight: 24; radius: 12
                            color: parent.rm ? Qt.alpha(parent.rm.color, 0.2) : "transparent"
                            border.width: 1; border.color: parent.rm ? parent.rm.color : "transparent"
                            Text { id: rLbl; anchors.centerIn: parent; text: parent.parent.rm ? "★ " + parent.parent.rm.label : ""; color: parent.parent.rm ? parent.parent.rm.color : win.ink; font.pixelSize: 12; font.weight: Font.DemiBold }
                        }
                        Rectangle {
                            visible: win.profile.rarityPromo === true
                            implicitWidth: rpLbl.implicitWidth + 16; implicitHeight: 24; radius: 12; color: win.primaryBox
                            Text { id: rpLbl; anchors.centerIn: parent; text: "PROMO"; color: win.primaryInk; font.pixelSize: 11; font.weight: Font.Bold }
                        }
                    }

                    Section {
                        Repeater {
                            model: win.profile.rows
                            ColumnLayout {
                                id: info
                                required property var modelData
                                readonly property bool copyable: modelData.kind === "accent" || modelData.kind === "id"
                                Layout.fillWidth: true; Layout.topMargin: 10; Layout.bottomMargin: 10
                                Layout.leftMargin: 18; Layout.rightMargin: 18; spacing: 0
                                TextEdit {
                                    Layout.fillWidth: true; visible: info.modelData.kind !== "bio"
                                    readOnly: true; selectByMouse: !info.copyable; textFormat: TextEdit.PlainText; wrapMode: TextEdit.Wrap
                                    text: info.modelData.value; font.pixelSize: 15
                                    font.family: info.modelData.kind === "id" ? "monospace" : "Roboto Flex"
                                    font.weight: info.copyable ? Font.Medium : Font.Normal
                                    color: info.copyable ? win.primary : win.ink
                                    TapHandler { enabled: info.copyable; onTapped: backend.copy(info.modelData.value) }
                                    HoverHandler { enabled: info.copyable; cursorShape: Qt.PointingHandCursor }
                                }
                                Text {
                                    Layout.fillWidth: true; visible: info.modelData.kind === "bio"
                                    text: info.modelData.html; textFormat: Text.StyledText; wrapMode: Text.Wrap
                                    color: win.ink; linkColor: win.primary; font.pixelSize: 15
                                    onLinkActivated: url => win.ask("Переход по ссылке", url, () => Qt.openUrlExternally(url))
                                    HoverHandler { cursorShape: parent.hoveredLink !== "" ? Qt.PointingHandCursor : Qt.ArrowCursor }
                                }
                                Text { text: info.modelData.label; color: win.variant; font.pixelSize: 12 }
                            }
                        }
                    }
                    Section {
                        ProfRow { sym: "featured_seasonal_and_gifts"; text: "Подарки"; count: String(win.giftsCount); onClicked: giftListSheet.open() }
                        ListView {
                            Layout.fillWidth: true; Layout.leftMargin: 14; Layout.rightMargin: 14; Layout.topMargin: 4; Layout.bottomMargin: 6
                            visible: count > 0; implicitHeight: 76; orientation: ListView.Horizontal; spacing: 8; clip: true
                            model: win.gifts.slice(0, 12)
                            delegate: GiftThumb { required property var modelData; g: modelData; onClicked: win.openGift(modelData) }
                        }
                    }
                    Section { ProfRow { sym: "history"; text: "Архив историй"; count: "0"; onClicked: win.soon() } }
                    Pill {
                        visible: win.profile.own !== true && win.profile.id !== undefined && backend.peer.key !== "u:" + win.profile.id
                        Layout.leftMargin: 12; Layout.rightMargin: 12; Layout.bottomMargin: 10
                        text: "Написать сообщение"
                        onClicked: { const id = win.profile.id; profileSheet.close(); backend.openUserChat(id) }
                    }
                    Pill {
                        visible: (win.profile.webappUrl || "") !== ""
                        Layout.leftMargin: 12; Layout.rightMargin: 12; Layout.bottomMargin: 10
                        text: "Open a WebApp"
                        onClicked: { profileSheet.close(); win.askWebApp(win.profile.id, win.profile.name || "", win.profile.username || "", win.profile.webappUrl) }
                    }
                    Pill {
                        visible: win.profile.own !== true && win.profile.id > 0 && win.profile.isBot !== true
                        Layout.leftMargin: 12; Layout.rightMargin: 12; Layout.bottomMargin: 10
                        text: "Отправить подарок"; onClicked: win.openShop()
                    }
                    AbstractButton {
                        id: story
                        Layout.fillWidth: true; Layout.leftMargin: 12; Layout.rightMargin: 12; Layout.bottomMargin: 16
                        implicitHeight: 44; hoverEnabled: true
                        onClicked: win.soon()
                        background: Rectangle { radius: 22; color: story.hovered ? Qt.lighter(win.secondaryBox, 1.08) : win.secondaryBox }
                        contentItem: Text { text: "+ Добавить историю"; color: win.secondaryInk; font.weight: Font.Medium; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter }
                    }
                }
            }

            ScrollView {
                id: editView
                visible: profileSheet.editing
                Layout.fillWidth: true; Layout.fillHeight: true; contentWidth: availableWidth; clip: true
                ColumnLayout {
                    id: editForm
                    width: editView.availableWidth; spacing: 0
                    ColumnLayout {
                        Layout.fillWidth: true; Layout.topMargin: 8; Layout.bottomMargin: 24
                        Layout.leftMargin: 20; Layout.rightMargin: 20; spacing: 14
                        Field { id: pfn; label: "Имя" }
                        Field { id: pln; label: "Фамилия" }
                        Field { id: pun; label: "Username" }
                        Field { id: pbio; label: "О себе"; maximumLength: 140 }
                        Field { id: pbd; label: "День рождения (ГГГГ-ММ-ДД)" }
                        Head { text: "Цвет имени" }
                        Flow {
                            Layout.fillWidth: true; spacing: 8
                            Repeater {
                                model: ["", "#d0bcff", "#4f9dff", "#2ea64d", "#ff9f1a", "#ff5c8a", "#e65050", "#18c8ff", "#ffd166", "#9b6cff"]
                                AbstractButton {
                                    id: sw
                                    required property string modelData
                                    readonly property bool active: (win.profile.nameColor || "").toLowerCase() === modelData.toLowerCase()
                                    width: 32; height: 32; hoverEnabled: true
                                    onClicked: { ncField.text = modelData; backend.setNameColor(modelData) }
                                    background: Rectangle {
                                        radius: 16
                                        color: sw.modelData === "" ? win.high : sw.modelData
                                        border.width: sw.active ? 3 : 1; border.color: sw.active ? win.ink : win.outlineVar
                                    }
                                    contentItem: Text { text: sw.modelData === "" ? "×" : ""; color: win.variant; font.pixelSize: 15; horizontalAlignment: Text.AlignHCenter; verticalAlignment: Text.AlignVCenter }
                                }
                            }
                        }
                        RowLayout {
                            Layout.fillWidth: true; spacing: 8
                            Field { id: ncField; label: "Свой цвет (#rrggbb)"; text: win.profile.nameColor || "" }
                            SmallPill { text: "OK"; onClicked: backend.setNameColor(ncField.text) }
                        }
                        Pill { text: "Сохранить"; onClicked: backend.saveProfile(pfn.text, pln.text, pun.text, pbio.text, pbd.text) }
                        Pill { flat: true; text: "Отмена"; onClicked: { profileSheet.fill(); profileSheet.editing = false } }
                    }
                }
            }
        }
        function fill() {
            const p = win.profile
            pfn.text = p.first || ""; pln.text = p.last || ""; pun.text = p.username || ""; pbio.text = p.bio || ""; pbd.text = p.birthday || ""
        }
    }

    // ---------- подарки (gifts.js веб-версии) ----------
    property var gifts: []
    property var gift: ({})
    property var shop: []
    property real pixels: 0
    property int giftsCount: 0
    function num(n) { return Number(n || 0).toLocaleString(Qt.locale("ru_RU"), "f", 0) }
    function px(n) { return n > 0 ? num(n) + " px" : "Бесплатно" }
    function media(u) { return !u ? "" : u.startsWith("/") ? backend.base + u : u }
    function isSym(t) { return /^[a-z0-9_]+$/.test(t || "") }
    function loadGifts() { if (profile.id !== undefined) backend.call("GET", "gifts/user/" + profile.id, "") }
    function openGift(g) { gift = g; giftSheet.open() }
    function openShop() {
        shop = []
        shopTo.text = !profile.own && profile.id > 0 ? (profile.username ? "@" + profile.username : String(profile.id)) : ""
        shopNote.clear(); shopAnon.checked = false
        backend.call("GET", "gifts", ""); backend.call("GET", "pixels", "")
        shopSheet.open()
    }
    function giftAction(name, body) { backend.call("POST", "gifts/owned/" + gift.id + "/" + name, body ? JSON.stringify(body) : "") }
    function exchangeValue(g) {
        const p = g.price_paid || 0
        return g.exchange_value !== undefined && g.exchange_value !== null ? g.exchange_value : Math.max(0, Math.min(p - 1, Math.round(p * 0.85)))
    }
    function timeLeft(until) {
        const s = Math.max(0, Math.floor(until - Date.now() / 1000)), d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60)
        return d > 0 ? d + " дн. " + h + " ч." : h > 0 ? h + " ч. " + m + " мин." : Math.max(1, m) + " мин."
    }
    function giftRows(g) {
        const rows = []
        if (g.owner) rows.push(["Владелец", g.owner.name || "?"])
        if (!g.is_nft) rows.push(["От кого", g.sender ? g.sender.name + (g.anonymous ? " (скрыто от других)" : "") : "Анонимно"])
        if (g.is_nft) {
            for (const [label, t] of [["Модель", g.model], ["Символ", g.symbol], ["Фон", g.backdrop]])
                if (t) rows.push([label, t.name + (t.pct ? "  " + t.pct : "")])
        }
        if (g.kind !== "regular" && g.issued !== undefined)
            rows.push(["Тираж", g.total_supply > 0 ? num(g.issued) + " из " + num(g.total_supply) + " выдано" : "Выдано: " + num(g.issued)])
        rows.push(["Value", px(g.price_paid)])
        if (g.note) rows.push(["Сообщение", g.note])
        return rows
    }

    component GiftArt: Item {
        id: ga
        property var g: ({})
        property int size: 76
        readonly property string image: win.media(g.image)
        implicitWidth: size; implicitHeight: size
        Image { anchors.fill: parent; visible: ga.image !== ""; source: ga.image; fillMode: Image.PreserveAspectFit; sourceSize.width: 320; asynchronous: true }
        Icon { anchors.centerIn: parent; visible: ga.image === "" && win.isSym(ga.g.icon); sym: visible ? ga.g.icon : ""; size: ga.size * 0.65; filled: true; tint: ga.g.is_nft ? "white" : win.primary }
        Text { anchors.centerIn: parent; visible: ga.image === "" && !win.isSym(ga.g.icon); text: ga.g.icon || "🎁"; textFormat: Text.PlainText; font.pixelSize: ga.size * 0.6 }
    }

    // радиальный фон NFT с узором из символов
    component GiftBack: Item {
        id: gb
        property var g: ({})
        property real patScale: 1
        property real corner: 16
        property color plain: win.cont
        readonly property bool nft: g.is_nft === true && !!g.backdrop
        clip: true
        Shape {
            anchors.fill: parent; preferredRendererType: Shape.CurveRenderer
            ShapePath {
                strokeWidth: -1; strokeColor: "transparent"
                fillGradient: RadialGradient {
                    centerX: gb.width / 2; centerY: gb.height * 0.42; focalX: centerX; focalY: centerY
                    centerRadius: Math.max(gb.width, gb.height) * 0.65
                    GradientStop { position: 0; color: gb.nft ? gb.g.backdrop.color1 : gb.plain }
                    GradientStop { position: 1; color: gb.nft ? (gb.g.backdrop.color2 || gb.g.backdrop.color1) : gb.plain }
                }
                PathSvg {
                    path: { const w = gb.width, h = gb.height, r = Math.min(gb.corner, w / 2, h / 2)
                            return `M${r} 0H${w - r}A${r} ${r} 0 0 1 ${w} ${r}V${h - r}A${r} ${r} 0 0 1 ${w - r} ${h}H${r}A${r} ${r} 0 0 1 0 ${h - r}V${r}A${r} ${r} 0 0 1 ${r} 0Z` }
                }
            }
        }
        Repeater {
            model: gb.nft && gb.g.symbol ? [[-125,-72,-18,22],[-68,-92,14,20],[0,-102,-8,18],[70,-92,20,20],[126,-70,-16,22],[-142,-8,16,20],[-86,-28,-22,24],[86,-28,22,24],[142,-8,-14,20],[-122,52,-12,22],[-66,76,18,20],[66,76,-18,20],[122,52,14,22],[0,92,8,18]] : []
            Item {
                id: pi
                required property var modelData
                readonly property var sym: gb.g.symbol
                readonly property string image: win.media(sym.image)
                width: Math.round(modelData[3] * gb.patScale); height: width
                x: gb.width / 2 + modelData[0] * gb.patScale - width / 2
                y: gb.height / 2 + modelData[1] * gb.patScale - height / 2
                rotation: modelData[2]; opacity: 0.28
                Image { anchors.fill: parent; visible: pi.image !== ""; source: pi.image; fillMode: Image.PreserveAspectFit; sourceSize.width: 64 }
                Icon { anchors.centerIn: parent; visible: pi.image === "" && win.isSym(pi.sym.icon); sym: visible ? pi.sym.icon : ""; size: pi.width; tint: "black" }
                Text { anchors.centerIn: parent; visible: pi.image === "" && !win.isSym(pi.sym.icon); text: pi.sym.icon || "★"; textFormat: Text.PlainText; color: "black"; font.pixelSize: pi.width }
            }
        }
    }

    component Tag: Rectangle {
        property alias text: tagText.text
        implicitWidth: tagText.implicitWidth + 12; implicitHeight: 18; radius: 9; color: "#99000000"
        Text { id: tagText; anchors.centerIn: parent; textFormat: Text.PlainText; color: "white"; font.pixelSize: 10; font.weight: Font.DemiBold }
    }

    component GiftThumb: AbstractButton {
        id: gt
        property var g: ({})
        property int size: 72
        property real patScale: 0.27
        hoverEnabled: true
        implicitWidth: size; implicitHeight: size
        opacity: g.visible === false ? 0.5 : 1
        scale: hovered ? 1.04 : 1
        contentItem: Item {
            GiftBack { anchors.fill: parent; g: gt.g; patScale: gt.patScale; corner: 14 }
            GiftArt { anchors.centerIn: parent; g: gt.g; size: gt.size * 0.72 }
            Tag { anchors.top: parent.top; anchors.right: parent.right; anchors.margins: 4; visible: gt.g.is_nft === true && !!gt.g.serial_num; text: "#" + gt.g.serial_num }
        }
    }

    Sheet {
        id: giftListSheet
        title: "Подарки · " + (win.profile.name || "")
        Pill { text: "+ Подарить"; onClicked: { giftListSheet.close(); win.openShop() } }
        Text {
            Layout.fillWidth: true; visible: win.gifts.length === 0; wrapMode: Text.Wrap; color: win.variant
            text: win.profile.own ? "У вас пока нет подарков. Нажмите «+ Подарить», чтобы открыть магазин." : "У пользователя пока нет видимых подарков."
        }
        GridLayout {
            id: giftGrid
            Layout.fillWidth: true; columns: Math.max(2, Math.floor(width / 120)); rowSpacing: 12; columnSpacing: 10
            Repeater {
                model: win.gifts
                ColumnLayout {
                    id: tile
                    required property var modelData
                    Layout.alignment: Qt.AlignTop; spacing: 4
                    GiftThumb { Layout.alignment: Qt.AlignHCenter; g: tile.modelData; size: 112; patScale: 0.34; onClicked: win.openGift(tile.modelData) }
                    Text { Layout.fillWidth: true; Layout.preferredWidth: 1; horizontalAlignment: Text.AlignHCenter; elide: Text.ElideRight; textFormat: Text.PlainText; text: tile.modelData.title || ""; color: win.ink; font.pixelSize: 13 }
                    Text { Layout.alignment: Qt.AlignHCenter; visible: tile.modelData.visible === false; text: "Скрыт"; color: win.variant; font.pixelSize: 11 }
                }
            }
        }
    }

    Sheet {
        id: shopSheet
        title: "Магазин подарков"
        RowLayout {
            Layout.fillWidth: true
            Text { Layout.fillWidth: true; text: "Ваш баланс:"; color: win.ink }
            Text { text: win.pxFmt(win.pixelsStr) + " px"; color: win.primary; font.weight: Font.DemiBold }
        }
        Field { id: shopTo; label: "Кому (ID, @username или +номер)" }
        Field { id: shopNote; label: "Сообщение (необязательно)"; maximumLength: 100 }
        Check { id: shopAnon; text: "Скрыть моё имя (анонимно)" }
        Text { Layout.fillWidth: true; visible: win.shop.length === 0; text: "Доступных подарков пока нет"; color: win.variant }
        GridLayout {
            Layout.fillWidth: true; columns: Math.max(2, Math.floor(width / 130)); rowSpacing: 14; columnSpacing: 10
            Repeater {
                model: win.shop
                ColumnLayout {
                    id: ware
                    required property var modelData
                    readonly property bool soldOut: modelData.total_supply > 0 && modelData.issued >= modelData.total_supply
                    Layout.alignment: Qt.AlignTop; spacing: 4; opacity: soldOut ? 0.5 : 1
                    GiftThumb { Layout.alignment: Qt.AlignHCenter; g: ({ image: ware.modelData.image, icon: ware.modelData.icon }); size: 104; enabled: false }
                    Text { Layout.fillWidth: true; Layout.preferredWidth: 1; horizontalAlignment: Text.AlignHCenter; elide: Text.ElideRight; textFormat: Text.PlainText; text: ware.modelData.title || ""; color: win.ink; font.pixelSize: 13 }
                    Text {
                        Layout.alignment: Qt.AlignHCenter; visible: ware.modelData.kind === "collectible"; color: win.variant; font.pixelSize: 11
                        text: ware.modelData.total_supply > 0 ? Math.max(0, ware.modelData.total_supply - ware.modelData.issued) + " / " + ware.modelData.total_supply : "Выдано: " + ware.modelData.issued
                    }
                    Text { Layout.alignment: Qt.AlignHCenter; text: win.px(ware.modelData.price); color: win.primary; font.pixelSize: 12 }
                    SmallPill {
                        Layout.alignment: Qt.AlignHCenter; enabled: !ware.soldOut; text: ware.soldOut ? "Распродан" : "Подарить"
                        onClicked: {
                            const to = shopTo.text.trim(), w = ware.modelData
                            if (to === "") { snack.show("Укажи получателя"); return }
                            win.ask("Отправить подарок?", "«" + w.title + "» для " + to + " — " + win.px(w.price), () =>
                                backend.call("POST", "gifts/send", JSON.stringify({ gift_id: w.id, to: to, anonymous: shopAnon.checked, note: shopNote.text })))
                        }
                    }
                }
            }
        }
    }

    Sheet {
        id: giftSheet
        readonly property var g: win.gift
        readonly property bool nft: g.is_nft === true
        readonly property real left: (g.exchange_until || 0) - Date.now() / 1000
        title: ""
        Item {
            Layout.fillWidth: true; implicitHeight: 250
            GiftBack { anchors.fill: parent; g: giftSheet.g; corner: 20 }
            Column {
                anchors.centerIn: parent; spacing: 6; width: parent.width - 24
                GiftArt { anchors.horizontalCenter: parent.horizontalCenter; g: giftSheet.g; size: 128 }
                Text {
                    width: parent.width; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap; textFormat: Text.PlainText
                    text: (giftSheet.g.title || "") + (giftSheet.nft && giftSheet.g.serial_num ? " #" + win.num(giftSheet.g.serial_num) : "")
                    color: giftSheet.nft ? "white" : win.ink; font.pixelSize: 22; font.weight: Font.DemiBold
                }
                Text {
                    width: parent.width; horizontalAlignment: Text.AlignHCenter; textFormat: Text.PlainText
                    text: giftSheet.g.released_by ? "released by @" + giftSheet.g.released_by.username
                        : giftSheet.nft ? "NFT · Коллекционный" : giftSheet.g.kind === "collectible" ? "Коллекционный подарок" : "Обычный подарок"
                    color: giftSheet.nft ? "#ddffffff" : win.variant; font.pixelSize: 12
                }
            }
        }
        Rectangle {
            Layout.fillWidth: true; implicitHeight: table.implicitHeight + 8; radius: 16; color: "transparent"; border.color: win.outlineVar
            ColumnLayout {
                id: table
                x: 14; y: 4; width: parent.width - 28; spacing: 0
                Repeater {
                    model: giftSheet.opened ? win.giftRows(giftSheet.g) : []
                    RowLayout {
                        id: cell
                        required property var modelData
                        Layout.fillWidth: true; Layout.topMargin: 8; Layout.bottomMargin: 8; spacing: 12
                        Text { Layout.preferredWidth: 90; Layout.alignment: Qt.AlignTop; text: cell.modelData[0]; color: win.variant; font.pixelSize: 13 }
                        Text { Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText; text: cell.modelData[1]; color: win.ink; font.pixelSize: 14 }
                    }
                }
            }
        }
        Pill {
            visible: giftSheet.g.mine === true && giftSheet.g.kind === "collectible" && !giftSheet.nft && giftSheet.g.upgrades_ready === true
            text: "Улучшить в NFT (" + win.px(giftSheet.g.upgrade_price) + ")"
            onClicked: win.ask("Улучшить в NFT?", "Стоимость: " + win.px(giftSheet.g.upgrade_price), () => win.giftAction("upgrade"))
        }
        Text {
            Layout.fillWidth: true; visible: giftSheet.g.mine === true && giftSheet.g.kind === "collectible" && !giftSheet.nft && giftSheet.g.upgrades_ready !== true
            text: "Улучшение в NFT станет доступно позже."; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap; color: win.variant
        }
        Pill {
            visible: giftSheet.g.mine === true && giftSheet.nft; text: "Передать другому человеку"
            onClicked: { transferTo.clear(); transferSheet.open() }
        }
        Pill {
            readonly property real value: win.exchangeValue(giftSheet.g)
            visible: giftSheet.g.mine === true && !giftSheet.nft && value > 0 && giftSheet.left > 0
            text: "Обменять на " + win.num(value) + " px (" + win.timeLeft(giftSheet.g.exchange_until) + ")"
            onClicked: win.ask("Обменять подарок?", "Вы получите " + win.num(value) + " Pixels. Подарок «" + giftSheet.g.title + "» будет удалён.", () => win.giftAction("exchange"))
        }
        Pill {
            visible: giftSheet.g.mine === true; flat: true
            text: giftSheet.g.visible ? "Скрыть из профиля" : "Показать в профиле"
            onClicked: win.giftAction("visibility", { visible: !giftSheet.g.visible })
        }
        Pill {
            flat: true; text: "Скопировать ссылку"
            onClicked: {
                const g = giftSheet.g
                const name = String((g.is_nft && g.model ? g.title + g.model.name : g.title) || "").replace(/[^A-Za-z0-9]/g, "") || "Gift"
                backend.copy(backend.base + "/nft/" + (g.slug || name + "-" + (g.is_nft ? g.serial_num : g.issued_num || g.id)))
            }
        }
    }

    Sheet {
        id: transferSheet
        title: "Передать NFT"
        Field { id: transferTo; label: "Кому: ID, @username или телефон" }
        Pill {
            text: "Далее"; enabled: transferTo.text.trim() !== ""
            onClicked: {
                const to = transferTo.text.trim()
                transferSheet.close()
                win.ask("Передать NFT?", "«" + win.gift.title + "» будет передан " + to + ". Отменить это нельзя.", () => win.giftAction("transfer", { to: to }))
            }
        }
    }

    Connections {
        target: backend
        function onGiftsChanged() { if (profileSheet.opened) win.loadGifts() }
        function onApiDone(tag, json) {
            const [method, path] = tag.split(" ")
            if (path !== "pixels" && !/^gifts(\/|$)/.test(path)) return
            const d = JSON.parse(json)
            if (tag === "GET gifts/user/" + win.profile.id) { win.gifts = d; win.giftsCount = d.filter(g => g.visible).length }
            else if (tag === "GET gifts") win.shop = d
            else if (tag === "GET pixels") win.pixelsStr = String(d.balance_str || d.balance || 0)
            else if (tag === "POST gifts/send") {
                snack.show("🎁 Подарок отправлен!"); shopSheet.close(); win.loadGifts()
                if (d.owned && d.owned.mine) win.openGift(d.owned)
            } else if (method === "POST") {
                const action = path.split("/").pop()
                if (action === "upgrade") { win.gift = d.owned; snack.show("✨ Улучшено в NFT #" + d.owned.serial_num) }
                else if (action === "visibility") { win.gift = d; snack.show(d.visible ? "Подарок показан в профиле" : "Подарок скрыт") }
                else if (action === "transfer") { giftSheet.close(); snack.show("NFT передан → " + (d.to_name || "получателю")) }
                else if (action === "exchange") { giftSheet.close(); snack.show("Обменяно! +" + win.num(d.received) + " px") }
                win.loadGifts()
            }
        }
    }

    // ---------- Pixels (lazy-pixels.js веб-версии) ----------
    property string pixelsStr: "0"
    function pxFmt(v) { return String(v === undefined || v === null ? 0 : v).replace(/\B(?=(\d{3})+(?!\d))/g, "\u00a0") }
    // цвет по числу: тот же хеш, что в вебе, поэтому цвета совпадают
    function pxColor(s) {
        let a = 0x811c9dc5, b = 0x9e3779b1
        for (let i = 0; i < s.length; i++) {
            const c = s.charCodeAt(i)
            a = Math.imul(a ^ c, 16777619) >>> 0
            b = Math.imul(b ^ (c + i * 31), 0x85ebca6b) >>> 0
            b = (b ^ (b >>> 13)) >>> 0
        }
        b ^= b >>> 15; b = Math.imul(b, 0x2c1b3c6d) >>> 0; b ^= b >>> 12
        const h = b >>> 0
        return Qt.hsla((h % 36000) / 36000, (62 + h % 27) / 100, (54 + (h >>> 8) % 11) / 100, 1)
    }

    component PxIcon: Row {
        property int size: 14
        Repeater {
            model: ["#ff3b3b", "#2ee66b", "#2f7bff"]
            Rectangle { required property string modelData; width: size / 3; height: size; color: modelData }
        }
    }

    component PxCube: Canvas {
        id: cv
        property color tone
        property real rx: -24
        property real ry: 34
        property real velX: 0
        property real velY: 0.30
        property real clock: 0
        property point last
        property var orbs: []
        property var lockedFlick: null
        onToneChanged: requestPaint()
        onRxChanged: requestPaint()
        onRyChanged: requestPaint()

        function hexRgb(col) { return [Math.round(col.r * 255), Math.round(col.g * 255), Math.round(col.b * 255)] }
        function clamp255(v) { return Math.max(0, Math.min(255, Math.round(v))) }
        function rgba(r, g, b, a) { return `rgba(${clamp255(r)},${clamp255(g)},${clamp255(b)},${a.toFixed(3)})` }

        function findFlick() {
            let p = cv.parent
            while (p) {
                if (p.flicking !== undefined && p.interactive !== undefined) return p
                p = p.parent
            }
            return null
        }

        FrameAnimation {
            running: cv.visible && cfg.anim && pixelsSheet.opened && win.visible
            onTriggered: {
                const dt = Math.min(0.05, frameTime)
                const k = dt * 60
                cv.clock += dt
                if (!drag.pressed) {
                    cv.ry += cv.velY * k
                    cv.rx += cv.velX * k
                    cv.velX *= Math.pow(0.91, k)
                    cv.velY = cv.velY * Math.pow(0.955, k) + 0.25 * (1 - Math.pow(0.955, k))
                    cv.rx = Math.max(-78, Math.min(78, cv.rx))
                }
                for (const p of cv.orbs) {
                    p.ang += p.spd * dt
                    p.bob += dt * p.bspd
                    p.tw += dt * p.tspd
                }
                cv.requestPaint()
            }
        }

        Component.onCompleted: {
            const pal = [
                [255,70,100],[255,175,40],[255,235,65],[56,245,130],
                [35,215,255],[85,145,255],[185,110,255],[255,95,215],[255,255,255]
            ]
            orbs = Array.from({length: 150}, (_, i) => {
                const kind = i % 5 === 0 ? 2 : (i % 2 === 0 ? 1 : 0) // 2=большой glow, 1=пиксель, 0=пыль
                return {
                    kind,
                    ang: Math.random() * Math.PI * 2,
                    rad: kind === 0 ? (60 + Math.random() * 145) : (64 + Math.random() * 128),
                    yOff: (Math.random() - 0.5) * 145,
                    spd: (Math.random() < 0.5 ? 1 : -1) * (kind === 0 ? (0.12 + Math.random() * 0.35) : (0.28 + Math.random() * 0.8)),
                    bob: Math.random() * 6.28,
                    bspd: 0.7 + Math.random() * 1.8,
                    tw: Math.random() * 6.28,
                    tspd: 1.5 + Math.random() * 3.0,
                    size: kind === 2 ? (3.2 + Math.random() * 3.6) : kind === 1 ? (1.8 + Math.random() * 2.8) : (1.0 + Math.random() * 1.4),
                    col: pal[i % pal.length],
                }
            })
        }

        onPaint: {
            const g = getContext("2d")
            const W = width, H = height
            const cx = W / 2
            const floatY = Math.sin(clock * 1.55) * 5.0
            const cy = H * 0.45 + floatY
            const [tr, tg, tb] = hexRgb(tone)
            g.clearRect(0, 0, W, H)

            // 1. Объёмный RTX bloom и контровые ореолы
            const aura = g.createRadialGradient(cx, cy, 8, cx, cy, 185)
            aura.addColorStop(0, rgba(tr, tg, tb, 0.46))
            aura.addColorStop(0.32, rgba(tr, tg, tb, 0.18))
            aura.addColorStop(0.68, "rgba(40,120,255,0.06)")
            aura.addColorStop(1, "rgba(0,0,0,0)")
            g.fillStyle = aura; g.fillRect(0, 0, W, H)

            const rimL = g.createRadialGradient(cx - 110, cy - 35, 4, cx - 110, cy - 35, 115)
            rimL.addColorStop(0, "rgba(35,220,255,0.18)"); rimL.addColorStop(1, "rgba(0,0,0,0)")
            g.fillStyle = rimL; g.fillRect(0, 0, W, H)

            const rimR = g.createRadialGradient(cx + 110, cy + 12, 4, cx + 110, cy + 12, 115)
            rimR.addColorStop(0, "rgba(255,65,190,0.15)"); rimR.addColorStop(1, "rgba(0,0,0,0)")
            g.fillStyle = rimR; g.fillRect(0, 0, W, H)

            // 2. Отражающий студийный пол с перспективой, сеткой и каустиком
            const floorY = H * 0.85
            const fg = g.createLinearGradient(0, floorY - 24, 0, H)
            fg.addColorStop(0, "rgba(255,255,255,0)")
            fg.addColorStop(0.35, rgba(tr, tg, tb, 0.14))
            fg.addColorStop(1, "rgba(0,0,0,0.38)")
            g.fillStyle = fg; g.fillRect(0, floorY - 24, W, H - floorY + 24)

            g.strokeStyle = rgba(tr, tg, tb, 0.16); g.lineWidth = 1
            for (let i = -5; i <= 5; i++) {
                g.beginPath(); g.moveTo(cx + i * 16, floorY - 12); g.lineTo(cx + i * 68, H + 12); g.stroke()
            }
            for (let j = 0; j < 4; j++) {
                const py = floorY - 8 + j * j * 4.5 + 3 * j
                g.beginPath(); g.moveTo(0, py); g.lineTo(W, py); g.stroke()
            }

            const shScale = 1 - floatY * 0.018
            g.save()
            g.translate(cx, floorY + 2)
            g.scale(1.65 * shScale, 0.30 * shScale)
            const sh = g.createRadialGradient(0, 0, 4, 0, 0, 62)
            sh.addColorStop(0, rgba(tr, tg, tb, 0.58))
            sh.addColorStop(0.4, "rgba(0,0,0,0.5)")
            sh.addColorStop(1, "rgba(0,0,0,0)")
            g.fillStyle = sh
            g.beginPath(); g.arc(0, 0, 62, 0, Math.PI * 2); g.fill()
            g.restore()

            // 3. 3D-матрица и свет
            const ax = rx * Math.PI / 180, ay = ry * Math.PI / 180
            const cax = Math.cos(ax), sax = Math.sin(ax), cay = Math.cos(ay), say = Math.sin(ay)
            const dist = 540
            const turn = v => {
                const x1 = v[0] * cay + v[2] * say
                const z1 = -v[0] * say + v[2] * cay
                return [x1, v[1] * cax + z1 * sax, -v[1] * sax + z1 * cax]
            }
            const norm3 = v => { const l = Math.hypot(v[0], v[1], v[2]) || 1; return [v[0]/l, v[1]/l, v[2]/l] }
            const dot = (a, b) => a[0]*b[0] + a[1]*b[1] + a[2]*b[2]
            const Lkey = norm3([-0.52, -0.68, 0.72])
            const Lfill = norm3([0.85, -0.15, 0.45])
            const Lrim = norm3([0.2, 0.75, -0.5])
            const Hkey = norm3([Lkey[0], Lkey[1], Lkey[2] + 1])
            const Hfill = norm3([Lfill[0], Lfill[1], Lfill[2] + 1])
            const proj = p => { const k = dist / (dist - p[2]); return [cx + p[0] * k, cy + p[1] * k, p[2], k] }

            const drawOrbs = front => {
                for (const p of orbs) {
                    const ox = Math.cos(p.ang) * p.rad
                    const oz = Math.sin(p.ang) * p.rad
                    if ((oz >= 0) !== front) continue
                    const oy = p.yOff + Math.sin(p.bob) * 9
                    const pr = proj([ox, oy, oz])
                    const twinkle = 0.72 + 0.28 * Math.sin(p.tw)
                    const depthA = Math.max(0.14, Math.min(1, (oz + 165) / 300)) * twinkle
                    const r = p.size * pr[3]
                    if (p.kind === 2) {
                        const gr = g.createRadialGradient(pr[0], pr[1], 0, pr[0], pr[1], r * 3.4)
                        gr.addColorStop(0, rgba(p.col[0], p.col[1], p.col[2], 0.92 * depthA))
                        gr.addColorStop(0.32, rgba(p.col[0], p.col[1], p.col[2], 0.34 * depthA))
                        gr.addColorStop(1, "rgba(0,0,0,0)")
                        g.fillStyle = gr
                        g.beginPath(); g.arc(pr[0], pr[1], r * 3.4, 0, Math.PI * 2); g.fill()
                    }
                    g.fillStyle = rgba(p.col[0], p.col[1], p.col[2], (p.kind === 0 ? 0.65 : 0.96) * depthA)
                    g.fillRect(pr[0] - r * 0.5, pr[1] - r * 0.5, r, r)
                }
            }

            // 4. Частицы позади куба
            drawOrbs(false)

            // 5. Куб с ТОЧНЫМ perspective back-face culling (никаких торчащих граней!)
            const half = 47
            const faces = [
                [[0,0,1],[1,0,0],[0,1,0]], [[0,0,-1],[-1,0,0],[0,1,0]],
                [[1,0,0],[0,0,-1],[0,1,0]], [[-1,0,0],[0,0,1],[0,1,0]],
                [[0,-1,0],[1,0,0],[0,0,1]], [[0,1,0],[1,0,0],[0,0,-1]],
            ]
            const visibleFaces = []
            for (const f of faces) {
                const tn = turn(f[0])
                const fc = turn([f[0][0]*half, f[0][1]*half, f[0][2]*half])
                const toCam = norm3([-fc[0], -fc[1], dist - fc[2]])
                const facing = dot(tn, toCam)
                if (facing <= 0.02) continue
                visibleFaces.push({ n: f[0], u: f[1], v: f[2], tn, cz: fc[2], facing })
            }
            visibleFaces.sort((a, b) => a.cz - b.cz)

            const stripeCols = [[255,62,74], [48,240,122], [58,136,255]]
            for (const f of visibleFaces) {
                const tn = f.tn
                const diffKey = Math.max(0, dot(tn, Lkey))
                const diffFill = Math.max(0, dot(tn, Lfill))
                const diffRim = Math.max(0, dot(tn, Lrim))
                const specKey = Math.pow(Math.max(0, dot(tn, Hkey)), 36)
                const specBroad = Math.pow(Math.max(0, dot(tn, Hkey)), 8)
                const specFill = Math.pow(Math.max(0, dot(tn, Hfill)), 20)
                const fresnel = Math.pow(1 - Math.max(0, f.facing), 2.5)

                const pt = (i, j) => proj(turn([0,1,2].map(m => (f.n[m] + f.u[m]*i + f.v[m]*j) * half)))
                const drawQuad = (q, fill, stroke, lw) => {
                    g.beginPath()
                    g.moveTo(q[0][0], q[0][1]); g.lineTo(q[1][0], q[1][1])
                    g.lineTo(q[2][0], q[2][1]); g.lineTo(q[3][0], q[3][1])
                    g.closePath()
                    if (fill) { g.fillStyle = fill; g.fill() }
                    if (stroke) { g.strokeStyle = stroke; g.lineWidth = lw || 1; g.stroke() }
                }

                const c0 = pt(-1, -1), c1 = pt(1, -1), c2 = pt(1, 1), c3 = pt(-1, 1)
                const baseR = tr * (0.24 + 0.72 * diffKey) + 40 * diffFill + 180 * diffRim * 0.28 + 255 * specBroad * 0.24
                const baseG = tg * (0.24 + 0.72 * diffKey) + 190 * diffFill * 0.35 + 80 * diffRim * 0.22 + 255 * specBroad * 0.24
                const baseB = tb * (0.24 + 0.72 * diffKey) + 255 * diffFill * 0.45 + 220 * diffRim * 0.3 + 255 * specBroad * 0.24
                const fGrad = g.createLinearGradient(c0[0], c0[1], c2[0], c2[1])
                fGrad.addColorStop(0, rgba(baseR + 40, baseG + 40, baseB + 48, 0.97))
                fGrad.addColorStop(0.55, rgba(baseR, baseG, baseB, 0.95))
                fGrad.addColorStop(1, rgba(baseR * 0.62, baseG * 0.62, baseB * 0.70, 0.97))
                drawQuad([c0, c1, c2, c3], fGrad, rgba(255, 255, 255, 0.16 + fresnel * 0.55), 1.1)

                const gap = 0.055
                for (let col = 0; col < 3; col++) {
                    const sc = stripeCols[col]
                    const u0 = -1 + col * (2/3) + gap, u1 = -1 + (col + 1) * (2/3) - gap
                    for (let row = 0; row < 3; row++) {
                        const v0 = -1 + row * (2/3) + gap, v1 = -1 + (row + 1) * (2/3) - gap
                        const cell = [pt(u0, v0), pt(u1, v0), pt(u1, v1), pt(u0, v1)]
                        const pulse = 0.86 + 0.14 * Math.sin(clock * 2.8 + col * 1.4 + row * 0.9)
                        const cellR = (sc[0] * 0.48 + tr * 0.52) * (0.38 + 0.62 * diffKey) * pulse + 255 * specKey * 0.82 + 120 * specFill * 0.25
                        const cellG = (sc[1] * 0.48 + tg * 0.52) * (0.38 + 0.62 * diffKey) * pulse + 255 * specKey * 0.82 + 225 * specFill * 0.25
                        const cellB = (sc[2] * 0.48 + tb * 0.52) * (0.38 + 0.62 * diffKey) * pulse + 255 * specKey * 0.86 + 255 * specFill * 0.35
                        const cg = g.createLinearGradient(cell[0][0], cell[0][1], cell[2][0], cell[2][1])
                        cg.addColorStop(0, rgba(cellR + 30, cellG + 30, cellB + 36, 0.88))
                        cg.addColorStop(1, rgba(cellR * 0.72, cellG * 0.72, cellB * 0.78, 0.84))
                        drawQuad(cell, cg, rgba(255, 255, 255, 0.12 + fresnel * 0.25 + specKey * 0.6), 0.75)
                    }
                }

                const refShift = Math.sin(ay * 2 + ax) * 0.35
                const rb = g.createLinearGradient(c0[0], c0[1], c2[0], c2[1])
                rb.addColorStop(0, "rgba(255,255,255,0)")
                rb.addColorStop(Math.max(0.05, Math.min(0.95, 0.42 + refShift)), rgba(255, 255, 255, 0.09 + specBroad * 0.34))
                rb.addColorStop(Math.max(0.08, Math.min(0.98, 0.52 + refShift)), rgba(180, 230, 255, 0.05))
                rb.addColorStop(1, "rgba(255,255,255,0)")
                drawQuad([c0, c1, c2, c3], rb)

                if (fresnel > 0.14) {
                    drawQuad([c0, c1, c2, c3], null, rgba(tr + 95, tg + 95, tb + 115, fresnel * 0.68), 1.6)
                }

                if (specKey > 0.2) {
                    const sp = pt(-0.6, -0.6)
                    const sr = 12 + specKey * 18
                    const sg = g.createRadialGradient(sp[0], sp[1], 0, sp[0], sp[1], sr)
                    sg.addColorStop(0, rgba(255, 255, 255, Math.min(0.95, specKey)))
                    sg.addColorStop(0.35, rgba(tr + 120, tg + 120, tb + 140, specKey * 0.45))
                    sg.addColorStop(1, "rgba(0,0,0,0)")
                    g.fillStyle = sg; g.beginPath(); g.arc(sp[0], sp[1], sr, 0, Math.PI * 2); g.fill()
                }
            }

            // 6. Частицы перед кубом
            drawOrbs(true)
        }

        MouseArea {
            id: drag
            z: 10
            anchors.fill: parent
            acceptedButtons: Qt.LeftButton
            preventStealing: true
            cursorShape: pressed ? Qt.ClosedHandCursor : Qt.OpenHandCursor
            function unlock() {
                if (cv.lockedFlick) { cv.lockedFlick.interactive = true; cv.lockedFlick = null }
            }
            onPressed: mouse => {
                cv.last = Qt.point(mouse.x, mouse.y)
                cv.velX = 0; cv.velY = 0
                const fl = cv.findFlick()
                if (fl && fl.interactive) { cv.lockedFlick = fl; fl.interactive = false }
            }
            onPositionChanged: mouse => {
                if (!pressed) return
                const dx = mouse.x - cv.last.x
                const dy = mouse.y - cv.last.y
                cv.ry += dx * 0.85
                cv.rx = Math.max(-78, Math.min(78, cv.rx - dy * 0.85))
                cv.velY = dx * 0.8
                cv.velX = -dy * 0.6
                cv.last = Qt.point(mouse.x, mouse.y)
            }
            onReleased: unlock()
            onCanceled: unlock()
        }
    }

    Sheet {
        id: pixelsSheet
        property var st: ({})
        property var stats: ({})
        property var rows: []
        property string tab: "all"
        property string panel: ""
        property string txTag: ""
        property bool more: false
        property real bonusAt: 0
        property real now: 0
        readonly property int wait: Math.max(0, Math.ceil((bonusAt - now) / 1000))
        readonly property color tone: win.pxColor(win.pixelsStr)
        title: "Pixels"

        function start() {
            panel = ""; rows = []; st = ({}); win.pixelsStr = "0"; now = Date.now()
            open(); refresh()
        }
        function refresh() { backend.call("GET", "pixels", ""); load(true) }
        function load(reset) {
            if (reset) { rows = []; more = false }
            const before = rows.length ? rows[rows.length - 1].id : 0
            const path = "pixels/tx?kind=" + tab + "&before=" + before + "&limit=20"
            txTag = "GET " + path
            backend.call("GET", path, "")
        }
        function show_(name) {
            panel = panel === name ? "" : name
            if (panel === "stats") { stats = ({}); backend.call("GET", "pixels/stats", "") }
            if (panel === "send") {
                const p = backend.peer
                pxTo.text = p.type === "user" && p.canCall ? p.key.slice(2) : ""
                pxAmount.clear(); pxNote.clear()
            }
            if (panel === "grant") { pxTo.clear(); pxAmount.clear() }
        }
        function apply(d) {
            st = d
            win.pixelsStr = String(d.balance_str !== undefined && d.balance_str !== null ? d.balance_str : d.balance || 0)
            now = Date.now(); bonusAt = now + (d.bonus_wait || 0) * 1000
        }
        function title_(r) {
            const who = r.peer ? r.peer.name : ""
            if (r.kind === "gift") return (r.amount > 0 ? "Подарок от " : "Подарок для ") + (who || "пользователя")
            return ({gift_buy: "Покупка подарка", gift_upgrade: "Улучшение подарка в NFT", gift_exchange: "Обмен подарка на Pixels",
                     bonus: "Ежедневный бонус", admin: "Начисление от администрации"})[r.kind] || "Операция"
        }

        Timer { interval: 1000; repeat: true; running: pixelsSheet.opened; onTriggered: pixelsSheet.now = Date.now() }
        Connections {
            target: backend
            function onPixelsChanged() {
                if (pixelsSheet.opened) pixelsSheet.refresh()
                else if (shopSheet.opened) backend.call("GET", "pixels", "")
            }
            function onApiDone(tag, json) {
                if (!pixelsSheet.opened || tag.indexOf("pixels") < 0) return
                const d = JSON.parse(json)
                if (tag === "GET pixels") pixelsSheet.apply(d)
                else if (tag === "GET pixels/stats") pixelsSheet.stats = d
                else if (tag === pixelsSheet.txTag) { pixelsSheet.txTag = ""; pixelsSheet.rows = pixelsSheet.rows.concat(d); pixelsSheet.more = d.length === 20 }
                else if (tag === "POST pixels/bonus") { pixelsSheet.apply(d); pixelsSheet.load(true); snack.show("+" + win.pxFmt(d.bonus_amount) + " Pixels") }
                else if (tag === "POST pixels/send") {
                    snack.show("Отправлено " + win.pxFmt(pxAmount.text) + " Pixels → " + d.to_name)
                    pixelsSheet.panel = ""; pixelsSheet.apply(d); pixelsSheet.load(true)
                } else if (tag === "POST admin/pixels/grant") { snack.show("Выдано"); pxTo.clear(); pxAmount.clear(); pixelsSheet.refresh() }
            }
        }

        Rectangle {
            Layout.fillWidth: true; implicitHeight: 356; radius: 20
            gradient: Gradient {
                GradientStop { position: 0; color: Qt.tint("#0c0c16", Qt.alpha(pixelsSheet.tone, 0.3)) }
                GradientStop { position: 1; color: "#0c0c16" }
            }
            PxCube { width: parent.width; height: 248; clip: true; tone: pixelsSheet.tone; Behavior on tone { ColorAnimation { duration: win.ms(700) } } }
            Column {
                anchors { left: parent.left; right: parent.right; bottom: parent.bottom; margins: 14 }
                spacing: 4
                Text { anchors.horizontalCenter: parent.horizontalCenter; text: "PIXELS"; color: "white"; font.pixelSize: 15; font.weight: Font.DemiBold }
                Row {
                    anchors.horizontalCenter: parent.horizontalCenter; spacing: 10
                    Text { id: balText; width: Math.min(implicitWidth, pixelsSheet.availableWidth - 80); fontSizeMode: Text.HorizontalFit; minimumPixelSize: 14
                           text: win.pxFmt(win.pixelsStr); color: "white"; font.pixelSize: 44; font.weight: Font.DemiBold }
                    PxIcon { size: 26; anchors.verticalCenter: balText.verticalCenter }
                }
                Text { anchors.horizontalCenter: parent.horizontalCenter; text: String(pixelsSheet.tone).toUpperCase(); color: pixelsSheet.tone; font.pixelSize: 13; font.weight: Font.DemiBold }
            }
        }
        Pill { text: "Пополнить баланс"; onClicked: pixelsSheet.show_("topup") }
        Row_ { sym: "trending_up"; text: "Статистика"; onClicked: pixelsSheet.show_("stats") }
        Row_ { sym: "redeem"; text: "Подарить Pixels другу"; onClicked: pixelsSheet.show_("send") }
        Row_ { sym: "admin_panel_settings"; text: "Выдать Pixels (админ)"; visible: backend.my.id === 1; onClicked: pixelsSheet.show_("grant") }

        ColumnLayout {
            visible: pixelsSheet.panel === "topup"; spacing: 8
            Text { Layout.fillWidth: true; wrapMode: Text.Wrap; color: win.variant; text: "В MatSenger нет платёжной системы, поэтому баланс пополняется бесплатным бонусом раз в сутки и подарками от друзей." }
            Pill {
                readonly property int w: pixelsSheet.wait
                enabled: pixelsSheet.st.bonus_amount !== undefined && w === 0 && !backend.loading
                text: w > 0 ? "Следующий бонус через " + Math.floor(w / 3600) + ":" + String(Math.floor(w % 3600 / 60)).padStart(2, "0") + ":" + String(w % 60).padStart(2, "0")
                            : "Забрать +" + (pixelsSheet.st.bonus_amount || 50) + " Pixels"
                onClicked: backend.call("POST", "pixels/bonus", "")
            }
        }
        ColumnLayout {
            visible: pixelsSheet.panel === "stats"
            Repeater {
                model: [["Получено всего", "received"], ["Потрачено всего", "spent"], ["Операций", "count"], ["Подарков отправлено", "gifts_sent"], ["Подарков получено", "gifts_received"]]
                RowLayout {
                    required property var modelData
                    Text { Layout.fillWidth: true; text: modelData[0]; color: win.ink }
                    Text { text: pixelsSheet.stats[modelData[1]] === undefined ? "…" : win.pxFmt(pixelsSheet.stats[modelData[1]]); color: win.ink; font.bold: true }
                }
            }
        }
        ColumnLayout {
            visible: pixelsSheet.panel === "send" || pixelsSheet.panel === "grant"; spacing: 10
            Field { id: pxTo; label: "Кому (ID, @username или +номер)" }
            Field { id: pxAmount; label: "Сколько Pixels"; validator: RegularExpressionValidator { regularExpression: /[1-9][0-9]*/ } }
            Field { id: pxNote; label: "Комментарий (необязательно)"; maximumLength: 100; visible: pixelsSheet.panel === "send" }
            Pill {
                text: pixelsSheet.panel === "grant" ? "Выдать" : "Отправить"
                enabled: pxTo.text.trim() !== "" && pxAmount.text !== "" && !backend.loading
                onClicked: {
                    const to = pxTo.text.trim()
                    if (pixelsSheet.panel === "grant") backend.call("POST", "admin/pixels/grant", JSON.stringify({user: to, amount: pxAmount.text}))
                    else backend.call("POST", "pixels/send", JSON.stringify({to: to, amount: pxAmount.text, note: pxNote.text}))
                }
            }
        }

        Head { text: "Операции" }
        Choice { options: [["all", "Все"], ["in", "Входящие"], ["out", "Исходящие"]]; value: pixelsSheet.tab; onPicked: v => { pixelsSheet.tab = v; pixelsSheet.load(true) } }
        Repeater {
            model: pixelsSheet.rows
            RowLayout {
                id: tx
                required property var modelData
                Layout.fillWidth: true; spacing: 12
                Avatar { visible: !!tx.modelData.peer; size: 40; name: tx.modelData.peer ? tx.modelData.peer.name || "?" : ""; source: tx.modelData.peer ? win.media(tx.modelData.peer.avatar) : "" }
                PxIcon { visible: !tx.modelData.peer; size: 22; Layout.leftMargin: 9; Layout.rightMargin: 9 }
                ColumnLayout {
                    spacing: 0
                    Text { Layout.fillWidth: true; Layout.preferredWidth: 0; elide: Text.ElideRight; textFormat: Text.PlainText; text: pixelsSheet.title_(tx.modelData); color: win.ink; font.pixelSize: 15 }
                    Text { Layout.fillWidth: true; Layout.preferredWidth: 0; elide: Text.ElideRight; textFormat: Text.PlainText; color: win.variant; font.pixelSize: 12
                           text: new Date(tx.modelData.ts * 1000).toLocaleString(Qt.locale("ru_RU"), "d MMM, HH:mm") + (tx.modelData.note ? " · «" + tx.modelData.note + "»" : "") }
                }
                Text {
                    text: (tx.modelData.amount > 0 ? "+" : "−") + win.pxFmt(String(tx.modelData.amount_s !== undefined && tx.modelData.amount_s !== null ? tx.modelData.amount_s : tx.modelData.amount).replace("-", ""))
                    color: tx.modelData.amount > 0 ? "#2ea64d" : win.ink; font.weight: Font.DemiBold
                }
                PxIcon {}
            }
        }
        Text { visible: pixelsSheet.rows.length === 0 && pixelsSheet.txTag === ""; Layout.alignment: Qt.AlignHCenter; text: "Операций пока нет"; color: win.variant }
        Pill { flat: true; visible: pixelsSheet.more; text: "Показать ещё"; onClicked: { pixelsSheet.more = false; pixelsSheet.load(false) } }
    }

    Popup {
        id: channelSheet
        property string mode: "view"    // view | edit | link
        property var info: ({ id: 0, kind: "channel", title: "", username: "", about: "", subs: 0, joined: false, mine: false, linked: 0, linkedTitle: "", avatar: "" })
        parent: Overlay.overlay; anchors.centerIn: parent; modal: true; padding: 0
        width: Math.min(win.width - 24, Math.max(420, win.width * 0.4))
        height: Math.min(win.height - 24, 60 + (mode === "edit" ? chEditCol.implicitHeight : mode === "link" ? chLinkCol.implicitHeight : chViewCol.implicitHeight))
        Overlay.modal: Rectangle { color: "#52000000" }
        background: Rectangle { radius: 28; color: win.low; border.color: win.outlineVar }
        enter: Transition {
            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: win.ms(180) }
            NumberAnimation { property: "scale"; from: 0.96; to: 1; duration: win.ms(260); easing.type: Easing.OutCubic }
        }
        exit: Transition { NumberAnimation { property: "opacity"; to: 0; duration: win.ms(120) } }

        function fillEdit() {
            ceTitle.text = info.title || ""
            ceUser.text = info.username || ""
            ceAbout.text = info.about || ""
        }

        contentItem: ColumnLayout {
            spacing: 0
            RowLayout {
                Layout.fillWidth: true; Layout.topMargin: 12; Layout.leftMargin: 12; Layout.rightMargin: 12; spacing: 4
                IconBtn { visible: channelSheet.mode !== "view"; sym: win.ic.back; tip: "Назад"; onClicked: channelSheet.mode = "view" }
                Text {
                    Layout.fillWidth: true; Layout.leftMargin: 4
                    text: channelSheet.mode === "edit" ? "Редактирование"
                        : channelSheet.mode === "link" ? "Группа обсуждения" : ""
                    color: win.ink; font.pixelSize: 18; font.weight: Font.Medium
                }
                IconBtn { visible: channelSheet.info.mine === true && channelSheet.mode === "view"; sym: "edit"; tip: "Редактировать"; onClicked: { channelSheet.fillEdit(); channelSheet.mode = "edit" } }
                IconBtn { sym: "close"; tip: "Закрыть"; onClicked: channelSheet.close() }
            }

            // ПРОСМОТР
            ScrollView {
                id: chViewSv
                visible: channelSheet.mode === "view"
                Layout.fillWidth: true; Layout.fillHeight: true; contentWidth: availableWidth; clip: true
                ColumnLayout {
                    id: chViewCol
                    width: chViewSv.availableWidth; spacing: 0
                    Avatar {
                        Layout.alignment: Qt.AlignHCenter; Layout.topMargin: 4; Layout.bottomMargin: 12
                        size: 96; name: channelSheet.info.title || ""; source: channelSheet.info.avatar || ""
                    }
                    Text {
                        Layout.alignment: Qt.AlignHCenter; Layout.leftMargin: 20; Layout.rightMargin: 20
                        Layout.maximumWidth: chViewCol.width - 40
                        text: channelSheet.info.title || ""; textFormat: Text.PlainText; elide: Text.ElideRight
                        color: win.ink; font.pixelSize: 22; font.weight: Font.Medium
                    }
                    Text {
                        Layout.alignment: Qt.AlignHCenter; Layout.bottomMargin: 18
                        text: (channelSheet.info.subs || 0) + (channelSheet.info.kind === "group" ? " участников" : " подписчиков")
                        color: win.variant
                    }
                    Section {
                        ColumnLayout {
                            Layout.fillWidth: true; Layout.margins: 14; spacing: 10
                            visible: (channelSheet.info.username || "") !== ""
                            TextEdit {
                                Layout.fillWidth: true; readOnly: true; textFormat: TextEdit.PlainText
                                text: "@" + (channelSheet.info.username || "")
                                color: win.primary; font.pixelSize: 15; font.weight: Font.Medium
                                TapHandler { onTapped: backend.copy("@" + channelSheet.info.username) }
                                HoverHandler { cursorShape: Qt.PointingHandCursor }
                            }
                            Text { text: "Username (нажмите, чтобы скопировать)"; color: win.variant; font.pixelSize: 12 }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true; Layout.margins: 14; spacing: 2
                            visible: (channelSheet.info.about || "") !== ""
                            Text {
                                Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.StyledText
                                text: (channelSheet.info.about || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/(https?:\/\/[^\s<]+)/g, '<a href="$1">$1</a>').replace(/\n/g, "<br>")
                                color: win.ink; linkColor: win.primary; font.pixelSize: 15
                                onLinkActivated: url => win.followLink(url)
                                HoverHandler { cursorShape: parent.hoveredLink !== "" ? Qt.PointingHandCursor : Qt.ArrowCursor }
                            }
                            Text { text: "Описание"; color: win.variant; font.pixelSize: 12 }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true; Layout.margins: 14; spacing: 2
                            TextEdit {
                                Layout.fillWidth: true; readOnly: true; textFormat: TextEdit.PlainText
                                text: String(channelSheet.info.id || "")
                                color: win.primary; font.pixelSize: 15; font.family: "monospace"
                                TapHandler { onTapped: backend.copy(String(channelSheet.info.id)) }
                                HoverHandler { cursorShape: Qt.PointingHandCursor }
                            }
                            Text { text: "ID"; color: win.variant; font.pixelSize: 12 }
                        }
                        ProfRow {
                            visible: (channelSheet.info.linked || 0) > 0
                            sym: win.ic.chat
                            text: (channelSheet.info.kind === "channel" ? "Обсуждение: " : "Канал: ") + (channelSheet.info.linkedTitle || "")
                            onClicked: { channelSheet.close(); backend.openLinked() }
                        }
                    }
                    Pill {
                        visible: channelSheet.info.kind === "channel" && channelSheet.info.mine === true
                        flat: true
                        Layout.leftMargin: 12; Layout.rightMargin: 12; Layout.bottomMargin: 8
                        text: (channelSheet.info.linked || 0) > 0 ? "Сменить группу обсуждения" : "Привязать группу обсуждения"
                        onClicked: channelSheet.mode = "link"
                    }
                    Pill {
                        visible: channelSheet.info.mine !== true && channelSheet.info.joined !== true
                        Layout.leftMargin: 12; Layout.rightMargin: 12; Layout.bottomMargin: 16
                        text: channelSheet.info.kind === "group" ? "Вступить" : "Подписаться"
                        onClicked: { backend.join(); channelSheet.close() }
                    }
                    Pill {
                        visible: channelSheet.info.mine !== true && channelSheet.info.joined === true
                        flat: true
                        Layout.leftMargin: 12; Layout.rightMargin: 12; Layout.bottomMargin: 16
                        text: channelSheet.info.kind === "group" ? "Выйти из группы" : "Отписаться"
                        onClicked: {
                            const title = channelSheet.info.title
                            channelSheet.close()
                            win.ask("Выйти?", "«" + title + "»", () => backend.leave())
                        }
                    }
                    Item { implicitHeight: 8 }
                }
            }

            // РЕДАКТИРОВАНИЕ
            ScrollView {
                id: chEditSv
                visible: channelSheet.mode === "edit"
                Layout.fillWidth: true; Layout.fillHeight: true; contentWidth: availableWidth; clip: true
                ColumnLayout {
                    id: chEditCol
                    width: chEditSv.availableWidth; spacing: 14
                    ColumnLayout {
                        Layout.fillWidth: true; Layout.margins: 20; spacing: 14
                        Field { id: ceTitle; label: "Название"; maximumLength: 64 }
                        Field { id: ceUser; label: "Username (a-z, 0-9, _)" }
                        Field { id: ceAbout; label: "Описание"; maximumLength: 255 }
                        Pill {
                            text: "Сохранить"
                            enabled: ceTitle.text.trim() !== ""
                            onClicked: backend.saveChannel(channelSheet.info.id, ceTitle.text, ceUser.text, ceAbout.text)
                        }
                        Pill { flat: true; text: "Отмена"; onClicked: channelSheet.mode = "view" }
                    }
                }
            }

            // ПРИВЯЗКА ГРУППЫ ОБСУЖДЕНИЯ
            ScrollView {
                id: chLinkSv
                visible: channelSheet.mode === "link"
                Layout.fillWidth: true; Layout.fillHeight: true; contentWidth: availableWidth; clip: true
                ColumnLayout {
                    id: chLinkCol
                    width: chLinkSv.availableWidth; spacing: 8
                    readonly property var groups: channelSheet.opened && channelSheet.mode === "link" ? backend.myOwnedGroups() : []
                    ColumnLayout {
                        Layout.fillWidth: true; Layout.margins: 16; spacing: 6
                        Text {
                            Layout.fillWidth: true; wrapMode: Text.Wrap; color: win.variant; font.pixelSize: 13
                            text: "Выберите вашу группу, в которую будут дублироваться посты канала для комментариев:"
                        }
                        Repeater {
                            model: chLinkCol.groups
                            AbstractButton {
                                id: grow
                                required property var modelData
                                Layout.fillWidth: true; implicitHeight: 54; hoverEnabled: true
                                background: Rectangle { radius: 14; color: win.layer(win.ink, grow.hovered ? 0.08 : 0) }
                                onClicked: backend.linkGroup(channelSheet.info.id, modelData.id)
                                contentItem: RowLayout {
                                    spacing: 12
                                    Avatar { Layout.leftMargin: 8; size: 36; name: grow.modelData.name }
                                    ColumnLayout {
                                        Layout.fillWidth: true; spacing: 0
                                        Text { text: grow.modelData.name; textFormat: Text.PlainText; color: win.ink; font.weight: Font.Medium; elide: Text.ElideRight }
                                        Text { visible: (grow.modelData.username || "") !== ""; text: "@" + grow.modelData.username; color: win.variant; font.pixelSize: 12 }
                                    }
                                    Icon { Layout.rightMargin: 8; sym: channelSheet.info.linked === grow.modelData.id ? "check_circle" : "link"; tint: win.primary }
                                }
                            }
                        }
                        Text {
                            Layout.fillWidth: true; Layout.topMargin: 8; wrapMode: Text.Wrap
                            visible: chLinkCol.groups.length === 0
                            color: win.variant
                            text: "У вас пока нет ни одной своей группы. Создайте её через кнопку «Создать → Новая группа»."
                        }
                    }
                }
            }
        }
    }

    Popup {
        id: votersSheet
        property var options: []
        parent: Overlay.overlay; anchors.centerIn: parent; modal: true; padding: 18
        width: Math.min(440, win.width - 24)
        height: Math.min(540, win.height - 32)
        Overlay.modal: Rectangle { color: "#52000000" }
        background: Rectangle { radius: 28; color: win.low; border.color: win.outlineVar }
        enter: Transition {
            NumberAnimation { property: "opacity"; from: 0; to: 1; duration: win.ms(160) }
            NumberAnimation { property: "scale"; from: 0.92; to: 1; duration: win.ms(260); easing.type: Easing.OutBack }
        }
        exit: Transition { NumberAnimation { property: "opacity"; to: 0; duration: win.ms(120) } }

        contentItem: ColumnLayout {
            spacing: 10
            RowLayout {
                Layout.fillWidth: true
                Text { Layout.fillWidth: true; text: "Кто проголосовал"; color: win.ink; font.pixelSize: 21; font.weight: Font.Medium }
                IconBtn { sym: win.ic.close; tip: "Закрыть"; onClicked: votersSheet.close() }
            }
            ScrollView {
                id: vsv
                Layout.fillWidth: true; Layout.fillHeight: true; contentWidth: availableWidth; clip: true
                ColumnLayout {
                    width: vsv.availableWidth; spacing: 8
                    Repeater {
                        model: votersSheet.options
                        ColumnLayout {
                            id: vopt
                            required property var modelData
                            Layout.fillWidth: true; spacing: 4
                            Head { text: vopt.modelData.text + " · " + (vopt.modelData.voters || []).length }
                            Repeater {
                                model: vopt.modelData.voters || []
                                AbstractButton {
                                    id: vrow
                                    required property var modelData
                                    Layout.fillWidth: true; implicitHeight: 48; hoverEnabled: true
                                    background: Rectangle { radius: 14; color: win.layer(win.ink, vrow.hovered ? 0.08 : 0) }
                                    onClicked: {
                                        const uid = modelData.id
                                        votersSheet.close()
                                        backend.showUserProfile(uid)
                                    }
                                    contentItem: RowLayout {
                                        spacing: 12
                                        Avatar { Layout.leftMargin: 8; size: 34; name: vrow.modelData.name || ""; source: vrow.modelData.avatar || "" }
                                        Text { Layout.fillWidth: true; text: vrow.modelData.name || "User"; textFormat: Text.PlainText; elide: Text.ElideRight; color: win.ink; font.pixelSize: 14; font.weight: Font.Medium }
                                    }
                                }
                            }
                            Text {
                                visible: (vopt.modelData.voters || []).length === 0
                                Layout.leftMargin: 10; text: "Пока никто не выбрал этот вариант"
                                color: win.variant; font.pixelSize: 12
                            }
                        }
                    }
                }
            }
        }
    }

    Sheet {
        id: badgeSheet
        title: "Бейджи"
        Repeater {
            model: win.profile.badges || []
            RowLayout {
                id: br
                required property var modelData
                Layout.fillWidth: true; spacing: 14
                Icon { visible: br.modelData.image === ""; sym: br.modelData.icon; size: 40; filled: true; tint: win.primary }
                Avatar { visible: br.modelData.image !== ""; size: 40; source: br.modelData.image; color: "transparent" }
                ColumnLayout {
                    spacing: 0
                    Text { Layout.fillWidth: true; text: br.modelData.title; textFormat: Text.PlainText; wrapMode: Text.Wrap; color: win.ink; font.pixelSize: 15; font.weight: Font.DemiBold }
                    Text { Layout.fillWidth: true; text: br.modelData.about; textFormat: Text.PlainText; wrapMode: Text.Wrap; color: win.variant; font.pixelSize: 13 }
                }
            }
        }
    }

    Connections {
        target: backend
        function onChanged() { if (backend.page !== "main") win.closeAll() }
        function onPeerChanged() {
            if (backend.peer.key !== win.lastSent) { win.lastSent = backend.peer.key; win.selected = []; win.editing = null; input.clear(); emoPop.close(); msgMenu.close(); chatMenu.close(); confirm.close(); pollSheet.close(); forwardSheet.close() }
        }
        function onMessagesChanged() { history.reload() }
        function onSendFailed(text) { if (input.text === "") input.text = text }
        function onToast(text) { snack.show(text) }
        function onProfileReady(data) {
            win.profile = data; profileSheet.editing = false
            profileSheet.fill()
            win.gifts = []; win.giftsCount = data.giftsCount; win.loadGifts()
            profileSheet.open()
        }
        function onProfileChanged(data) { if (profileSheet.opened && win.profile.own) win.profile = data }
        function onVotersReady(data) { votersSheet.options = data.options || []; votersSheet.open() }
        function onChannelReady(data) { channelSheet.info = data; channelSheet.mode = "view"; channelSheet.open() }
    }

    Rectangle {
        id: progress
        property bool shown: false
        parent: Overlay.overlay; z: 100
        width: 48; height: 48; radius: 24; color: win.high; border.color: win.outlineVar
        anchors.horizontalCenter: parent.horizontalCenter
        y: shown ? 14 : -56; scale: shown ? 1 : 0.6; visible: y > -56
        Behavior on y { NumberAnimation { duration: win.ms(400); easing.type: Easing.OutBack } }
        Behavior on scale { NumberAnimation { duration: win.ms(400); easing.type: Easing.OutBack } }
        Morph { anchors.centerIn: parent; width: 32; height: 32; running: progress.visible }
        // быстрые запросы индикатор не показывают (задержка 400 мс, как в вебе)
        Timer { interval: 400; running: backend.loading; onTriggered: progress.shown = true }
        Connections { target: backend; function onLoadingChanged() { if (!backend.loading) progress.shown = false } }
    }

    Rectangle {
        id: snack
        property bool shown: false
        function show(t) { note.text = t; shown = true; hideTimer.restart() }
        parent: Overlay.overlay
        z: 100; opacity: shown ? 1 : 0; visible: opacity > 0
        anchors { horizontalCenter: parent.horizontalCenter; bottom: parent.bottom; bottomMargin: shown ? 96 : 64 }
        Behavior on opacity { NumberAnimation { duration: win.ms(180) } }
        Behavior on anchors.bottomMargin { NumberAnimation { duration: win.ms(260); easing.type: Easing.OutBack } }
        width: Math.min(note.implicitWidth + 32, win.width - 32); height: note.height + 28; radius: 8
        color: win.ink
        Text { id: note; anchors.centerIn: parent; textFormat: Text.PlainText; width: Math.min(implicitWidth, win.width - 64); wrapMode: Text.Wrap; color: win.surface }
        Timer { id: hideTimer; interval: 3000; onTriggered: snack.shown = false }
    }
}
"""


def app_icon():
    pixmap = QPixmap(128, 128)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#6750A4"))
    painter.drawEllipse(0, 0, 128, 128)
    painter.setBrush(QColor("#FFFFFF"))
    plane = [(30, 98), (108, 64), (30, 30), (30, 56), (78, 64), (30, 72)]
    painter.drawPolygon(QPolygonF([QPointF(x, y) for x, y in plane]))
    painter.end()
    return QIcon(pixmap)


class Tray(QObject):
    def __init__(self, app, backend, window):
        super().__init__()
        self.app, self.backend, self.window, self.key = app, backend, window, ""
        self.icon = QSystemTrayIcon(app_icon(), self)
        self.icon.setToolTip("MatSenger")
        self.menu = QMenu()
        self.menu.addAction("Открыть MatSenger", self.open)
        self.toggle = QAction("Уведомления", self.menu, checkable=True, checked=backend._notifications())
        self.toggle.toggled.connect(backend._set_notifications)
        self.menu.addAction(self.toggle)
        self.menu.addSeparator()
        self.menu.addAction("Закрыть приложение", self.quit)
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(self._activated)
        self.icon.messageClicked.connect(self._clicked)
        backend.notify.connect(self.notify)
        backend.hiddenToTray.connect(self.first_hide)
        backend.prefsChanged.connect(lambda: self.toggle.setChecked(backend._notifications()))
        self.icon.show()

    def _activated(self, reason):
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.open()

    def open(self):
        if self.window.visibility() == QWindow.Minimized:
            self.window.showNormal()
        else:
            self.window.show()
        self.window.raise_()
        self.window.requestActivate()

    def notify(self, title, body, key):
        if self.backend._notifications():
            self.key = key
            self.icon.showMessage(title, body[:200], app_icon(), 5000)

    def _clicked(self):
        self.open()
        if self.key:
            self.backend.openChat(self.key)

    def first_hide(self):
        if not self.backend.settings.value("tray/hintShown", False, type=bool):
            self.backend.settings.setValue("tray/hintShown", True)
            self.key = ""
            self.icon.showMessage("MatSenger", "Приложение свёрнуто в трей. Закрыть можно нажав ПКМ по иконке",
                                  app_icon(), 8000)

    def quit(self):
        self.backend.quitting = True
        self.icon.hide()
        self.app.exit(0)  # quit() отменился бы перехватом закрытия окна



# WEBAPP-DESKTOP v1 START -----------------------------------------------------
try:
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineScript
    from PySide6.QtWebChannel import QWebChannel
    from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel
    from PySide6.QtGui import QDesktopServices
    HAS_WEBENGINE = True
except ImportError:
    HAS_WEBENGINE = False


if HAS_WEBENGINE:
    class _WebAppBridge(QObject):
        themeChanged = Signal(str)

        def __init__(self, backend, bot_id, title, window):
            super().__init__(window)
            self._backend = backend
            self._bot_id = bot_id
            self._title = title
            self._win = window

        @Slot(str, str)
        def postEvent(self, event_type, payload_json):
            try:
                data = json.loads(payload_json or "{}")
            except ValueError:
                data = {}
            if event_type == "web_app_close":
                self._win.close()
            elif event_type == "web_app_data_send" and isinstance(data.get("data"), str):
                self._backend.sendWebAppData(self._bot_id, data["data"], self._title)
                self._win.close()
            elif event_type == "web_app_open_link" and isinstance(data.get("url"), str):
                u = QUrl(data["url"])
                if u.scheme().lower() in ("http", "https"):
                    QDesktopServices.openUrl(u)

    class _SafeWebPage(QWebEnginePage):
        def __init__(self, profile, parent=None):
            super().__init__(profile, parent)
            if hasattr(self, "permissionRequested"):
                self.permissionRequested.connect(lambda p: p.deny())
            else:
                self.featurePermissionRequested.connect(self._deny_perm)

        def _deny_perm(self, origin, feature):
            self.setFeaturePermission(origin, feature, QWebEnginePage.PermissionDeniedByUser)

        def acceptNavigationRequest(self, url, nav_type, is_main_frame):
            return url.scheme().lower() in ("http", "https", "about")

        def createWindow(self, win_type):
            return None

    class WebAppWindow(QWidget):
        def __init__(self, backend, main_window, payload, on_closed):
            super().__init__()
            self._backend = backend
            self._main_window = main_window
            self._on_closed = on_closed
            self._bot = payload.get("bot") or {}
            self._bot_id = int(self._bot.get("id") or 0)
            self._title = str(payload.get("title") or self._bot.get("name") or "WebApp")
            raw_url = str(payload.get("url") or "")
            self.setWindowTitle(f"{self._title} · MatSenger WebApp")
            self.setWindowIcon(app_icon())
            self.resize(460, 740)
            self.setMinimumSize(360, 480)
            self.setStyleSheet(
                "QWidget{background:#141218;color:#e6e0e9;font-family:'Roboto Flex',sans-serif;}"
                "QPushButton{background:#2b2930;color:#e6e0e9;border:1px solid #49454f;border-radius:16px;padding:6px 14px;font-weight:600;}"
                "QPushButton:hover{background:#36343b;}"
                "QPushButton#botBtn{background:#4f378b;color:#eaddff;border:0;}"
                "QPushButton#botBtn:hover{background:#6750a4;}"
            )

            root = QVBoxLayout(self)
            root.setContentsMargins(0, 0, 0, 0)
            root.setSpacing(0)

            bar = QWidget()
            bar.setFixedHeight(52)
            bar.setStyleSheet("background:#211f26;border-bottom:1px solid #49454f;")
            hl = QHBoxLayout(bar)
            hl.setContentsMargins(12, 6, 12, 6)
            hl.setSpacing(8)

            host = QUrl(raw_url).host()
            uname_s = f"@{self._bot.get('username')}" if self._bot.get("username") else self._bot.get("name", "")
            lbl = QLabel(f"<b>{escape(self._title)}</b> <span style='color:#cac4d0;font-size:12px'>· {escape(uname_s)} ({escape(host)})</span>")
            hl.addWidget(lbl, 1)

            btn_reload = QPushButton("↻")
            btn_reload.setToolTip("Обновить")
            hl.addWidget(btn_reload)

            btn_bot = QPushButton("Открыть бота")
            btn_bot.setObjectName("botBtn")
            btn_bot.clicked.connect(self._open_bot)
            hl.addWidget(btn_bot)

            root.addWidget(bar)

            # Изолированный off-the-record профиль
            self._profile = QWebEngineProfile(self)
            self._profile.setHttpCacheType(QWebEngineProfile.NoCache)
            self._profile.setPersistentCookiesPolicy(QWebEngineProfile.NoPersistentCookies)

            self._page = _SafeWebPage(self._profile, self)
            self._view = QWebEngineView(self)
            self._view.setPage(self._page)
            btn_reload.clicked.connect(self._view.reload)

            self._bridge = _WebAppBridge(backend, self._bot_id, self._title, self)
            self._channel = QWebChannel(self._page)
            self._channel.registerObject("MatSengerDesktopBridge", self._bridge)
            self._page.setWebChannel(self._channel)

            init_data = str(payload.get("init_data") or "")
            unsafe_json = json.dumps(payload.get("init_data_unsafe") or {}, ensure_ascii=False)
            sdk_js = f"""
            (function(){{
              const initData = {json.dumps(init_data)};
              const initDataUnsafe = {unsafe_json};
              let bridge = null;
              const pending = [];
              function sendBridge(t, d){{
                if (bridge) bridge.postEvent(t, JSON.stringify(d || {{}}));
                else pending.push([t, JSON.stringify(d || {{}})]);
              }}
              const loadQC = () => {{
                if (window.QWebChannel && window.qt && window.qt.webChannelTransport) {{
                  new QWebChannel(window.qt.webChannelTransport, function(ch){{
                    bridge = ch.objects.MatSengerDesktopBridge;
                    while (pending.length) {{ const it = pending.shift(); bridge.postEvent(it[0], it[1]); }}
                  }});
                }}
              }};
              const s = document.createElement('script');
              s.src = 'qrc:///qtwebchannel/qwebchannel.js';
              s.onload = loadQC;
              (document.head || document.documentElement).appendChild(s);
              const WebApp = {{
                initData, initDataUnsafe, version: '7.0', platform: 'tdesktop',
                colorScheme: 'dark', isExpanded: true, viewportHeight: window.innerHeight,
                themeParams: {{bg_color:'#141218',text_color:'#e6e0e9',hint_color:'#cac4d0',link_color:'#d0bcff',button_color:'#d0bcff',button_text_color:'#381e72',secondary_bg_color:'#211f26'}},
                ready(){{ sendBridge('web_app_ready', {{}}); }},
                expand(){{ sendBridge('web_app_expand', {{}}); }},
                close(){{ sendBridge('web_app_close', {{}}); }},
                sendData(d){{ sendBridge('web_app_data_send', {{data: String(d)}}); }},
                openLink(u){{ sendBridge('web_app_open_link', {{url: String(u)}}); }},
                onEvent(){{}}, offEvent(){{}}
              }};
              window.MatSenger = window.MatSenger || {{}};
              window.MatSenger.WebApp = WebApp;
              window.Telegram = window.Telegram || {{}};
              window.Telegram.WebApp = WebApp;
            }})();
            """
            script = QWebEngineScript()
            script.setName("MatSengerWebAppSDK")
            script.setInjectionPoint(QWebEngineScript.DocumentCreation)
            script.setWorldId(QWebEngineScript.MainWorld)
            script.setRunsOnSubFrames(False)
            script.setSourceCode(sdk_js)
            self._profile.scripts().insert(script)

            u = QUrl(raw_url)
            u.setFragment("tgWebAppData=" + quote(init_data, safe="") + "&tgWebAppVersion=7.0&tgWebAppPlatform=tdesktop")
            self._view.load(u)
            root.addWidget(self._view, 1)

        def showEvent(self, event):
            super().showEvent(event)
            _win_set_dark_titlebar(self.winId(), True)

        def _open_bot(self):
            self._backend.openBotById(self._bot_id)
            if self._main_window:
                self._main_window.show()
                self._main_window.raise_()
                self._main_window.requestActivate()

        def closeEvent(self, event):
            self._view.setPage(None)
            self._page.deleteLater()
            self._on_closed(self)
            super().closeEvent(event)


class WebAppManager(QObject):
    def __init__(self, backend, main_window):
        super().__init__(main_window)
        self.backend = backend
        self.main_window = main_window
        self.windows = []
        backend.webappLaunchReady.connect(self.open_payload)

    def open_payload(self, payload):
        if not HAS_WEBENGINE:
            self.backend.toast.emit("Установите PySide6-Addons (QtWebEngine) для встроенного окна WebApp")
            return
        key = (int((payload.get("bot") or {}).get("id") or 0), str(payload.get("url") or ""))
        for w in self.windows:
            if (w._bot_id, str(payload.get("url") or "")) == key:
                w.show()
                w.raise_()
                w.activateWindow()
                return
        win_w = WebAppWindow(self.backend, self.main_window, payload, lambda x: x in self.windows and self.windows.remove(x))
        self.windows.append(win_w)
        win_w.show()
# WEBAPP-DESKTOP v1 END -------------------------------------------------------



def _instance_name():
    if hasattr(os, "getuid"):
        return f"matsenger-{os.getuid()}"
    raw = os.environ.get("USERDOMAIN", "") + "\\" + (os.environ.get("USERNAME") or os.environ.get("USER") or "user")
    return "matsenger-" + hashlib.sha1(raw.encode("utf-8", errors="ignore")).hexdigest()[:12]


def _win_set_dark_titlebar(hwnd, dark=True):
    if sys.platform != "win32" or not hwnd:
        return
    try:
        import ctypes
        val = ctypes.c_int(1 if dark else 0)
        dwm = ctypes.windll.dwmapi
        h = ctypes.c_void_p(int(hwnd))
        if dwm.DwmSetWindowAttribute(h, 20, ctypes.byref(val), ctypes.sizeof(val)) != 0:
            dwm.DwmSetWindowAttribute(h, 19, ctypes.byref(val), ctypes.sizeof(val))
    except Exception:
        pass


def _win_prepare_frameless(window):
    """Разрешает сворачивание по клику в панели задач без добавления рамки/заголовка."""
    if sys.platform != "win32" or window is None:
        return
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        get_style = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        set_style = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        get_style.argtypes = [wintypes.HWND, ctypes.c_int]
        get_style.restype = ctypes.c_ssize_t
        set_style.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        set_style.restype = ctypes.c_ssize_t
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        hwnd = wintypes.HWND(int(window.winId()))
        GWL_STYLE = -16
        WS_MINIMIZEBOX = 0x00020000
        WS_MAXIMIZEBOX = 0x00010000
        SWP_FLAGS = 0x0002 | 0x0001 | 0x0004 | 0x0020 | 0x0010
        style = get_style(hwnd, GWL_STYLE)
        if (style & (WS_MINIMIZEBOX | WS_MAXIMIZEBOX)) != (WS_MINIMIZEBOX | WS_MAXIMIZEBOX):
            set_style(hwnd, GWL_STYLE, style | WS_MINIMIZEBOX | WS_MAXIMIZEBOX)
            user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, SWP_FLAGS)
    except Exception:
        pass


class _WinFramelessFilter(QAbstractNativeEventFilter):
    """Ограничивает showMaximized() у безрамочных окон рабочей областью монитора (не перекрывая панель задач)."""

    def __init__(self):
        super().__init__()
        import ctypes
        from ctypes import wintypes

        class _POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        class _MINMAXINFO(ctypes.Structure):
            _fields_ = [
                ("ptReserved", _POINT),
                ("ptMaxSize", _POINT),
                ("ptMaxPosition", _POINT),
                ("ptMinTrackSize", _POINT),
                ("ptMaxTrackSize", _POINT),
            ]

        class _RECT(ctypes.Structure):
            _fields_ = [
                ("left", ctypes.c_long),
                ("top", ctypes.c_long),
                ("right", ctypes.c_long),
                ("bottom", ctypes.c_long),
            ]

        class _MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", _RECT),
                ("rcWork", _RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        self._ctypes = ctypes
        self._wintypes = wintypes
        self._MINMAXINFO = _MINMAXINFO
        self._MONITORINFO = _MONITORINFO
        self._user32 = ctypes.windll.user32
        self._user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        self._user32.MonitorFromWindow.restype = wintypes.HMONITOR
        self._user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
        self._user32.GetMonitorInfoW.restype = wintypes.BOOL
        self._styled = set()

    def nativeEventFilter(self, eventType, message):
        try:
            if eventType not in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                return False, 0
            msg = self._wintypes.MSG.from_address(int(message))
            if msg.message != 0x0024 or not msg.hWnd:  # WM_GETMINMAXINFO
                return False, 0
            hwnd_int = int(msg.hWnd)
            target = None
            for w in QGuiApplication.topLevelWindows():
                if w.visibility() != QWindow.Hidden and (w.flags() & Qt.FramelessWindowHint) and int(w.winId()) == hwnd_int:
                    target = w
                    break
            if target is None:
                return False, 0
            if hwnd_int not in self._styled:
                self._styled.add(hwnd_int)
                QTimer.singleShot(0, lambda win_=target: _win_prepare_frameless(win_))
            mon = self._user32.MonitorFromWindow(msg.hWnd, 2)  # MONITOR_DEFAULTTONEAREST
            if not mon:
                return False, 0
            mi = self._MONITORINFO()
            mi.cbSize = self._ctypes.sizeof(self._MONITORINFO)
            if not self._user32.GetMonitorInfoW(mon, self._ctypes.byref(mi)):
                return False, 0
            mmi = self._MINMAXINFO.from_address(int(msg.lParam))
            mmi.ptMaxPosition.x = mi.rcWork.left - mi.rcMonitor.left
            mmi.ptMaxPosition.y = mi.rcWork.top - mi.rcMonitor.top
            mmi.ptMaxSize.x = mi.rcWork.right - mi.rcWork.left
            mmi.ptMaxSize.y = mi.rcWork.bottom - mi.rcWork.top
            return False, 0
        except Exception:
            return False, 0


def main():
    if HAS_WEBENGINE:
        QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MatSenger.Desktop")
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationName("MatSenger")
    app.setOrganizationName("MatSenger")
    app.setWindowIcon(app_icon())
    win_filter = _WinFramelessFilter() if sys.platform == "win32" else None
    if win_filter:
        app.installNativeEventFilter(win_filter)
    QQuickStyle.setStyle("Basic")
    for name in ("RobotoFlex.ttf", "MaterialSymbolsRounded.ttf"):
        if QFontDatabase.addApplicationFont(str(FONTS / name)) < 0:
            print(f"Нет шрифта {FONTS / name}: распакуйте папку fonts рядом с main.py", file=sys.stderr)
    font = QFont("Roboto Flex")
    font.setPixelSize(14)
    app.setFont(font)

    # второй запуск не создаёт копию, а показывает уже открытое окно
    instance = _instance_name()
    probe = QLocalSocket()
    probe.connectToServer(instance)
    if probe.waitForConnected(300):
        return
    server = QLocalServer()
    QLocalServer.removeServer(instance)
    server.listen(instance)

    backend = Backend()
    backend.has_tray = QSystemTrayIcon.isSystemTrayAvailable()
    app.setQuitOnLastWindowClosed(not backend.has_tray)
    engine = QQmlApplicationEngine()
    engine.rootContext().setContextProperty("backend", backend)
    engine.rootContext().setContextProperty("store", backend.store)
    recorder = Recorder(backend)
    engine.rootContext().setContextProperty("recorder", recorder)
    devices = Devices()
    engine.rootContext().setContextProperty("devices", devices)
    import accounts, splash; splash.load(engine, calls.patch(engine, accounts.patch(engine, QML, backend), backend), backend)
    if not engine.rootObjects():
        sys.exit(1)
    window = engine.rootObjects()[0]
    _win_prepare_frameless(window)
    wa_manager = WebAppManager(backend, window)
    tray = Tray(app, backend, window) if backend.has_tray else None
    if not tray:
        print("Системный трей недоступен: окно будет закрываться как обычно", file=sys.stderr)

    def wake():
        conn = server.nextPendingConnection()
        if conn:
            conn.disconnectFromServer()
            conn.deleteLater()
        if tray:
            tray.open()
        else:
            window.show()
            window.requestActivate()

    server.newConnection.connect(wake)
    # выход из системы не должен блокироваться перехватом закрытия
    app.commitDataRequest.connect(lambda *_: setattr(backend, "quitting", True), Qt.DirectConnection)
    code = app.exec()
    backend.token = ""  # не переподключаться при выходе
    backend.ws.abort()
    del engine
    sys.exit(code)


if __name__ == "__main__":
    main()
