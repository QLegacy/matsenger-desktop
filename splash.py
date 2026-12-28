"""Экран загрузки MatSenger: проверка обновлений, подключение, прыгающий тилькайо."""
import os
import random
import sys
import threading
import time

from PySide6.QtCore import QObject, QTimer, QUrl, Qt, Property, Signal, Slot
from PySide6.QtGui import QImage
from PySide6.QtNetwork import QNetworkReply, QNetworkRequest

from filestore import DATA

VERSION = "1.0"
BASE = os.environ.get("MATSENGER_URL", "https://m.quadlegacy.cyou")
SITE = "https://tilcayo.quadlegacy.cyou"
PHOTOS = {"6504ac98c2": "zexchek", "83b13d956e": "tola", "ad46036a80": "Sksddj"}
# щёки на каждом фото: левая x, y, правая x, y (доли ширины и высоты картинки)
CHEEKS = {"6504ac98c2": [0.34, 0.45, 0.66, 0.45], "83b13d956e": [0.34, 0.45, 0.66, 0.45],
          "ad46036a80": [0.34, 0.45, 0.66, 0.45]}
CHANCE = 0.15                   # шанс увидеть тилькайо без флага
HERE = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
CACHE = DATA / "tilcayo"


def version_tuple(text):
    try:
        return tuple(int(x) for x in str(text).split("."))
    except ValueError:
        return ()


