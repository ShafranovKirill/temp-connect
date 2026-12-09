"""Loopback-only browser interface for the Linux SMB client."""

import json
import os
import secrets
import shlex
import shutil
import subprocess
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ASSETS = {
    "": ("index.html", "text/html; charset=utf-8"),
    "style.css": ("style.css", "text/css; charset=utf-8"),
    "app.js": ("app.js", "text/javascript; charset=utf-8"),
}
POLICY = "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
SYSTEM_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"


def load_smb():
    try:
        from gi.repository import Gio, GLib
    except (ImportError, ValueError):
        return None
    if "smb" not in Gio.Vfs.get_default().get_supported_uri_schemes():
        return None
    return Gio, GLib


def mount_directory(smb, uri, username, password):
    Gio, GLib = smb
    context = GLib.MainContext.new()
    loop = GLib.MainLoop.new(context, False)
    cancellable = Gio.Cancellable.new()
    source = Gio.File.new_for_uri(uri)
    operation = Gio.MountOperation.new()
    prompts = 0
    outcome = (False, False, "Подключение не завершилось.")

    def finish(success, rejected, message):
        nonlocal outcome
        outcome = success, rejected, message
        loop.quit()

    def answer_password(op, _message, _user, domain, _flags):
        nonlocal prompts
        prompts += 1
        if prompts > 1:
            op.reply(Gio.MountOperationResult.ABORTED)
            return
        op.set_username(username)
        op.set_domain(domain or "")
        op.set_password(password)
        op.set_password_save(Gio.PasswordSave.NEVER)
        op.reply(Gio.MountOperationResult.HANDLED)

    def verify(file, answer):
        try:
            listing = file.enumerate_children_finish(answer)
        except GLib.Error as error:
            message = "Время ожидания истекло." if cancellable.is_cancelled() else error.message
            finish(False, False, message)
        else:
            listing.close_async(GLib.PRIORITY_DEFAULT, None, None, None)
            finish(True, False, "")

    def mounted(file, answer):
        try:
            file.mount_enclosing_volume_finish(answer)
        except GLib.Error as error:
            if not error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.ALREADY_MOUNTED):
                if cancellable.is_cancelled():
                    finish(False, False, "Время ожидания истекло.")
                else:
                    rejected = prompts > 1 or error.matches(Gio.io_error_quark(), Gio.IOErrorEnum.PERMISSION_DENIED)
                    finish(False, rejected, "Доступ отклонён." if rejected else error.message)
                return
        file.enumerate_children_async("standard::name", Gio.FileQueryInfoFlags.NONE, GLib.PRIORITY_DEFAULT, cancellable, verify)

    def expire(*_args):
        cancellable.cancel()
        return GLib.SOURCE_REMOVE

    timer = GLib.timeout_source_new_seconds(20)
    timer.set_callback(expire)
    operation.connect("ask-password", answer_password)
    context.push_thread_default()
    try:
        timer.attach(context)
        source.mount_enclosing_volume(Gio.MountMountFlags.NONE, operation, cancellable, mounted)
        loop.run()
    finally:
        timer.destroy()
        context.pop_thread_default()
    return outcome


def package_command():
    if manager := shutil.which("dnf", path=SYSTEM_PATH):
        return [manager, "install", "-y", "python3-gobject", "gtk4", "gvfs-smb"]
    if manager := shutil.which("apt-get", path=SYSTEM_PATH):
        return [manager, "install", "-y", "python3-gi", "gir1.2-gtk-4.0", "gvfs-backends"]
    return []


