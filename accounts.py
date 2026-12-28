"""Мультиаккаунт MatSenger: список сессий, переключение, добавление, выход."""
import json
import os
import sys

from PySide6.QtCore import QObject, Property, Signal, Slot

from filestore import DATA

ACCOUNTS = DATA / "accounts.json"
SESSION = DATA / "session.json"


def write_private(path, data):
    """Токены дают полный доступ: файл читает только владелец."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    else:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)


class Accounts(QObject):
    changed = Signal()

    def __init__(self, backend):
        super().__init__(backend)
        self.backend = backend
        self.active = 0             # id аккаунта, под которым сейчас работаем
        try:
            self._list = json.loads(ACCOUNTS.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._list = []
        backend.changed.connect(self._sync)
        backend.chatsChanged.connect(self._sync)
        self._sync()

    items = Property("QVariantList", lambda s: [
        {"id": a["user_id"], "name": a.get("name") or a.get("phone") or str(a["user_id"]),
         "avatar": a.get("avatar", ""), "active": a["user_id"] == s.active} for a in s._list], notify=changed)

    def _find(self, ident):
        return next((a for a in self._list if a["user_id"] == ident), None)

    def _save(self):
        write_private(ACCOUNTS, self._list)
        self.changed.emit()

    def _sync(self):
        b = self.backend
        if not b.token:
            if self.active:         # вышли или сессия стала недействительной
                self._list = [a for a in self._list if a["user_id"] != self.active]
                self.active = 0
                self._save()
            return
        old = self._find(b.me)
        new = {**(old or {}), "token": b.token, "user_id": b.me, "phone": b.phone}
        if b._me:
            my = b._my()
            new.update(name=my["name"], avatar=my["avatar"])
        switched, self.active = self.active != b.me, b.me
        if old is None:
            self._list.append(new)
        elif old != new:
            self._list[self._list.index(old)] = new
        elif not switched:
            return
        self._save()

    def _detach(self):
        """Отключается от текущего аккаунта, не удаляя его из списка."""
        b = self.backend
        self.active = 0
        b.token = ""
        for timer in (b.refresh, b.soon, b.retry, b.typing_clear):
            timer.stop()
        b.ws.abort()
        b._reset()
        for signal in (b.chatsChanged, b.peerChanged, b.messagesChanged, b.stickersChanged):
            signal.emit()

    @Slot(int)
    def switchTo(self, ident):
        account = self._find(ident)
        if not account or ident == self.active:
            return
        self._detach()
        b = self.backend
        b.token, b.me, b.phone = account["token"], account["user_id"], account.get("phone", "")
        write_private(SESSION, {"token": b.token, "user_id": b.me, "phone": b.phone})
        b._set(page="main", error="", busy=False)
        b._connect()

    @Slot()
    def add(self):
        self._detach()
        SESSION.unlink(missing_ok=True)
        self.changed.emit()
        self.backend._set(page="login", status="", error="", busy=False)

    @Slot()
    def back(self):
        """Передумали добавлять аккаунт."""
        if self._list:
            self.switchTo(self._list[0]["user_id"])

    @Slot()
    def logout(self):
        self.backend.logout()       # _sync уберёт аккаунт из списка
        self.back()


# строки аккаунтов в боковом меню
MENU = r"""Repeater {
                                model: accounts.items
                                AbstractButton {
                                    id: acc
                                    required property var modelData
                                    Layout.fillWidth: true; implicitHeight: 48; hoverEnabled: true
                                    onClicked: {
                                        if (modelData.active) return
                                        if (recorder.active) recorder.stop(false)
                                        win.closeAll(); search.text = ""; side.archive = false
                                        accounts.switchTo(modelData.id)
                                    }
                                    background: Rectangle { radius: 24; color: acc.modelData.active ? win.secondaryBox : win.layer(win.ink, acc.hovered ? 0.08 : 0) }
                                    contentItem: RowLayout {
                                        spacing: 12
                                        Avatar { Layout.leftMargin: 12; size: 32; name: acc.modelData.name; source: acc.modelData.avatar }
                                        Text { Layout.fillWidth: true; text: acc.modelData.name; textFormat: Text.PlainText; elide: Text.ElideRight; color: win.ink; font.weight: Font.Medium }
                                        Icon { Layout.rightMargin: 14; visible: acc.modelData.active; sym: "check"; size: 20 }
                                    }
                                }
                            }
                            Row_ { sym: win.ic.add; text: "Добавить аккаунт"; onClicked: { win.closeAll(); search.text = ""; phone.clear(); code.clear(); accounts.add() } }
                            Divider {}
                            """

BACK = r"""
                Pill { flat: true; text: "Вернуться в аккаунт"; visible: backend.page !== "main" && accounts.items.length > 0; onClicked: accounts.back() }"""


def patch(engine, qml, backend):
    """Подключает мультиаккаунт и возвращает изменённый QML."""
    engine._accounts = Accounts(backend)
    engine.rootContext().setContextProperty("accounts", engine._accounts)
    profile_row = 'Row_ { sym: win.ic.person; text: "Мой профиль"'
    back_button = 'onClicked: backend.back() }'
    if profile_row not in qml or back_button not in qml:
        print("accounts.py: main.py изменился, меню аккаунтов не добавлено", file=sys.stderr)
        return qml
    qml = qml.replace(profile_row, MENU + profile_row, 1)
    qml = qml.replace(back_button, back_button + BACK, 1)
    return qml.replace("backend.logout()", "accounts.logout()")
