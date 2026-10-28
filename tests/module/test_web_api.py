"""test GUI web api"""

import json
import os
import platform
import socket
import unittest

from module import download_stat, web
from module.gui_config import GuiError, InvalidState

TOKEN = "tok-123"


class FakeController:
    def __init__(self):
        self.received = []
        self.raise_on = {}

    def _call(self, name, *args):
        self.received.append((name,) + args)
        if name in self.raise_on:
            raise self.raise_on[name]
        return {"called": name}

    def status(self):
        return self._call("status")

    def get_config(self):
        return self._call("get_config")

    def save_config(self, form):
        self._call("save_config", form)

    def retry(self):
        self._call("retry")

    def send_code(self, phone):
        self._call("send_code", phone)

    def sign_in(self, code):
        self._call("sign_in", code)

    def check_password(self, password):
        self._call("check_password", password)

    def log_out(self):
        self._call("log_out")

    def list_dialogs(self, refresh=False):
        return self._call("list_dialogs", refresh)

    def resolve_chat(self, link):
        return self._call("resolve_chat", link)

    def current_chats(self):
        return self._call("current_chats")

    def save_chats(
        self,
        chat_ids,
        max_file_sizes=None,
        start_months=None,
        skip_duplicate_media=None,
        duplicate_min_size_mb=None,
        backups=None,
    ):
        self._call(
            "save_chats",
            chat_ids,
            max_file_sizes,
            start_months,
            skip_duplicate_media,
            duplicate_min_size_mb,
            backups,
        )

    def start_download(self):
        self._call("start_download")

    def start_backup(self):
        self._call("start_backup")

    def stop_download(self):
        self._call("stop_download")


class FakeNative:
    def __init__(self):
        self.calls = []

    def choose_folder(self):
        self.calls.append("choose_folder")
        return "/tmp/chosen"

    def open_log_folder(self):
        self.calls.append("open_log_folder")


