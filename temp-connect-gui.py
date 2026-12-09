#!/usr/bin/env python3
"""Connect the X and Z shares from a Linux desktop session."""

import argparse
import getpass
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

LABELS = ("X", "Z")
SYSTEM_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"
CLASSROOM_PROFILE = {
    "shares": {"X": "//10.0.10.181/TEMP", "Z": "//10.0.10.180/WORK"},
    "username": "355-11",
    "password": "1",
}


def config_path():
    root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return root / "temp-connect" / "settings.json"


def parse_share(value):
    if not isinstance(value, str):
        raise ValueError("Укажи сетевой путь в формате //сервер/ресурс.")
    match = re.fullmatch(r"//([A-Za-z0-9][A-Za-z0-9.-]*)/([A-Za-z0-9_.-]+)/?", value)
    if not match or match[2] in {".", ".."}:
        raise ValueError("Укажи сетевой путь в формате //сервер/ресурс.")
    return match.groups()


def parse_settings(data):
    config = data.get("shares") if isinstance(data, dict) else None
    if not isinstance(config, dict) or set(config) != set(LABELS):
        raise ValueError("В настройках должны быть пути для X и Z.")
    username, password = data.get("username", ""), data.get("password", "")
    if not isinstance(username, str) or (username and not re.fullmatch(r"[A-Za-z0-9_.-]+", username)):
        raise ValueError("Недопустимый логин по умолчанию.")
    if not isinstance(password, str) or "\0" in password:
        raise ValueError("Недопустимый пароль в настройках.")
    return {label: parse_share(config[label]) for label in LABELS}, username, password


