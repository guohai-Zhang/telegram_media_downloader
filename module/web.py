"""web ui for media download"""

import functools
import hmac
import logging
import os
import threading
from typing import Any, Callable, Dict, Tuple

from flask import Flask, jsonify, render_template, request
from flask_login import LoginManager, UserMixin, login_required, login_user
from loguru import logger
from werkzeug.serving import BaseWSGIServer, make_server

import utils
from module.app import Application
from module.download_stat import (
    DownloadState,
    file_download_speed,
    get_download_result,
    get_download_state,
    get_total_download_speed,
    set_download_state,
)
from module.gui_config import GuiError
from utils.crypto import AesBase64
from utils.format import format_byte

log = logging.getLogger("werkzeug")
log.setLevel(logging.ERROR)

_flask_app = Flask(__name__)

_flask_app.secret_key = "tdl"
_login_manager = LoginManager()
_login_manager.login_view = "login"
_login_manager.init_app(_flask_app)
web_login_users: dict = {}
deAesCrypt = AesBase64("1234123412ABCDEF", "ABCDEF1234123412")

# GUI mode state; stays empty when running as the CLI downloader
_gui: Dict[str, Any] = {
    "controller": None,
    "token": "",
    "native": None,
    # See register_gui / _check_gui_token. False keeps the desktop behaviour.
    "require_token_everywhere": False,
    # See register_gui. Caller-declared, never sniffed; reaches the shared
    # template as the `platform` variable.
    "platform": "desktop",
}
# the only Host names the GUI server answers to (it listens on 127.0.0.1)
_GUI_HOSTS = ("127.0.0.1", "localhost")
# What the footer shows where the token used to be. The real link is built in
# the page script and only ever reaches the clipboard - never the DOM, because
# the window is screenshot-able (and on Android the OS snapshots it by itself
# for the recents screen) and the token is the whole access control.
GUI_URL_TOKEN_PLACEHOLDER = "（已隐藏）"
# Name of the cookie that carries the token for requests which cannot set a
# header: page navigations and subresources (CSS, JS, fonts) the browser
# issues on its own. Planted from the ?token= on the first navigation.
GUI_COOKIE = "tdl_token"


class User(UserMixin):
    """Web Login User"""

    def __init__(self):
        self.sid = "root"

    @property
    def id(self):
        """ID"""
        return self.sid


@_login_manager.user_loader
def load_user(_):
    """
    Load a user object from the user ID.

    Returns:
        User: The user object.
    """
    return User()


def get_flask_app() -> Flask:
    """get flask app instance"""
    return _flask_app


def run_web_server(app: Application):
    """
    Runs a web server using the Flask framework.
    """

    get_flask_app().run(
        app.web_host, app.web_port, debug=app.debug_web, use_reloader=False
    )


# pylint: disable = W0603
def init_web(app: Application):
    """
    Set the value of the users variable.

    Args:
        users: The list of users to set.

    Returns:
        None.
    """
    global web_login_users
    if app.web_login_secret:
        web_login_users = {"root": app.web_login_secret}
    else:
        _flask_app.config["LOGIN_DISABLED"] = True
    if app.debug_web:
        threading.Thread(target=run_web_server, args=(app,)).start()
    else:
        threading.Thread(
            target=get_flask_app().run, daemon=True, args=(app.web_host, app.web_port)
        ).start()