class WebApiTestCase(unittest.TestCase):
    def setUp(self):
        download_stat.reset_download_stat()
        self.login_disabled = web.get_flask_app().config.get("LOGIN_DISABLED", False)
        self.controller = FakeController()
        web.register_gui(self.controller, TOKEN)
        self.client = web.get_flask_app().test_client()
        self.headers = {"X-Token": TOKEN}

    def tearDown(self):
        web._gui["controller"] = None
        web._gui["token"] = ""
        web._gui["native"] = None
        web._gui["platform"] = "desktop"
        web.get_flask_app().config["LOGIN_DISABLED"] = self.login_disabled
        download_stat.reset_download_stat()

    def test_api_requires_token(self):
        self.assertEqual(self.client.get("/api/status").status_code, 403)
        self.assertEqual(
            self.client.get("/api/status", headers={"X-Token": "bad"}).status_code, 403
        )
        res = self.client.get("/api/status", headers=self.headers)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            res.get_json(),
            {"ok": True, "data": {"called": "status", "paused": False}},
        )

    def test_status_reports_pause_state(self):
        download_stat.set_download_state(download_stat.DownloadState.StopDownload)
        res = self.client.get("/api/status", headers=self.headers)
        self.assertIs(res.get_json()["data"]["paused"], True)
        download_stat.set_download_state(download_stat.DownloadState.Downloading)
        res = self.client.get("/api/status", headers=self.headers)
        self.assertIs(res.get_json()["data"]["paused"], False)

    def test_foreign_host_is_forbidden_in_gui_mode(self):
        # DNS rebinding: a page on evil.example re-resolved to 127.0.0.1
        evil = {"Host": "evil.example:5000", "X-Token": TOKEN}
        for path in ("/", "/get_download_list?already_down=false", "/api/status"):
            with self.subTest(path=path):
                res = self.client.get(path, headers=evil)
                self.assertEqual(res.status_code, 403)
                self.assertEqual(res.get_json(), {"ok": False, "error": "forbidden"})
        res = self.client.post("/api/download/start", headers=evil)
        self.assertEqual(res.status_code, 403)
        self.assertNotIn(("start_download",), self.controller.received)

    def test_local_hosts_are_allowed_in_gui_mode(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        for host in ("127.0.0.1:5000", "localhost:5123", "LOCALHOST", "127.0.0.1"):
            with self.subTest(host=host):
                headers = dict(self.headers, Host=host)
                res = self.client.get("/api/status", headers=headers)
                self.assertEqual(res.status_code, 200)

    def test_host_is_not_checked_in_cli_mode(self):
        web._gui["controller"] = None
        res = self.client.get(
            "/get_download_list?already_down=false",
            headers={"Host": "evil.example:5000"},
        )
        self.assertEqual(res.status_code, 200)

    def test_non_ascii_token_is_forbidden_not_500(self):
        res = self.client.get("/api/status", headers={"X-Token": "tök"})
        self.assertEqual(res.status_code, 403)

    def test_existing_post_routes_require_token_in_gui_mode(self):
        res = self.client.post("/set_download_state?state=pause")
        self.assertEqual(res.status_code, 403)
        res = self.client.post("/set_download_state?state=pause", headers=self.headers)
        self.assertEqual(res.status_code, 200)

    def test_api_is_404_without_gui(self):
        web._gui["controller"] = None
        self.assertEqual(
            self.client.get("/api/status", headers=self.headers).status_code, 404
        )

    def test_errors_are_json(self):
        cases = [
            (GuiError("坏了"), 400, "坏了"),
            (InvalidState(), 409, "当前状态下不能执行这个操作"),
            (RuntimeError("boom"), 500, "出错了：RuntimeError，详情见日志"),
        ]
        for error, status, message in cases:
            with self.subTest(error=error):
                self.controller.raise_on["start_download"] = error
                res = self.client.post("/api/download/start", headers=self.headers)
                self.assertEqual(res.status_code, status)
                self.assertEqual(res.get_json(), {"ok": False, "error": message})

    def test_routes_forward_arguments(self):
        h = self.headers
        self.client.post("/api/config", json={"api_id": "1"}, headers=h)
        self.client.post("/api/retry", headers=h)
        self.client.post("/api/login/phone", json={"phone": "+1"}, headers=h)
        self.client.post("/api/login/code", json={"code": "123"}, headers=h)
        self.client.post("/api/login/password", json={"password": "pw"}, headers=h)
        self.client.post("/api/logout", headers=h)
        self.client.get("/api/dialogs?refresh=1", headers=h)
        self.client.get("/api/dialogs", headers=h)
        self.client.post("/api/chats/resolve", json={"link": "t.me/x"}, headers=h)
        self.client.get("/api/chats", headers=h)
        self.client.post(
            "/api/chats",
            json={
                "chat_ids": [1, "a"],
                "max_file_sizes": {"1": 300},
                "start_months": {"1": "2024-06"},
                "skip_duplicate_media": False,
                "duplicate_min_size_mb": 5,
                "backups": {"1": {"enabled": True, "end_month": "2026-09"}},
            },
            headers=h,
        )
        self.client.post("/api/download/start", headers=h)
        self.client.post("/api/backup/start", headers=h)
        self.client.post("/api/download/stop", headers=h)
        self.client.get("/api/config", headers=h)
        self.assertEqual(
            self.controller.received,
            [
                ("save_config", {"api_id": "1"}),
                ("retry",),
                ("send_code", "+1"),
                ("sign_in", "123"),
                ("check_password", "pw"),
                ("log_out",),
                ("list_dialogs", True),
                ("list_dialogs", False),
                ("resolve_chat", "t.me/x"),
                ("current_chats",),
                (
                    "save_chats",
                    [1, "a"],
                    {"1": 300},
                    {"1": "2024-06"},
                    False,
                    5,
                    {"1": {"enabled": True, "end_month": "2026-09"}},
                ),
                ("start_download",),
                ("start_backup",),
                ("stop_download",),
                ("get_config",),
            ],
        )

    def test_non_object_json_body_is_treated_as_empty(self):
        self.client.post(
            "/api/login/phone",
            data="[1]",
            headers=dict(self.headers, **{"Content-Type": "application/json"}),
        )
        self.assertEqual(self.controller.received, [("send_code", "")])

    def test_download_list_is_valid_json_with_hostile_names(self):
        name = '/tmp/x/a"b<img src=x onerror=alert(1)>.mp4'
        download_stat.get_download_result()[-100] = {
            7: {
                "down_byte": 50,
                "total_size": 100,
                "file_name": name,
                "download_speed": 10,
            },
            8: {
                "down_byte": 0,
                "total_size": 0,
                "file_name": "/tmp/empty.bin",
                "download_speed": 0,
            },
        }
        res = self.client.get("/get_download_list?already_down=false")
        rows = json.loads(res.data)
        self.assertEqual(rows[0]["filename"], 'a"b<img src=x onerror=alert(1)>.mp4')
        self.assertEqual(rows[0]["download_progress"], "50.0")
        self.assertEqual(rows[1]["download_progress"], "0")

    @unittest.skipIf(platform.system() == "Windows", "SO_REUSEADDR differs on Windows")
    def test_make_web_server_falls_back_when_port_taken(self):
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        blocker.bind(("127.0.0.1", 0))
        blocker.listen(1)
        taken = blocker.getsockname()[1]
        try:
            server, port = web.make_web_server("127.0.0.1", taken)
            try:
                self.assertNotEqual(port, taken)
                self.assertGreater(port, 0)
            finally:
                server.server_close()
        finally:
            blocker.close()

    def test_index_renders_gui_mode_flag(self):
        res = self.client.get("/")
        self.assertIn(b"static/gui/gui.js", res.data)
        self.assertIn('lay-id="uploading">上传中'.encode(), res.data)
        self.assertIn(b'id="upload_list"', res.data)
        self.assertIn(b'id="upload_speed_title"', res.data)
        self.assertIn('lay-id="skipped">已跳过'.encode(), res.data)
        self.assertIn(b'id="skip_list"', res.data)
        web._gui["controller"] = None
        web.get_flask_app().config["LOGIN_DISABLED"] = True
        res = self.client.get("/")
        self.assertNotIn(b"static/gui/gui.js", res.data)
        self.assertNotIn(b'lay-id="uploading"', res.data)

    def test_index_renders_native_mode_flag(self):
        res = self.client.get("/")
        self.assertIn(b'data-native="0"', res.data)
        web.register_gui(self.controller, TOKEN, native=FakeNative())
        res = self.client.get("/")
        self.assertIn(b'data-native="1"', res.data)

    def test_android_platform_renders_save_path_readonly(self):
        # the Android build has no folder picker and no editable path: the
        # save directory is handed down by the native layer.
        web.register_gui(self.controller, TOKEN, platform="android")
        res = self.client.get("/")
        self.assertIn(b'data-platform="android"', res.data)
        self.assertIn(b'name="save_path" readonly', res.data)

    def test_desktop_platform_keeps_save_path_editable(self):
        res = self.client.get("/")
        self.assertIn(b'data-platform="desktop"', res.data)
        self.assertIn(b'name="save_path"', res.data)
        self.assertNotIn(b'name="save_path" readonly', res.data)

    def test_footer_never_renders_the_full_token(self):
        # The footer used to show the live token. On Android the OS snapshots
        # the window for the recents screen with no user action at all, and
        # there the token is the whole access control - so neither platform
        # prints it any more.
        for name in ("desktop", "android"):
            web.register_gui(self.controller, TOKEN, platform=name)
            res = self.client.get("/")
            self.assertNotIn(TOKEN.encode(), res.data)

    def test_desktop_keeps_the_copy_link_affordance(self):
        res = self.client.get("/")
        self.assertIn("?token=（已隐藏）".encode(), res.data)
        self.assertIn("复制带 token 的链接".encode(), res.data)
        self.assertIn(b'id="btn_copy_url"', res.data)

    def test_android_has_no_copy_link_button(self):
        # The copy button puts the full token link on the system clipboard,
        # which on Android 12 and below any foreground app can read and
        # clipboard managers mirror with no expiry - the same leak the
        # in-page token was removed for. There is also no second browser on
        # the phone to paste it into.
        web.register_gui(self.controller, TOKEN, platform="android")
        res = self.client.get("/")
        self.assertNotIn("复制带 token 的链接".encode(), res.data)
        self.assertNotIn(b'id="btn_copy_url"', res.data)
        self.assertNotIn(b'id="gui_url"', res.data)

    def test_page_script_never_writes_the_token_into_the_field(self):
        # The elision only holds if the client script does not put the token
        # back into the visible #gui_url field after load.
        root = os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )
        with open(
            os.path.join(root, "module", "static", "gui", "gui.js"), encoding="utf-8"
        ) as f:
            source = f.read()
        self.assertNotIn("#gui_url').val(", source)
        self.assertNotIn('#gui_url").val(', source)

    def test_native_routes_404_without_native(self):
        for path in ("choose_folder", "open_log_folder"):
            res = self.client.post(f"/api/native/{path}", headers=self.headers)
            self.assertEqual(res.status_code, 404)
            self.assertEqual(res.get_json(), {"ok": False, "error": "仅在应用窗口中可用"})

    def test_native_routes_forward_to_native_object(self):
        native = FakeNative()
        web.register_gui(self.controller, TOKEN, native=native)
        res = self.client.post("/api/native/choose_folder", headers=self.headers)
        self.assertEqual(res.get_json(), {"ok": True, "data": "/tmp/chosen"})
        res = self.client.post("/api/native/open_log_folder", headers=self.headers)
        self.assertEqual(res.get_json(), {"ok": True, "data": None})
        self.assertEqual(native.calls, ["choose_folder", "open_log_folder"])

    def test_pause_keeps_the_downloading_list(self):
        download_stat.get_download_result()[-100] = {
            7: {
                "down_byte": 50,
                "total_size": 100,
                "file_name": "/tmp/a.mp4",
                "download_speed": 1,
            }
        }
        res = self.client.post("/set_download_state?state=pause", headers=self.headers)
        self.assertEqual(res.status_code, 200)
        rows = json.loads(self.client.get("/get_download_list?already_down=false").data)
        self.assertEqual([row["id"] for row in rows], ["7"])