def cut_edges(image):
    """Убирает ровный фон, заливая от краёв. None, если фон неровный."""
    img = image.scaled(360, 360, Qt.KeepAspectRatio, Qt.SmoothTransformation).convertToFormat(QImage.Format_ARGB32)
    w, h = img.width(), img.height()
    edge = [(x, y) for x in range(w) for y in (0, h - 1)] + [(x, y) for y in range(h) for x in (0, w - 1)]
    rgb = lambda p: ((p >> 16) & 255, (p >> 8) & 255, p & 255)
    colors = [rgb(img.pixel(x, y)) for x, y in edge]
    mid = tuple(sorted(c[i] for c in colors)[len(colors) // 2] for i in range(3))
    near = lambda c: sum(abs(a - b) for a, b in zip(c, mid)) < 60
    if sum(map(near, colors)) < len(colors) * 0.8:
        return None
    stack, seen = edge, set()
    while stack:
        x, y = stack.pop()
        if (x, y) in seen or not (0 <= x < w and 0 <= y < h) or not near(rgb(img.pixel(x, y))):
            seen.add((x, y))
            continue
        seen.add((x, y))
        img.setPixel(x, y, 0)
        stack += [(x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)]
    return img


def has_alpha(image):
    if not image.hasAlphaChannel():
        return False
    return any(image.pixelColor(x, y).alpha() < 20
               for x in (0, image.width() - 1) for y in (0, image.height() - 1))


class Splash(QObject):
    changed = Signal()
    photoReady = Signal(str, bool)      # путь, вырезан ли
    aboutPhotoReady = Signal(str, bool)

    def __init__(self, backend, forced):
        super().__init__(backend)
        self.backend = backend
        self.name = random.choice(list(PHOTOS))
        self.endless = "--inf-splash" in sys.argv
        self._party = forced or random.random() < CHANCE
        self._status, self._done, self._slow = "Проверяем обновления…", False, False
        self._photo, self._cut = "", False
        self._about_photo, self._about_cut, self._about_loading = "", False, False
        self.stage, self.pending, self.held = "update", 0, False
        self.play_until = 0.0           # пока играют с тилькайо, экран не закрываем
        self.started = time.monotonic()
        self.photoReady.connect(self._got_photo)
        self.aboutPhotoReady.connect(self._got_about_photo)
        self.timer = QTimer(self, interval=100)
        self.timer.timeout.connect(self._step)
        self.timer.start()
        if self._party:
            self._load_photo()
        self._check_update()

    status = Property(str, lambda s: s._status, notify=changed)
    done = Property(bool, lambda s: s._done, notify=changed)
    slow = Property(bool, lambda s: s._slow, notify=changed)
    waiting = Property(bool, lambda s: s.endless and s.stage == "ready", notify=changed)
    party = Property(bool, lambda s: s._party, constant=True)
    photo = Property(str, lambda s: s._photo, notify=changed)
    cut = Property(bool, lambda s: s._cut, notify=changed)
    cheeks = Property("QVariantList", lambda s: CHEEKS[s.name], constant=True)
    author = Property(str, lambda s: PHOTOS[s.name], constant=True)
    authorUrl = Property(str, lambda s: f"{SITE}/#/u/{PHOTOS[s.name]}", constant=True)
    version = Property(str, lambda s: VERSION, constant=True)
    aboutPhoto = Property(str, lambda s: s._about_photo, notify=changed)
    aboutCut = Property(bool, lambda s: s._about_cut, notify=changed)
    aboutAuthorUrl = Property(str, lambda s: f"{SITE}/#/u/latni", constant=True)

    def _say(self, text):
        if text != self._status:
            self._status = text
            self.changed.emit()

    def _request(self, url):
        request = QNetworkRequest(QUrl(url))
        request.setTransferTimeout(8000)
        ua_os = "Windows" if sys.platform == "win32" else ("macOS" if sys.platform == "darwin" else "Linux")
        request.setHeader(QNetworkRequest.UserAgentHeader, f"MatSenger-{ua_os}/{VERSION}")
        return self.backend.net.get(request)

    # ---------- обновления ----------
    def _check_update(self):
        reply = self._request(BASE + "/auth/update/linux")

        def finished():
            reply.deleteLater()
            latest = ""
            if reply.error() == QNetworkReply.NoError:
                try:
                    import json
                    latest = str(json.loads(bytes(reply.readAll()))["version"])
                except (ValueError, KeyError, TypeError):
                    pass
            if version_tuple(latest) > version_tuple(VERSION):
                self.backend.toast.emit(f"Доступна новая версия MatSenger {latest}")
            self.stage = "connect"

        reply.finished.connect(finished)

    # ---------- подключение ----------
    def _step(self):
        b = self.backend
        waited = time.monotonic() - self.started
        if waited > 12 and not self._slow and self.stage != "ready":
            self._slow = True
            self.changed.emit()
        if self.stage != "update" and b.page != "main":
            self.stage = "ready"            # не вошли: показываем вход
        if self.stage == "connect":
            self._say("Подключаемся к серверу…")
            if b.ws.isValid() and b._me:
                self.stage, self.pending = "chats", 0
        elif self.stage == "chats" and not self.pending:
            self._say("Загружаем чаты…")
            self._load_chats()
        if self.stage == "ready":
            self._say("Готово")
            minimum = 6 if self._party else 1.2
            playing = time.monotonic() < self.play_until
            if waited >= minimum and not self.held and not playing and not self.endless:
                self.finish()

    def _load_chats(self):
        self.pending, loaded = 2, set()

        def got(kind):
            def done(data):
                if isinstance(data, list):
                    self.backend._lists[kind] = [self.backend._item(kind, o) for o in data]
                    self.backend.chatsChanged.emit()
                    loaded.add(kind)
                end()
            return done

        def end():
            self.pending -= 1
            if not self.pending and len(loaded) == 2:
                self.stage = "ready"        # иначе _step повторит запрос

        for path, kind in (("/api/chats", "u"), ("/api/channels", "c")):
            self.backend._request(path, got(kind), fail=end)

    @Slot()
    def finish(self):
        self.timer.stop()
        self._done = True
        self.changed.emit()

    @Slot(bool)
    def hold(self, on):
        """Пока курсор на ссылках, экран не закрывается."""
        self.held = on

    @Slot()
    def keep(self):
        """Тилькайо держат или он летит: даём ещё пару секунд."""
        self.play_until = time.monotonic() + 2.5

    # ---------- тилькайо ----------
    def _load_photo(self):
        # свой вырезанный вариант рядом с клиентом важнее автоматического
        exe_dir = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else HERE
        for path, cut in ((os.path.join(exe_dir, "tilcayo", self.name + ".png"), True),
                          (os.path.join(HERE, "tilcayo", self.name + ".png"), True),
                          (str(CACHE / (self.name + "-cut.png")), True)):
            if os.path.isfile(path):
                return self._got_photo(path, cut)
        reply = self._request(f"{SITE}/pictures/{self.name}.png")

        def finished():
            reply.deleteLater()
            if reply.error() == QNetworkReply.NoError:
                threading.Thread(target=self._cut_out, args=(bytes(reply.readAll()),), daemon=True).start()

        reply.finished.connect(finished)

    def _cut_out(self, data):
        image = QImage.fromData(data)
        if image.isNull():
            return
        CACHE.mkdir(parents=True, exist_ok=True)
        target = str(CACHE / (self.name + "-cut.png"))
        if has_alpha(image):
            image.save(target)
            return self.photoReady.emit(target, True)
        try:
            from rembg import remove        # необязательная зависимость
            with open(target, "wb") as out:
                out.write(remove(data))
            return self.photoReady.emit(target, True)
        except (Exception, SystemExit) as error:
            print(f"rembg недоступен ({error}), пробую простое вырезание", file=sys.stderr)
        result = cut_edges(image)
        if result is not None:
            result.save(target)
            return self.photoReady.emit(target, True)
        raw = str(CACHE / (self.name + ".png"))
        image.save(raw)
        self.photoReady.emit(raw, False)

    @Slot()
    def loadAboutCat(self):
        if self._about_photo or self._about_loading:
            return
        name = "30a9d25b86"
        exe_dir = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else HERE
        for path, cut in ((os.path.join(exe_dir, "tilcayo", name + ".png"), True),
                          (os.path.join(HERE, "tilcayo", name + ".png"), True),
                          (str(CACHE / (name + "-cut.png")), True)):
            if os.path.isfile(path):
                return self._got_about_photo(path, cut)
        self._about_loading = True
        reply = self._request(f"{SITE}/pictures/{name}.png")

        def finished():
            reply.deleteLater()
            if reply.error() == QNetworkReply.NoError:
                threading.Thread(target=self._cut_about, args=(bytes(reply.readAll()), name), daemon=True).start()
            else:
                self._about_loading = False

        reply.finished.connect(finished)

    def _cut_about(self, data, name):
        image = QImage.fromData(data)
        if image.isNull():
            self._about_loading = False
            return
        CACHE.mkdir(parents=True, exist_ok=True)
        target = str(CACHE / (name + "-cut.png"))
        if has_alpha(image):
            image.save(target)
            return self.aboutPhotoReady.emit(target, True)
        try:
            from rembg import remove
            with open(target, "wb") as out:
                out.write(remove(data))
            return self.aboutPhotoReady.emit(target, True)
        except (Exception, SystemExit):
            pass
        result = cut_edges(image)
        if result is not None:
            result.save(target)
            return self.aboutPhotoReady.emit(target, True)
        raw = str(CACHE / (name + ".png"))
        image.save(raw)
        self.aboutPhotoReady.emit(raw, False)

    def _got_about_photo(self, path, cut):
        self._about_loading = False
        self._about_photo, self._about_cut = QUrl.fromLocalFile(path).toString(), cut
        self.changed.emit()

    def _got_photo(self, path, cut):
        self._photo, self._cut = QUrl.fromLocalFile(path).toString(), cut
        self.started = max(self.started, time.monotonic() - 2)  # дать попрыгать хотя бы 4 секунды
        self.changed.emit()


ABOUT_CAT_OVERLAY = r"""
    // пасхалка: летающая Тилькайо строго между чатами (под затемнением) и окном MatSenger Desktop
    Item {
        id: aboutCatLayer
        parent: Overlay.overlay
        anchors.fill: parent
        z: 45
        visible: settings.opened && settings.section === "about"
        enabled: false
        clip: true

        Rectangle { anchors.fill: parent; color: "#5c000000" }

        Item {
            id: aboutFlyCat
            readonly property int size: Math.max(120, Math.min(210, Math.min(aboutCatLayer.width, aboutCatLayer.height) * 0.3))
            property real vx: 215
            property real vy: 155
            property real spin: 38
            property int dir: 1
            width: size; height: size
            visible: splash.aboutPhoto !== "" && aboutFlyPic.status === Image.Ready
            onVisibleChanged: if (visible) {
                x = Math.max(12, aboutCatLayer.width * 0.08)
                y = Math.max(12, aboutCatLayer.height * 0.14)
            }
            FrameAnimation {
                running: aboutCatLayer.visible && aboutFlyCat.visible && cfg.anim
                onTriggered: {
                    const dt = Math.min(frameTime, 0.05)
                    const maxX = Math.max(0, aboutCatLayer.width - aboutFlyCat.size)
                    const maxY = Math.max(0, aboutCatLayer.height - aboutFlyCat.size)
                    aboutFlyCat.x += aboutFlyCat.vx * dt
                    aboutFlyCat.y += aboutFlyCat.vy * dt
                    aboutFlyCat.rotation = (aboutFlyCat.rotation + aboutFlyCat.spin * dt) % 360
                    let bounced = false
                    if (aboutFlyCat.x <= 0) { aboutFlyCat.x = 0; aboutFlyCat.vx = Math.abs(aboutFlyCat.vx); aboutFlyCat.dir = 1; bounced = true }
                    else if (aboutFlyCat.x >= maxX) { aboutFlyCat.x = maxX; aboutFlyCat.vx = -Math.abs(aboutFlyCat.vx); aboutFlyCat.dir = -1; bounced = true }
                    if (aboutFlyCat.y <= 0) { aboutFlyCat.y = 0; aboutFlyCat.vy = Math.abs(aboutFlyCat.vy); bounced = true }
                    else if (aboutFlyCat.y >= maxY) { aboutFlyCat.y = maxY; aboutFlyCat.vy = -Math.abs(aboutFlyCat.vy); bounced = true }
                    if (bounced) { aboutFlyCat.spin = (aboutFlyCat.dir > 0 ? 1 : -1) * (32 + Math.random() * 28); aboutBump.restart() }
                }
            }
            Image {
                id: aboutFlyPic
                anchors.fill: parent
                source: splash.aboutPhoto
                fillMode: Image.PreserveAspectFit
                asynchronous: true
                sourceSize.width: 420
                transform: Scale { origin.x: aboutFlyCat.size / 2; xScale: aboutFlyCat.dir }
                layer.enabled: !splash.aboutCut
                layer.effect: MultiEffect { maskEnabled: true; maskSource: aboutFlyMask }
            }
            Rectangle { id: aboutFlyMask; anchors.fill: parent; radius: width / 3; visible: false; layer.enabled: true }
            transform: Scale { id: aboutBumpScale; origin.x: aboutFlyCat.size / 2; origin.y: aboutFlyCat.size / 2 }
            SequentialAnimation {
                id: aboutBump
                ParallelAnimation {
                    NumberAnimation { target: aboutBumpScale; property: "xScale"; to: 1.14; duration: 75 }
                    NumberAnimation { target: aboutBumpScale; property: "yScale"; to: 0.88; duration: 75 }
                }
                ParallelAnimation {
                    NumberAnimation { target: aboutBumpScale; property: "xScale"; to: 1.0; duration: 190; easing.type: Easing.OutBack }
                    NumberAnimation { target: aboutBumpScale; property: "yScale"; to: 1.0; duration: 190; easing.type: Easing.OutBack }
                }
            }
        }
    }
"""

OVERLAY = r"""
    Rectangle {
        id: boot
        parent: Overlay.overlay; z: 150
        anchors { fill: parent; topMargin: 34; leftMargin: 1; rightMargin: 1; bottomMargin: 1 }
        radius: win.big ? 0 : 19; color: win.surface; clip: true
        opacity: splash.done ? 0 : 1; visible: opacity > 0
        Behavior on opacity { NumberAnimation { duration: 450; easing.type: Easing.InOutCubic } }
        MouseArea {
            anchors.fill: parent; hoverEnabled: true; onWheel: {}
            onPressed: mouse => { if (splashCat.visible) splashCat.feed(mouse.x) }   // клик по фону роняет рыбку
        }

        // мягкие пятна на фоне
        Repeater {
            model: [[0.12, 0.18, 260, 0], [0.88, 0.3, 190, 1], [0.7, 0.92, 320, 2]]
            Rectangle {
                required property var modelData
                width: modelData[2]; height: width; radius: width / 2
                x: boot.width * modelData[0] - width / 2
                color: Qt.alpha([win.primaryBox, win.secondaryBox, win.primary][modelData[3]], 0.18)
                SequentialAnimation on y {
                    loops: Animation.Infinite; running: boot.visible
                    NumberAnimation { from: boot.height * modelData[1] - width / 2 - 24; to: boot.height * modelData[1] - width / 2 + 24; duration: 2600 + modelData[2] * 4; easing.type: Easing.InOutSine }
                    NumberAnimation { to: boot.height * modelData[1] - width / 2 - 24; duration: 2600 + modelData[2] * 4; easing.type: Easing.InOutSine }
                }
            }
        }

        // тилькайо: гуляет, делает сальто, гладится, ест рыбу, таскается и летает
        ListModel { id: splashFish }
        ListModel { id: splashHearts }
        Repeater {
            model: splashFish
            Text {
                required property real fx
                required property real fy
                x: fx - width / 2; y: fy - height / 2; text: "🐟"; font.pixelSize: 34
            }
        }
        Item {
            id: splashCat
            readonly property int size: Math.min(230, boot.width * 0.5)
            readonly property real floor: boot.height - size - 12
            readonly property real gravity: 1800
            property real vx: 0
            property real vy: 0
            property real spin: 0           // градусов в секунду во время сальто
            property real wait: 0           // сколько ещё длится текущее занятие, с
            property real step: 0
            property real speed: 1          // растёт от рыбы
            property real blush: 0
            property int dir: 1
            property bool air: false
            property bool held: false       // держат мышкой
            property bool thrown: false     // летит после броска
            property int eaten: 0
            width: size; height: size; y: floor
            z: held || thrown ? 10 : 0      // в руках и в полёте он поверх текста
            visible: splash.party && splashPic.status === Image.Ready
            onVisibleChanged: if (visible) { x = (boot.width - size) / 2; y = floor; wait = 0.6 }

            function say(list) {
                bubble.text = list[Math.floor(Math.random() * list.length)]
                pop.restart()
                bubbleTimer.restart()
            }
            function jump(height, flip) {
                const t = Math.sqrt(2 * height / gravity)
                vy = -gravity * t; air = true
                spin = flip ? dir * 360 / (2 * t) : 0
            }
            function choose() {
                const r = Math.random()
                dir = Math.random() < 0.5 ? -1 : 1
                if (r < 0.6) { vx = dir * 80; wait = 1.5 + Math.random() * 2.5 }        // гуляет
                else if (r < 0.78) { vx = 0; wait = 0.8 + Math.random() * 1.5 }         // сидит
                else { vx = dir * 170; wait = 0.4; jump(floor * (0.2 + Math.random() * 0.4), r > 0.86) }
            }
            function pet() {
                blush = Math.min(1, blush + 0.35)
                if (!air) { vx = 0; wait = 1.2 }
                splashHearts.append({ hx: x + size * (0.25 + Math.random() * 0.5), hy: y + size * 0.15 })
                while (splashHearts.count > 20) splashHearts.remove(0)
                purr.restart()
                say(["Мур!", "Приятно!", "Хи-хи!", "Ещё!"])
            }
            function grab() {
                held = true; thrown = false; air = false
                vx = 0; vy = 0; spin = 0; rotation = 0
                splash.keep()
                say(["!!!", "Ой!", "Эй-эй!", "Подняли!", "Куда?!"])
            }
            // скорость броска в пикселях в секунду
            function toss(sx, sy) {
                held = false; thrown = true
                const limit = 3200
                vx = Math.max(-limit, Math.min(limit, sx))
                vy = Math.max(-limit, Math.min(limit, sy))
                const power = Math.hypot(vx, vy)
                spin = power > 500 ? vx * 0.45 : 0
                if (vx !== 0) dir = vx < 0 ? -1 : 1
                splash.keep()
                if (power > 500) say(["Уи-и-и-и!", "Ура!", "Лечу-у-у!", "Йу-ху!", "Вжух!", "!!!"])
                else say(["Ой!", "Спасибо!", "Мягенько!"])
            }
            function fly(dt) {
                splash.keep()
                vy += gravity * dt
                x += vx * dt; y += vy * dt; rotation += spin * dt
                let hit = 0
                const right = boot.width - size
                if (x < 0 || x > right) {
                    x = Math.max(0, Math.min(right, x))
                    hit = Math.abs(vx)
                    vx = -vx * 0.8; spin = -spin * 0.8; dir = vx < 0 ? -1 : 1
                }
                if (y < 0) { y = 0; hit = Math.max(hit, Math.abs(vy)); vy = -vy * 0.8 }
                if (y >= floor) {
                    y = floor
                    if (vy > 260) {
                        hit = Math.max(hit, vy)
                        vy = -vy * 0.68; vx *= 0.85; spin = vx * 0.45
                        land.restart()
                    } else {                                  // катится по полу и тормозит
                        vy = 0; spin = 0
                        vx *= Math.pow(0.08, dt)
                        rotation = 0
                        if (Math.abs(vx) < 60) {
                            thrown = false; vx = 0; wait = 1
                            say(["Ура!", "Ещё раз!", "Фух…", "Круто!", "*кружится*"])
                        }
                    }
                }
                if (hit > 700 && Math.random() < 0.6) say(["Бум!", "Ай!", "Уи-и!", "Ого!", "!!!"])
            }
            function feed(px) {
                if (splashFish.count < 15) splashFish.append({ fx: Math.max(20, Math.min(boot.width - 20, px)), fy: -20, fall: 0 })
            }
            function tick(dt) {
                blush = Math.max(0, blush - dt * 0.2)
                speed = Math.max(1, speed - dt * 0.04)
                const ground = boot.height - 30
                let target = -1, best = 1e9
                for (let i = splashFish.count - 1; i >= 0; i--) {
                    const f = splashFish.get(i)
                    const fall = Math.min(260, f.fall + 500 * dt), fy = Math.min(ground, f.fy + fall * dt)
                    splashFish.setProperty(i, "fall", fall); splashFish.setProperty(i, "fy", fy)
                    const dx = Math.abs(f.fx - (x + size / 2))
                    if (dx < size * 0.36 && fy > y + size * 0.1 && fy < y + size) {
                        splashFish.remove(i); eaten++
                        speed = Math.min(3, speed + 0.3); blush = Math.min(1, blush + 0.15); chomp.restart()
                        say(["Ням!", "Вкусно!", "Рыбка!"])
                        target = -1; best = 1e9
                    } else if (dx < best) { best = dx; target = i }
                }
                if (held) { splash.keep(); return }
                if (thrown) { fly(dt); return }
                if (target >= 0 && target < splashFish.count && !air) {
                    const f = splashFish.get(target), diff = f.fx - (x + size / 2)
                    dir = diff < 0 ? -1 : 1
                    vx = Math.abs(diff) > size * 0.2 ? dir * 190 : 0
                    const reach = floor + size * 0.5 - f.fy       // высота прыжка за рыбой
                    if (Math.abs(diff) < size * 0.3 && f.fy > floor - size * 0.8 && reach > size * 0.2) jump(Math.min(floor, reach), false)
                } else if (!air) {
                    wait -= dt
                    if (wait <= 0) choose()
                }
                x += vx * speed * dt
                if (x < 0 || x > boot.width - size) {
                    x = Math.max(0, Math.min(boot.width - size, x)); vx = -vx; dir = -dir
                }
                if (air) {
                    vy += gravity * dt; y += vy * dt; rotation += spin * dt
                    if (y >= floor) { y = floor; air = false; vy = 0; spin = 0; rotation = 0; land.restart() }
                } else if (vx !== 0) {
                    step += dt * 11 * speed
                    y = floor - Math.abs(Math.sin(step)) * 9; rotation = Math.sin(step) * 6
                } else { y = floor; rotation = 0 }
            }
            FrameAnimation {
                running: splashCat.visible && boot.visible
                onTriggered: splashCat.tick(Math.min(frameTime, 0.05))
            }

            Item {
                anchors.fill: parent
                transform: Scale { origin.x: splashCat.size / 2; xScale: splashCat.dir }
                Image {
                    id: splashPic
                    anchors.fill: parent; source: splash.photo; asynchronous: true; sourceSize.width: 460
                    fillMode: Image.PreserveAspectFit
                    layer.enabled: !splash.cut
                    layer.effect: MultiEffect { maskEnabled: true; maskSource: splashMask }
                }
                Repeater {
                    model: 2
                    Shape {
                        id: cheek
                        required property int index
                        width: splashPic.paintedWidth * 0.2; height: width * 0.62
                        x: (splashCat.size - splashPic.paintedWidth) / 2 + splashPic.paintedWidth * splash.cheeks[index * 2] - width / 2
                        y: (splashCat.size - splashPic.paintedHeight) / 2 + splashPic.paintedHeight * splash.cheeks[index * 2 + 1] - height / 2
                        opacity: splashCat.blush
                        ShapePath {
                            strokeWidth: -1
                            fillGradient: RadialGradient {
                                centerX: cheek.width / 2; centerY: cheek.height / 2; focalX: centerX; focalY: centerY; centerRadius: cheek.width / 2
                                GradientStop { position: 0; color: "#e6ff5c8a" }
                                GradientStop { position: 1; color: "#00ff5c8a" }
                            }
                            PathAngleArc { centerX: cheek.width / 2; centerY: cheek.height / 2; radiusX: cheek.width / 2; radiusY: cheek.height / 2; startAngle: 0; sweepAngle: 360 }
                        }
                    }
                }
            }
            Rectangle { id: splashMask; anchors.fill: parent; radius: width / 3; visible: false; layer.enabled: true }
            transform: Scale { id: splashSquash; origin.x: splashCat.size / 2; origin.y: splashCat.size }
            SequentialAnimation {
                id: purr
                NumberAnimation { target: splashSquash; property: "yScale"; to: 0.86; duration: 90 }
                NumberAnimation { target: splashSquash; property: "yScale"; to: 1; duration: 250; easing.type: Easing.OutBack }
            }
            SequentialAnimation {
                id: chomp
                NumberAnimation { target: splashSquash; property: "xScale"; to: 1.2; duration: 80 }
                NumberAnimation { target: splashSquash; property: "xScale"; to: 1; duration: 200; easing.type: Easing.OutBack }
            }
            SequentialAnimation {
                id: land
                NumberAnimation { target: splashSquash; property: "yScale"; to: 0.82; duration: 70 }
                NumberAnimation { target: splashSquash; property: "yScale"; to: 1; duration: 180; easing.type: Easing.OutBack }
            }
            // клик гладит, перетаскивание поднимает, отпускание на ходу бросает
            MouseArea {
                id: grabber
                property point start
                property point offset
                property var trail: []          // последние положения курсора для расчёта броска
                anchors.fill: parent; preventStealing: true
                cursorShape: splashCat.held ? Qt.ClosedHandCursor : Qt.OpenHandCursor
                function track(mouse) {
                    const p = mapToItem(boot, mouse.x, mouse.y), now = Date.now()
                    trail = trail.filter(s => now - s.t < 100).concat([{ x: p.x, y: p.y, t: now }])
                    return p
                }
                function release() {
                    const now = Date.now(), recent = trail.filter(s => now - s.t < 100)
                    let sx = 0, sy = 0
                    if (recent.length > 1) {
                        const a = recent[0], b = recent[recent.length - 1]
                        const dt = Math.max(0.016, (b.t - a.t) / 1000)
                        sx = (b.x - a.x) / dt; sy = (b.y - a.y) / dt
                    }
                    splashCat.toss(sx, sy)
                }
                onPressed: mouse => {
                    trail = []
                    start = track(mouse)
                    offset = Qt.point(start.x - splashCat.x, start.y - splashCat.y)
                }
                onPositionChanged: mouse => {
                    const p = track(mouse)
                    if (!splashCat.held) {
                        if (Math.hypot(p.x - start.x, p.y - start.y) < 8) return
                        splashCat.grab()
                    }
                    const nx = Math.max(0, Math.min(boot.width - splashCat.size, p.x - offset.x))
                    if (Math.abs(nx - splashCat.x) > 2) splashCat.dir = nx < splashCat.x ? -1 : 1
                    splashCat.x = nx
                    splashCat.y = Math.max(0, Math.min(splashCat.floor, p.y - offset.y))
                }
                onReleased: {
                    if (splashCat.held) release()
                    else splashCat.pet()
                }
                onCanceled: if (splashCat.held) splashCat.toss(0, 0)
            }
        }
        // облачко с репликой: отдельно от тилькайо, чтобы не крутилось и не зеркалилось
        Rectangle {
            id: bubble
            property alias text: bubbleText.text
            z: 11
            width: bubbleText.implicitWidth + 24; height: bubbleText.implicitHeight + 14
            radius: height / 2; color: win.primaryBox; border.color: win.primary
            x: Math.max(6, Math.min(boot.width - width - 6, splashCat.x + (splashCat.size - width) / 2))
            y: Math.max(6, splashCat.y - height + 8)
            visible: splashCat.visible && bubbleTimer.running
            Text { id: bubbleText; anchors.centerIn: parent; textFormat: Text.PlainText; color: win.primaryInk; font.pixelSize: 17; font.weight: Font.DemiBold }
            NumberAnimation on scale { id: pop; from: 0.5; to: 1; duration: 220; easing.type: Easing.OutBack }
            Timer { id: bubbleTimer; interval: 1200 }
        }
        Repeater {
            model: splashHearts
            Text {
                id: heart
                required property real hx
                required property real hy
                x: hx; text: "❤"; color: "#ff5c8a"; font.pixelSize: 22
                NumberAnimation on y { from: heart.hy; to: heart.hy - 70; duration: 900; easing.type: Easing.OutCubic }
                NumberAnimation on opacity { from: 1; to: 0; duration: 900 }
            }
        }

        ColumnLayout {
            anchors.centerIn: parent
            width: Math.min(440, parent.width - 32); spacing: 14
            Item {
                Layout.alignment: Qt.AlignHCenter; implicitWidth: 112; implicitHeight: 112
                Morph { anchors.fill: parent; running: boot.visible }
                Icon { anchors.centerIn: parent; sym: "send"; size: 42; filled: true; tint: win.primaryText }
            }
            Text { Layout.alignment: Qt.AlignHCenter; text: "MatSenger"; color: win.ink; font.pixelSize: 30; font.weight: Font.Medium }
            Text { Layout.alignment: Qt.AlignHCenter; text: splash.status; color: win.variant; font.pixelSize: 14 }
            Rectangle {
                Layout.alignment: Qt.AlignHCenter; implicitWidth: 220; implicitHeight: 6; radius: 3; color: win.secondaryBox; clip: true
                Rectangle {
                    width: 90; height: 6; radius: 3; color: win.primary
                    NumberAnimation on x { from: -90; to: 220; duration: 1100; loops: Animation.Infinite; running: boot.visible; easing.type: Easing.InOutCubic }
                }
            }
            Pill {
                Layout.alignment: Qt.AlignHCenter; Layout.fillWidth: false; Layout.preferredWidth: 180
                visible: splash.waiting; text: "Продолжить"
                onClicked: splash.finish()
            }
            Button {
                Layout.alignment: Qt.AlignHCenter; visible: splash.slow && !splash.waiting; flat: true
                text: "Продолжить без подключения"; palette.buttonText: win.primary
                onClicked: splash.finish()
            }
            Rectangle {
                Layout.alignment: Qt.AlignHCenter; Layout.topMargin: 16
                implicitWidth: credits.width + 24; implicitHeight: credits.height + 16; radius: 16
                color: Qt.alpha(win.surface, 0.5)
                HoverHandler { onHoveredChanged: splash.hold(hovered) }
                Column {
                    id: credits
                    anchors.centerIn: parent; spacing: 4
                    width: Math.min(400, boot.width - 56)
                    Text {
                        width: parent.width; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap
                        textFormat: Text.StyledText; color: win.ink; linkColor: win.primary; font.pixelSize: 13
                        text: 'Сделано с любовью <a href="https://m.quadlegacy.cyou">m.quadlegacy.cyou</a>'
                        onLinkActivated: url => Qt.openUrlExternally(url)
                        HoverHandler { cursorShape: parent.hoveredLink !== "" ? Qt.PointingHandCursor : Qt.ArrowCursor }
                    }
                    Text {
                        width: parent.width; horizontalAlignment: Text.AlignHCenter; wrapMode: Text.Wrap
                        visible: splash.party
                        textFormat: Text.StyledText; color: win.variant; linkColor: win.primary; font.pixelSize: 12
                        text: 'Тилькайо отсюда: <a href="https://tilcayo.quadlegacy.cyou">tilcayo.quadlegacy.cyou</a>. Автор: <a href="' + splash.authorUrl + '">@' + splash.author + '</a>'
                        onLinkActivated: url => Qt.openUrlExternally(url)
                        HoverHandler { cursorShape: parent.hoveredLink !== "" ? Qt.PointingHandCursor : Qt.ArrowCursor }
                    }
                }
            }
        }
    }
"""


def load(engine, qml, backend):
    """Добавляет экран загрузки внутрь главного окна и запускает QML."""
    engine._splash = Splash(backend, "--jumping-tilcayo" in sys.argv)
    engine.rootContext().setContextProperty("splash", engine._splash)
    body = qml.rstrip()
    engine.loadData((body[:-1] + ABOUT_CAT_OVERLAY + OVERLAY + "}\n").encode("utf-8"))