def save_settings(path, data):
    parse_settings(data)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    pending = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            pending = Path(file.name)
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.write("\n")
        pending.replace(path)
        pending = None
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def load_settings(path):
    try:
        return parse_settings(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return parse_settings(CLASSROOM_PROFILE)
    except (OSError, ValueError) as error:
        print(f"Не удалось загрузить настройки {path}: {error}. Используется учебный профиль.", file=sys.stderr)
        return parse_settings(CLASSROOM_PROFILE)


def build_login(room, seat):
    room, seat = room.strip(), seat.strip()
    if not re.fullmatch(r"[0-9]{1,6}", room) or not re.fullmatch(r"[0-9]{1,2}", seat):
        raise ValueError("Введи номер кабинета и номер места от 1 до 99.")
    if int(room) == 0 or int(seat) == 0:
        raise ValueError("Номер кабинета и места должны быть больше нуля.")
    return f"{room}-{int(seat):02d}"


def add_bookmark(uri, label, config_root=None):
    if config_root is None:
        config_root = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    bookmarks = config_root / "gtk-3.0" / "bookmarks"
    try:
        bookmarks.parent.mkdir(parents=True, exist_ok=True)
        with bookmarks.open("a+", encoding="utf-8") as file:
            file.seek(0)
            contents = file.read()
            for line in contents.splitlines():
                location, _, name = line.partition(" ")
                if location.rstrip("/") == uri.rstrip("/"):
                    return name == label
                if name == label:
                    return False
                if location and not urlsplit(location).scheme:
                    return False
            if contents and not contents.endswith("\n"):
                file.write("\n")
            file.write(f"{uri} {label}\n")
        return True
    except (OSError, UnicodeError, ValueError):
        return False


def load_desktop():
    import gi

    gi.require_version("Gtk", "4.0")
    from gi.repository import Gio, GLib, Gtk

    if "smb" not in Gio.Vfs.get_default().get_supported_uri_schemes():
        raise RuntimeError("Не найден сетевой модуль SMB для GVFS.")
    return Gio, GLib, Gtk


def install_desktop_dependencies():
    if manager := shutil.which("dnf", path=SYSTEM_PATH):
        command = [manager, "install", "-y", "python3-gobject", "gtk4", "gvfs-smb"]
    elif manager := shutil.which("apt-get", path=SYSTEM_PATH):
        command = [manager, "install", "-y", "python3-gi", "gir1.2-gtk-4.0", "gvfs-backends"]
    else:
        print("Установи PyGObject, GTK 4 и модуль SMB для GVFS из репозитория системы.", file=sys.stderr)
        return 1
    terminal = sys.stdin.isatty()
    if os.geteuid() != 0:
        helper = shutil.which("sudo" if terminal else "pkexec", path=SYSTEM_PATH)
        if not helper:
            print(f"Установи зависимости из терминала: sudo {shlex.join(command)}", file=sys.stderr)
            return 1
        command.insert(0, helper)
    if terminal:
        print(shlex.join(command))
        if input("Установить зависимости? [д/Н] ").strip().casefold() not in {"д", "да", "y", "yes"}:
            return 1
    try:
        result = subprocess.run(command, check=False)
    except OSError as error:
        print(error, file=sys.stderr)
        return 1
    if result.returncode != 0:
        return result.returncode
    os.environ["TEMP_CONNECT_DEPS_RELAUNCHED"] = "1"
    os.execv(sys.executable, [sys.executable, *sys.argv])


def make_window(application, Gio, GLib, Gtk, settings):
    shares, default_user, default_password = settings

    class SharesWindow(Gtk.ApplicationWindow):
        def __init__(self):
            super().__init__(application=application, title="Сетевые папки X и Z", default_width=460)
            self.results = {}
            self.targets = iter(())
            self.secret = ""
            self.save_password = False
            self.username = ""
            self.source = None
            self.uri = ""
            self.label = ""
            self.cancellable = None
            self.timer = None
            self.ask_count = 0
            self.close_requested = False
            self.connect("close-request", self.on_close)

            root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
            for edge in ("top", "bottom", "start", "end"):
                getattr(root, f"set_margin_{edge}")(22)
            self.set_child(root)
            heading = Gtk.Label(label="Подключение сетевых папок", xalign=0)
            heading.add_css_class("title-2")
            root.append(heading)

            form = Gtk.Grid(column_spacing=12, row_spacing=10)
            root.append(form)
            self.room = Gtk.Entry(placeholder_text="355", input_purpose=Gtk.InputPurpose.DIGITS, hexpand=True)
            self.seat = Gtk.Entry(placeholder_text="11", input_purpose=Gtk.InputPurpose.DIGITS, hexpand=True)
            self.password = Gtk.PasswordEntry(show_peek_icon=True, hexpand=True)
            self.password.set_text(default_password)
            for index, (caption, field) in enumerate((("Кабинет", self.room), ("Рабочее место", self.seat), ("Пароль SMB", self.password))):
                label = Gtk.Label(xalign=0, use_underline=True)
                label.set_label("_" + caption)
                label.set_mnemonic_widget(field)
                form.attach(label, 0, index, 1, 1)
                form.attach(field, 1, index, 1, 1)

            self.remember_password = Gtk.CheckButton(label="Запомнить пароль в системной связке ключей", active=True)
            root.append(self.remember_password)
            self.status = Gtk.Label(xalign=0, wrap=True)
            root.append(self.status)
            actions = Gtk.Box(spacing=8)
            self.connect_button = Gtk.Button(label="Подключить")
            self.connect_button.add_css_class("suggested-action")
            self.connect_button.connect("clicked", self.start)
            self.default_button = Gtk.Button(label=f"Использовать {default_user}")
            self.default_button.connect("clicked", self.start, True)
            self.default_button.set_tooltip_text("Использовать логин по умолчанию без ввода кабинета и места")
            actions.append(self.connect_button)
            if default_user:
                actions.append(self.default_button)
            root.append(actions)

            self.rows = {}
            for name, (host, share) in shares.items():
                row = Gtk.Box(spacing=10)
                text = Gtk.Label(label=f"{name} · {host}/{share}", xalign=0, hexpand=True, wrap=True)
                button = Gtk.Button(label=f"Открыть {name}", sensitive=False, valign=Gtk.Align.CENTER)
                button.connect("clicked", self.open_share, name)
                row.append(text)
                row.append(button)
                root.append(row)
                self.rows[name] = (text, button)

        def on_close(self, _window):
            self.close_requested = True
            if self.cancellable is not None:
                self.cancellable.cancel()
            self.secret = ""
            return False

        def start(self, _button, use_default=False):
            if self.cancellable is not None:
                return
            try:
                username = default_user if use_default else build_login(self.room.get_text(), self.seat.get_text())
            except ValueError as error:
                self.status.set_text(str(error))
                return
            secret = self.password.get_text()
            if not secret:
                self.status.set_text("Введи пароль SMB.")
                self.password.grab_focus()
                return
            self.secret = secret
            self.save_password = self.remember_password.get_active()
            self.username = username
            self.results.clear()
            self.targets = iter(shares)
            self.status.set_text(f"Подключение под {username}…")
            self.connect_button.set_sensitive(False)
            self.default_button.set_sensitive(False)
            for name, (text, button) in self.rows.items():
                text.set_text(f"{name} · ожидает подключения")
                button.set_sensitive(False)
            self.next_share()

        def next_share(self):
            if self.close_requested:
                return
            label = next(self.targets, None)
            if label is None:
                self.secret = ""
                self.status.set_text(f"Подключено папок: {len(self.results)} из {len(shares)}.")
                self.connect_button.set_sensitive(True)
                self.default_button.set_sensitive(True)
                return
            self.label = label
            self.mount(self.username)

        def mount(self, username):
            host, share = shares[self.label]
            self.uri = f"smb://{username}@{host}/{share.lower()}/"
            self.source = Gio.File.new_for_uri(self.uri)
            self.cancellable = Gio.Cancellable.new()
            self.timer = GLib.timeout_add_seconds(20, self.expire)
            self.ask_count = 0
            self.rows[self.label][0].set_text(f"{self.label} · вход под {username}…")
            operation = Gio.MountOperation.new()
            operation.connect("ask-password", self.answer_password, username)
            self.source.mount_enclosing_volume(Gio.MountMountFlags.NONE, operation, self.cancellable, self.mounted, username)

        def expire(self):
            self.timer = None
            self.cancellable.cancel()
            return GLib.SOURCE_REMOVE

        def answer_password(self, operation, _message, _user, domain, flags, username):
            self.ask_count += 1
            if self.ask_count > 1 or self.close_requested:
                operation.reply(Gio.MountOperationResult.ABORTED)
                return
            operation.set_username(username)
            operation.set_domain(domain or "")
            operation.set_password(self.secret)
            if self.save_password and flags & Gio.AskPasswordFlags.SAVING_SUPPORTED:
                operation.set_password_save(Gio.PasswordSave.PERMANENTLY)
            operation.reply(Gio.MountOperationResult.HANDLED)

        def mounted(self, source, answer, username):
            try:
                source.mount_enclosing_volume_finish(answer)
            except GLib.Error as error:
                if not error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.ALREADY_MOUNTED):
                    rejected = self.ask_count > 1 or error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.PERMISSION_DENIED)
                    cancelled = self.cancellable.is_cancelled()
                    self.finish_attempt()
                    if self.close_requested:
                        return
                    if rejected and not cancelled and default_user and username != default_user:
                        self.mount(default_user)
                        return
                    reason = "время ожидания истекло" if cancelled else "доступ отклонён" if rejected else error.message
                    self.rows[self.label][0].set_text(f"{self.label} · {reason} ({username})")
                    self.next_share()
                    return
            source.enumerate_children_async("standard::name", Gio.FileQueryInfoFlags.NONE, GLib.PRIORITY_DEFAULT, self.cancellable, self.verified, username)

        def verified(self, source, answer, username):
            cancelled = self.cancellable.is_cancelled()
            self.finish_attempt()
            if self.close_requested:
                return
            text, button = self.rows[self.label]
            try:
                listing = source.enumerate_children_finish(answer)
            except GLib.Error as error:
                reason = "время ожидания истекло" if cancelled else error.message
                text.set_text(f"{self.label} · каталог не читается ({reason})")
            else:
                listing.close_async(GLib.PRIORITY_DEFAULT, None, None, None)
                self.results[self.label] = self.uri
                button.set_sensitive(True)
                message = f"{self.label} · подключено под {username}"
                desktops = os.environ.get("XDG_CURRENT_DESKTOP", "").upper().split(":")
                if "GNOME" in desktops and not add_bookmark(self.uri, self.label):
                    message += " · закладку добавить не удалось"
                text.set_text(message)
            self.next_share()

        def finish_attempt(self):
            if self.timer is not None:
                GLib.source_remove(self.timer)
                self.timer = None
            self.cancellable = None

        def open_share(self, _button, label):
            try:
                Gio.AppInfo.launch_default_for_uri(self.results[label], None)
            except GLib.Error as error:
                self.status.set_text(f"Не удалось открыть {label}: {error.message}")

    return SharesWindow()