class StrictTokenTestCase(unittest.TestCase):
    """`require_token_everywhere=True` must cover plain GETs as well.

    On the desktop the server is reachable only by the user's own processes,
    so the token-free GET pages are harmless. On Android every installed app
    shares the loopback interface, and `GET /get_download_list` hands out chat
    ids, message ids, file names and the full local save path. Hence the switch.
    """

    def setUp(self):
        download_stat.reset_download_stat()
        self.login_disabled = web.get_flask_app().config.get("LOGIN_DISABLED", False)
        self.controller = FakeController()

    def tearDown(self):
        web._gui["controller"] = None
        web._gui["token"] = ""
        web._gui["native"] = None
        web._gui["platform"] = "desktop"
        web._gui["require_token_everywhere"] = False
        web.get_flask_app().config["LOGIN_DISABLED"] = self.login_disabled
        download_stat.reset_download_stat()

    def _client(self, strict):
        web.register_gui(self.controller, TOKEN, require_token_everywhere=strict)
        return web.get_flask_app().test_client()

    def test_desktop_get_pages_stay_token_free(self):
        # pywebview loads the first page with no token in any header, so this
        # must not regress: the desktop GUI would block its own first paint.
        client = self._client(False)
        self.assertEqual(client.get("/get_app_version").status_code, 200)
        self.assertEqual(client.get("/get_download_list").status_code, 200)

    def test_strict_mode_refuses_get_without_token(self):
        client = self._client(True)
        self.assertEqual(client.get("/get_download_list").status_code, 403)
        self.assertEqual(client.get("/get_app_version").status_code, 403)
        self.assertEqual(client.get("/static/gui/gui.js").status_code, 403)
        self.assertEqual(client.get("/get_download_list?token=bad").status_code, 403)

    def test_strict_mode_accepts_query_token_and_sets_cookie(self):
        client = self._client(True)
        res = client.get(f"/get_download_list?token={TOKEN}")
        self.assertEqual(res.status_code, 200)
        planted = res.headers.get("Set-Cookie", "")
        self.assertIn(f"{web.GUI_COOKIE}={TOKEN}", planted)
        self.assertIn("HttpOnly", planted)
        # the cookie the first navigation left behind carries the subresource
        # and in-page navigation requests that follow it
        self.assertEqual(client.get("/get_download_list").status_code, 200)
        self.assertEqual(client.get("/static/gui/gui.js").status_code, 200)

    def test_strict_mode_accepts_the_header_too(self):
        client = self._client(True)
        res = client.get("/get_download_list", headers={"X-Token": TOKEN})
        self.assertEqual(res.status_code, 200)

    def test_strict_mode_keeps_api_header_only(self):
        # The custom header forces a CORS preflight, which is what keeps a page
        # open elsewhere from driving the API. A cookie would not, so neither
        # the cookie nor the query string may ever be enough for /api/*.
        client = self._client(True)
        self.assertEqual(client.get(f"/api/status?token={TOKEN}").status_code, 403)
        client.get(f"/get_download_list?token={TOKEN}")  # plants the cookie
        self.assertEqual(client.get("/api/status").status_code, 403)
        self.assertEqual(
            client.get("/api/status", headers={"X-Token": TOKEN}).status_code, 200
        )

    def test_foreign_host_is_never_handed_a_cookie(self):
        # the after_request hook must share the before_request precondition,
        # or a 403'd foreign-Host request still walks away with a Set-Cookie
        client = self._client(True)
        res = client.get(
            f"/get_download_list?token={TOKEN}", headers={"Host": "evil.example"}
        )
        self.assertEqual(res.status_code, 403)
        self.assertNotIn(web.GUI_COOKIE, res.headers.get("Set-Cookie", ""))

    def test_strict_mode_still_checks_the_host(self):
        client = self._client(True)
        res = client.get(
            f"/get_download_list?token={TOKEN}", headers={"Host": "evil.example"}
        )
        self.assertEqual(res.status_code, 403)