def register_gui(
    controller: Any,
    token: str,
    native: Any = None,
    require_token_everywhere: bool = False,
    platform: str = "desktop",
) -> None:
    """Enable GUI mode: expose /api/* backed by `controller` and guarded by `token`.

    `native` is optional: it backs the /api/native/* routes (folder picker,
    reveal-in-Finder) that only make sense when a real app window exists.
    When it is not passed (or is None, e.g. the plain web/CLI server), those
    routes answer 404 instead of doing anything.

    `require_token_everywhere` extends the token check from /api/* and POSTs
    to *every* request, plain GET pages and static assets included. It is a
    caller-supplied switch rather than a platform test on purpose: the server
    has no business knowing what it runs on, and the difference is about who
    else can reach the loopback interface.

    Leave it False when the only processes that can reach the port belong to
    the user (the macOS app): pywebview's first page load carries no header,
    so turning it on there would block the GUI's own first paint.

    Pass it True when the loopback interface is shared with software the user
    did not choose - on Android every installed app can connect to
    127.0.0.1:<port> and the Host check does nothing against a local client
    that simply sends the right Host. Without this, `GET /get_download_list`
    alone hands out chat ids, message ids, file names and the full save path.

    `platform` names the shell the UI is rendered into ("desktop" or
    "android") and reaches the shared template as `platform`. Like
    `require_token_everywhere` it is declared by the caller instead of
    detected here: the server has no business probing what it runs on, and
    the single set of templates stays single. It carries no authority - it
    only decides what the page offers, e.g. whether the save directory is
    editable (the Android build has no folder picker; the directory comes
    down from the native layer).
    """
    _gui["controller"] = controller
    _gui["token"] = token
    _gui["native"] = native
    _gui["require_token_everywhere"] = require_token_everywhere
    _gui["platform"] = platform
    _flask_app.config["LOGIN_DISABLED"] = True


def make_web_server(host: str, port: int) -> Tuple[BaseWSGIServer, int]:
    """Create (not start) a server on host:port, or on a free port if it is taken.

    macOS 12+ uses port 5000 for AirPlay Receiver, so the default often collides.
    """
    try:
        server = make_server(host, port, _flask_app, threaded=True)
    except (OSError, SystemExit):
        # werkzeug 2.2 raises OSError here; 2.3+ prints a hint and calls sys.exit
        server = make_server(host, 0, _flask_app, threaded=True)
    return server, server.server_port


def _token_matches(given: str) -> bool:
    """Constant-time compare of a presented token against this launch's.

    An unset token matches nothing, so a half-initialised GUI mode fails
    closed rather than accepting the empty string from everyone.
    """
    expected = str(_gui["token"])
    if not expected:
        return False
    return hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


@_flask_app.before_request
def _check_gui_token():
    """Guard every GUI-mode request. Read this before changing anything below.

    Three checks, in order, and none of them is redundant:

    1. Host must be 127.0.0.1 or localhost. A DNS-rebinding page
       (evil.example re-resolved to 127.0.0.1) is same-origin with itself,
       so without this it could read whatever needs no token.

    2. /api/* and every POST must carry the token in the X-Token *header*,
       and only there. A custom header forces a CORS preflight, which a page
       open in the user's browser cannot satisfy; a cookie or a query string
       would be sent ambiently and would hand that page the API. So the
       cookie and the query string are deliberately NOT accepted here.

    3. Everything else - plain GET pages, static assets - needs the token too,
       but only when `require_token_everywhere` was set (see register_gui).
       Those requests are issued by the browser itself and cannot be given a
       header, so the token may also arrive as ?token= (the first navigation)
       or as the cookie that first navigation plants.

    The temptation a later reader will feel is to collapse 2 and 3 into one
    "needs a token" branch. Doing that would let the ambient cookie drive the
    API, which is exactly what check 2 exists to prevent.
    """
    is_api = request.path.startswith("/api/")
    if _gui["controller"] is None:
        return (jsonify({"ok": False, "error": "not found"}), 404) if is_api else None
    if request.host.rsplit(":", 1)[0].lower() not in _GUI_HOSTS:
        return jsonify({"ok": False, "error": "forbidden"}), 403
    if is_api or request.method == "POST":
        if not _token_matches(request.headers.get("X-Token", "")):
            return jsonify({"ok": False, "error": "forbidden"}), 403
    elif _gui["require_token_everywhere"]:
        presented = (
            request.headers.get("X-Token")
            or request.args.get("token")
            or request.cookies.get(GUI_COOKIE)
            or ""
        )
        if not _token_matches(presented):
            return jsonify({"ok": False, "error": "forbidden"}), 403
    return None