class WebState:
    def __init__(self, settings, build_login, add_bookmark):
        shares, self.default_user, self.default_password = settings
        self.build_login = build_login
        self.add_bookmark = add_bookmark
        self.smb = load_smb()
        self.lock = threading.Lock()
        self.installing = False
        self.running = False
        self.message = "" if self.smb else "Для подключения нужны системные пакеты SMB."
        self.shares = {
            label: {"host": host, "resource": resource, "state": "idle", "message": "", "open": False}
            for label, (host, resource) in shares.items()
        }
        self.locations = {}

    def snapshot(self):
        with self.lock:
            return {
                "ready": self.smb is not None, "installing": self.installing, "running": self.running,
                "default_user": self.default_user, "default_password": self.default_password,
                "message": self.message, "shares": {label: dict(row) for label, row in self.shares.items()},
            }

    def connect(self, payload):
        use_default = payload.get("use_default", False)
        password = payload.get("password", "")
        if not isinstance(use_default, bool) or not isinstance(password, str) or not password or "\0" in password:
            return False, "Введи пароль SMB."
        if use_default:
            username = self.default_user
            if not username:
                return False, "Логин по умолчанию не задан."
        else:
            room, seat = payload.get("room", ""), payload.get("seat", "")
            if not isinstance(room, str) or not isinstance(seat, str):
                return False, "Введи кабинет и рабочее место."
            try:
                username = self.build_login(room, seat)
            except ValueError as error:
                return False, str(error)
        with self.lock:
            if not self.smb:
                return False, "Сначала установи системные пакеты SMB."
            if self.running or self.installing:
                return False, "Дождись завершения текущей операции."
            self.running = True
            self.message = f"Подключение под {username}…"
            self.locations.clear()
            for row in self.shares.values():
                row.update(state="idle", message="", open=False)
        threading.Thread(target=self.connect_all, args=(username, password), daemon=True).start()
        return True, "Подключение началось."

    def connect_all(self, username, password):
        try:
            for label, row in self.shares.items():
                candidates = [username]
                if self.default_user and username != self.default_user:
                    candidates.append(self.default_user)
                for candidate in candidates:
                    uri = f"smb://{candidate}@{row['host']}/{row['resource'].lower()}/"
                    with self.lock:
                        row.update(state="working", message=f"Вход под {candidate}…")
                    success, rejected, message = mount_directory(self.smb, uri, candidate, password)
                    if success:
                        message = f"Подключено под {candidate}."
                        desktops = os.environ.get("XDG_CURRENT_DESKTOP", "").upper().split(":")
                        if "GNOME" in desktops and not self.add_bookmark(uri, label):
                            message += " Закладку добавить не удалось."
                        with self.lock:
                            self.locations[label] = uri
                            row.update(state="connected", message=message, open=True)
                        break
                    with self.lock:
                        row.update(state="error", message=message)
                    if not rejected:
                        break
        except Exception as error:
            with self.lock:
                for row in self.shares.values():
                    if row["state"] == "working":
                        row.update(state="error", message=f"Ошибка подключения ({type(error).__name__}).")
        finally:
            with self.lock:
                self.running = False
                self.message = f"Подключено папок: {len(self.locations)} из {len(self.shares)}."

    def open(self, payload):
        label = payload.get("label")
        if not isinstance(label, str):
            return False, "Выбери папку X или Z."
        with self.lock:
            uri = self.locations.get(label)
        if not uri:
            return False, "Папка ещё не подключена."
        Gio, GLib = self.smb
        try:
            Gio.AppInfo.launch_default_for_uri(uri, None)
        except GLib.Error as error:
            return False, f"Не удалось открыть папку: {error.message}"
        return True, "Папка открыта."

    def install(self, _payload):
        with self.lock:
            if self.smb:
                return True, "Зависимости уже установлены."
            if self.installing or self.running:
                return False, "Дождись завершения текущей операции."
            command = package_command()
            if not command:
                return False, "Установи PyGObject и GVFS SMB штатным менеджером пакетов."
            tty = False
            if os.geteuid() != 0:
                if helper := shutil.which("pkexec", path=SYSTEM_PATH):
                    command.insert(0, helper)
                elif os.isatty(0) and (helper := shutil.which("sudo", path=SYSTEM_PATH)):
                    command.insert(0, helper)
                    tty = True
                else:
                    return False, "Выполни в терминале: sudo " + shlex.join(command)
            self.installing = True
            self.message = "Подтверди установку в системном диалоге или терминале."
        threading.Thread(target=self.install_packages, args=(command, tty), daemon=True).start()
        return True, "Установщик запущен."

    def install_packages(self, command, tty):
        try:
            result = subprocess.run(command, stdin=None if tty else subprocess.DEVNULL, check=False)
            smb = load_smb() if result.returncode == 0 else None
            if smb:
                message = "Зависимости готовы. Можно подключить папки."
            elif result.returncode == 0:
                message = "Пакеты установлены. Закрой и заново открой TEMP Connect."
            else:
                message = f"Установка не закончена (код {result.returncode})."
        except OSError as error:
            smb = None
            message = f"Не удалось запустить установщик: {error.strerror}"
        with self.lock:
            self.smb, self.message, self.installing = smb, message, False


def make_server(state):
    prefix = f"/{secrets.token_urlsafe(24)}/"
    static = Path(__file__).resolve().with_name("web")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, _format, *_args):
            pass

        def reply(self, status, content, mime):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", POLICY)
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            try:
                self.wfile.write(content)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def json(self, status, data):
            self.reply(status, json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def route(self):
            if self.headers.get_all("Host") != [self.server.authority]:
                self.json(403, {"ok": False, "message": "Недопустимый адрес."})
                return None
            try:
                path = urlsplit(self.path).path
            except ValueError:
                path = ""
            if not path.startswith(prefix):
                self.json(404, {"ok": False, "message": "Страница не найдена."})
                return None
            return path[len(prefix):]

        def do_GET(self):
            route = self.route()
            if route is None:
                return
            if route == "api/state":
                self.json(200, state.snapshot())
            elif route in ASSETS:
                name, mime = ASSETS[route]
                try:
                    content = (static / name).read_bytes()
                except OSError:
                    self.json(500, {"ok": False, "message": "Файлы веб-интерфейса не найдены."})
                else:
                    self.reply(200, content, mime)
            else:
                self.json(404, {"ok": False, "message": "Страница не найдена."})

        def do_POST(self):
            route = self.route()
            if route is None:
                return
            if self.headers.get_all("Origin") != [f"http://{self.server.authority}"]:
                self.json(403, {"ok": False, "message": "Запрос отклонён."})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 8192 or self.headers.get_content_type() != "application/json":
                    raise ValueError
                self.connection.settimeout(5)
                payload = json.loads(self.rfile.read(size))
                if not isinstance(payload, dict):
                    raise ValueError
            except (ValueError, UnicodeError, OSError):
                self.json(400, {"ok": False, "message": "Некорректный запрос."})
                return
            actions = {"api/connect": state.connect, "api/open": state.open, "api/install": state.install}
            if route == "api/stop":
                if state.snapshot()["installing"] or state.snapshot()["running"]:
                    self.json(409, {"ok": False, "message": "Сначала дождись завершения операции."})
                    return
                self.json(200, {"ok": True, "message": "Программа завершена."})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
            elif route in actions:
                ok, message = actions[route](payload)
                self.json(200 if ok else 400, {"ok": ok, "message": message})
            else:
                self.json(404, {"ok": False, "message": "Страница не найдена."})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.authority = f"127.0.0.1:{server.server_port}"
    return server, f"http://{server.authority}{prefix}"


def launch(settings, build_login, add_bookmark):
    state = WebState(settings, build_login, add_bookmark)
    server, url = make_server(state)
    print(f"TEMP Connect: {url}", flush=True)
    with server:
        try:
            webbrowser.open(url)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