def main():
    parser = argparse.ArgumentParser(description="Подключение сетевых папок X и Z в окне TEMP Connect.")
    parser.add_argument("--desktop", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--connect-default", action="store_true", help="подключить X и Z с предзаполненным профилем при запуске")
    parser.add_argument("--check", action="store_true", help="проверить графические зависимости и окно без подключения к сети")
    commands = parser.add_subparsers(dest="command")
    configure = commands.add_parser("configure", help="задать адреса и логин по умолчанию")
    configure.add_argument("--x", required=True, metavar="//SERVER/SHARE")
    configure.add_argument("--z", required=True, metavar="//SERVER/SHARE")
    configure.add_argument("--username", default="", help="логин по умолчанию")
    configure.add_argument("--save-password", action="store_true", help="запросить пароль и сохранить локально")
    args = parser.parse_args()
    path = config_path()
    if args.command == "configure":
        if args.save_password and not sys.stdin.isatty():
            parser.error("Для сохранения пароля запусти configure в терминале.")
        data = {"shares": {"X": args.x, "Z": args.z}, "username": args.username}
        if args.save_password:
            data["password"] = getpass.getpass("Пароль SMB: ")
        try:
            save_settings(path, data)
        except (OSError, ValueError) as error:
            parser.error(str(error))
        print(f"Настройки сохранены в {path}")
        return 0
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        print("Открой программу в графическом сеансе Linux.", file=sys.stderr)
        return 1
    settings = load_settings(path)
    try:
        Gio, GLib, Gtk = load_desktop()
    except (ImportError, ValueError, RuntimeError) as error:
        print(f"Не удалось загрузить графический клиент: {error}", file=sys.stderr)
        if args.check or os.environ.get("TEMP_CONNECT_DEPS_RELAUNCHED"):
            return 1
        return install_desktop_dependencies()

    if args.check:
        test_app = Gtk.Application(application_id="local.tempconnect.Check", flags=Gio.ApplicationFlags.NON_UNIQUE)
        if not test_app.register():
            return 1
        window = make_window(test_app, Gio, GLib, Gtk, settings)
        window.close()
        print("TEMP Connect: графическое окно и модуль SMB готовы.")
        return 0

    application = Gtk.Application(application_id="local.tempconnect.Shares")
    def activate(app):
        window = app.get_active_window()
        if window is not None:
            window.present()
            return
        window = make_window(app, Gio, GLib, Gtk, settings)
        window.present()
        if args.connect_default and settings[1] and settings[2]:
            GLib.idle_add(window.default_button.emit, "clicked")

    application.connect("activate", activate)
    return application.run(sys.argv[:1])


if __name__ == "__main__":
    sys.exit(main())