@_flask_app.after_request
def _plant_gui_cookie(response):
    """Turn a valid ?token= into the cookie later browser-issued requests use.

    Only the navigation that already proved it knows the token gets the
    cookie, and only in the strict mode that needs one; the desktop server
    never sets it. HttpOnly keeps it out of reach of page script (which uses
    the ?token= it was loaded with), and SameSite=Lax keeps a cross-site
    navigation from carrying it.

    The Host condition is the same one _check_gui_token applies first, and it
    is repeated on purpose: this hook runs on *every* response, including the
    403 that the Host check just produced. Without it a request with a valid
    ?token= but `Host: evil.example` would be refused and still be handed a
    Set-Cookie. Do not drop it because "the token was valid anyway" - the two
    hooks must share one precondition or they will drift apart.
    """
    if (
        _gui["controller"] is not None
        and _gui["require_token_everywhere"]
        and request.host.rsplit(":", 1)[0].lower() in _GUI_HOSTS
        and _token_matches(request.args.get("token") or "")
        and request.cookies.get(GUI_COOKIE) != _gui["token"]
    ):
        response.set_cookie(
            GUI_COOKIE,
            _gui["token"],
            httponly=True,
            samesite="Lax",
            path="/",
        )
    return response


def _api(view: Callable[[Any], Any]) -> Callable[[], Any]:
    """Call `view(controller)` and wrap the result or error as JSON."""

    @functools.wraps(view)
    def wrapper():
        """JSON wrapper around the view."""
        try:
            data = view(_gui["controller"])
        except GuiError as e:
            return jsonify({"ok": False, "error": e.message}), e.status
        except Exception as e:
            logger.exception(e)
            message = f"出错了：{type(e).__name__}，详情见日志"
            return jsonify({"ok": False, "error": message}), 500
        return jsonify({"ok": True, "data": data})

    return wrapper


def _json() -> Dict[str, Any]:
    """Request body as a dict; anything else counts as empty."""
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else {}


@_flask_app.route("/login", methods=["GET", "POST"])
def login():
    """
    Function to handle the login route.

    Parameters:
    - No parameters

    Returns:
    - If the request method is "POST" and the username and
      password match the ones in the web_login_users dictionary,
      it returns a JSON response with a code of "1".
    - Otherwise, it returns a JSON response with a code of "0".
    - If the request method is not "POST", it returns the rendered "login.html" template.
    """
    if request.method == "POST":
        username = "root"
        web_login_form = {}
        for key, value in request.form.items():
            if value:
                value = deAesCrypt.decrypt(value)
            web_login_form[key] = value

        if not web_login_form.get("password"):
            return jsonify({"code": "0"})

        password = web_login_form["password"]
        if username in web_login_users and web_login_users[username] == password:
            user = User()
            login_user(user)
            return jsonify({"code": "1"})

        return jsonify({"code": "0"})

    return render_template("login.html")


@_flask_app.route("/")
@login_required
def index():
    """Index html"""
    return render_template(
        "index.html",
        download_state=(
            "pause" if get_download_state() is DownloadState.Downloading else "continue"
        ),
        gui_mode=_gui["controller"] is not None,
        native_mode=_gui.get("native") is not None,
        platform=_gui.get("platform", "desktop"),
        # the address without the token; the page script appends the real one
        # only when the user asks for the link to be copied
        browser_url=f"{request.host_url}?token={GUI_URL_TOKEN_PLACEHOLDER}",
    )


@_flask_app.route("/get_download_status")
@login_required
def get_download_speed():
    """Get download speed"""
    return (
        '{ "download_speed" : "'
        + format_byte(get_total_download_speed())
        + '/s" , "upload_speed" : "0.00 B/s" } '
    )


@_flask_app.route("/set_download_state", methods=["POST"])
@login_required
def web_set_download_state():
    """Set download state"""
    state = request.args.get("state")

    if state == "continue" and get_download_state() is DownloadState.StopDownload:
        set_download_state(DownloadState.Downloading)
        return "pause"

    if state == "pause" and get_download_state() is DownloadState.Downloading:
        set_download_state(DownloadState.StopDownload)
        return "continue"

    return state


@_flask_app.route("/get_app_version")
def get_app_version():
    """Get telegram_media_downloader version"""
    return utils.__version__


@_flask_app.route("/get_download_list")
@login_required
def get_download_list():
    """get download list"""
    if request.args.get("already_down") is None:
        return "[]"

    already_down = request.args.get("already_down") == "true"

    result = []
    for chat_id, messages in get_download_result().items():
        for idx, value in messages.items():
            total_size = value["total_size"]
            if already_down and value["down_byte"] != total_size:
                continue
            progress = (
                round(value["down_byte"] / total_size * 100, 1) if total_size else 0
            )
            result.append(
                {
                    "chat": f"{chat_id}",
                    "id": f"{idx}",
                    "filename": os.path.basename(value["file_name"]),
                    "total_size": format_byte(total_size),
                    "download_progress": f"{progress}",
                    "download_speed": format_byte(file_download_speed(value)) + "/s",
                    "save_path": value["file_name"].replace("\\", "/"),
                }
            )

    return jsonify(result)


@_flask_app.route("/api/status")
@_api
def api_status(controller):
    """GUI state for the 1-second poll, plus the global pause/continue state"""
    data = dict(controller.status())
    data["paused"] = get_download_state() is DownloadState.StopDownload
    return data


@_flask_app.route("/api/config", methods=["GET"])
@_api
def api_get_config(controller):
    """Basic settings"""
    return controller.get_config()


@_flask_app.route("/api/config", methods=["POST"])
@_api
def api_save_config(controller):
    """Save basic settings"""
    controller.save_config(_json())


@_flask_app.route("/api/retry", methods=["POST"])
@_api
def api_retry(controller):
    """Reconnect after an error"""
    controller.retry()


@_flask_app.route("/api/login/phone", methods=["POST"])
@_api
def api_login_phone(controller):
    """Send the login code"""
    controller.send_code(str(_json().get("phone", "")))


@_flask_app.route("/api/login/code", methods=["POST"])
@_api
def api_login_code(controller):
    """Sign in with the code"""
    controller.sign_in(str(_json().get("code", "")))


@_flask_app.route("/api/login/password", methods=["POST"])
@_api
def api_login_password(controller):
    """Two-step verification password"""
    controller.check_password(str(_json().get("password", "")))


@_flask_app.route("/api/logout", methods=["POST"])
@_api
def api_logout(controller):
    """Log out of Telegram"""
    controller.log_out()


@_flask_app.route("/api/dialogs")
@_api
def api_dialogs(controller):
    """Joined channels and groups"""
    return controller.list_dialogs(request.args.get("refresh") == "1")


@_flask_app.route("/api/chats/resolve", methods=["POST"])
@_api
def api_resolve_chat(controller):
    """Look up a public chat by link"""
    return controller.resolve_chat(str(_json().get("link", "")))


@_flask_app.route("/api/chats", methods=["GET"])
@_api
def api_get_chats(controller):
    """Chats saved in config.yaml"""
    return controller.current_chats()


@_flask_app.route("/api/chats", methods=["POST"])
@_api
def api_save_chats(controller):
    """Save the selected chats"""
    body = _json()
    controller.save_chats(
        body.get("chat_ids"),
        body.get("max_file_sizes"),
        body.get("start_months"),
        body.get("skip_duplicate_media"),
        body.get("duplicate_min_size_mb"),
        body.get("backups"),
    )


@_flask_app.route("/api/download/start", methods=["POST"])
@_api
def api_download_start(controller):
    """Start downloading"""
    controller.start_download()


@_flask_app.route("/api/backup/start", methods=["POST"])
@_api
def api_backup_start(controller):
    """Back up to Saved Messages without downloading"""
    controller.start_backup()


@_flask_app.route("/api/download/stop", methods=["POST"])
@_api
def api_download_stop(controller):
    """Stop downloading"""
    controller.stop_download()


def _native() -> Any:
    """The registered native-actions object, or a 404 if there is none.

    Only the real app window registers one (see gui_main.NativeActions); the
    plain browser/CLI server and the web API tests leave it unset.
    """
    native = _gui.get("native")
    if native is None:
        raise GuiError("仅在应用窗口中可用", status=404)
    return native


@_flask_app.route("/api/native/choose_folder", methods=["POST"])
@_api
def api_choose_folder(_controller):
    """Native folder picker for the save path"""
    return _native().choose_folder()


@_flask_app.route("/api/native/open_log_folder", methods=["POST"])
@_api
def api_open_log_folder(_controller):
    """Reveal the log folder in Finder so users can send logs"""
    _native().open_log_folder()
