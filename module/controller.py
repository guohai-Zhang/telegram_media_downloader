"""GUI controller: owns the Telegram client and the app state machine.

Flask request threads call the public methods. Every Telegram call runs on
the asyncio loop thread through run_coroutine_threadsafe, so this class is
the only place where threads and asyncio meet.
"""

import asyncio
import concurrent.futures
import contextlib
import threading
from enum import Enum
from typing import Any, Callable, Dict, Iterator, List, Optional

import pyrogram
from loguru import logger
from pyrogram import raw
from pyrogram.enums import ChatType
from pyrogram.errors import (
    ApiIdInvalid,
    ApiIdPublishedFlood,
    ChannelInvalid,
    ChannelPrivate,
    FloodWait,
    PasswordHashInvalid,
    PeerIdInvalid,
    PhoneCodeExpired,
    PhoneCodeInvalid,
    PhoneNumberInvalid,
    SessionPasswordNeeded,
    Unauthorized,
    UsernameInvalid,
    UsernameNotOccupied,
)

from module.gui_config import (
    PHONE_ERROR,
    ChatId,
    GuiError,
    InvalidState,
    find_chat,
    merge_chats,
    normalize_phone,
    parse_chat_link,
    read_basic_config,
    read_chats,
    set_max_file_sizes,
    set_backups,
    set_start_months,
    unique_chat_ids,
    validate_basic_config,
    validate_duplicate_min_size,
    validate_max_file_sizes,
    validate_skip_duplicate_media,
    validate_backups,
    validate_start_months,
    write_basic_config,
    write_chats,
    write_duplicate_options,
)

CONNECT_TIMEOUT = 20
CALL_TIMEOUT = 60
STOP_WAIT = 30
NETWORK_ERROR = "连接 Telegram 失败，请检查网络和代理设置"
API_ERROR = "API 凭证无效，请检查 api_id 和 api_hash"
REVOKED_NOTICE = "登录已失效，请重新登录"
_TIMEOUTS = (asyncio.TimeoutError, concurrent.futures.TimeoutError, OSError)
# errors that only need a message; the state stays where it is
_SIMPLE_ERRORS = (
    (PhoneNumberInvalid, PHONE_ERROR),
    (PhoneCodeInvalid, "验证码不正确"),
    (PasswordHashInvalid, "两步验证密码不正确"),
)
LISTED_CHAT_TYPES = (ChatType.CHANNEL, ChatType.SUPERGROUP, ChatType.GROUP)
_CHAT_NOT_FOUND = (
    UsernameInvalid,
    UsernameNotOccupied,
    ChannelInvalid,
    ChannelPrivate,
    PeerIdInvalid,
    KeyError,
    ValueError,
)


def _connection_key(app: Any) -> tuple:
    """Settings that require a new Telegram client when they change."""
    return (str(app.api_id), str(app.api_hash), dict(app.proxy or {}))


class State(Enum):
    """Controller states; the value is what the web page sees."""

    NEED_CONFIG = "need_config"
    CONNECTING = "connecting"
    ERROR = "error"
    LOGGED_OUT = "logged_out"
    CODE_SENT = "code_sent"
    NEED_PASSWORD = "need_password"
    READY = "ready"
    DOWNLOADING = "downloading"
    STOPPING = "stopping"


def describe_chat(chat: Any) -> Dict[str, Any]:
    """The fields of a pyrogram Chat that the page needs."""
    return {
        "id": chat.id,
        "title": chat.title or chat.first_name or str(chat.id),
        "type": chat.type.name.lower(),
        "username": chat.username or "",
    }


def describe_user(user: Any) -> Dict[str, str]:
    """The fields of a pyrogram User that the page needs."""
    name = " ".join(part for part in (user.first_name, user.last_name) if part)
    return {"username": user.username or "", "name": name}


# pylint: disable = R0902
class Controller:
    """State machine behind the GUI; see the spec for the transition diagram."""

    def __init__(
        self,
        app: Any,
        loop: asyncio.AbstractEventLoop,
        client_factory: Callable[[], Any],
        downloader: Any,
        config_path: str,
    ):
        self._app = app
        self._loop = loop
        self._client_factory = client_factory
        self._downloader = downloader
        self._config_path = config_path
        self._client: Any = None
        self._state = State.NEED_CONFIG
        self._error = ""
        self._notice = ""
        self._password_hint = ""
        self._me: Optional[Dict[str, str]] = None
        self._phone = ""
        self._phone_code_hash = ""
        self._dialogs: Optional[List[Dict[str, Any]]] = None
        self._resolved: Dict[Any, Dict[str, Any]] = {}
        # guards the fields above; held only briefly, never across a Telegram call
        self._state_lock = threading.RLock()
        # one user operation at a time; a second click gets a 409 instead of queueing
        self._op_lock = threading.Lock()
        self._connect_future: Optional[concurrent.futures.Future] = None
        self._watch_future: Optional[concurrent.futures.Future] = None
        # the one tracked stop, shared by stop_download/_watch_until_finished/shutdown
        self._stop_future: Optional[concurrent.futures.Future] = None

    # ---- state helpers

    @property
    def state(self) -> State:
        """Current state."""
        with self._state_lock:
            return self._state

    def _set_state(self, state: State, error: str = "") -> None:
        """Change state; any state but NEED_PASSWORD clears the password hint."""
        with self._state_lock:
            self._state = state
            self._error = error
            if state is not State.NEED_PASSWORD:
                self._password_hint = ""

    def _require(self, *states: State) -> None:
        """Raise InvalidState unless the current state is one of `states`."""
        with self._state_lock:
            if self._state not in states:
                raise InvalidState()

    def _run(self, coro: Any, timeout: float = CALL_TIMEOUT) -> Any:
        """Run a coroutine on the loop thread and wait for its result."""
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    def _client_call(self, method: str, *args: Any) -> Any:
        """Call a Telegram client method on the loop thread and wait for its result.

        pyrogram wraps every Client method in an async-to-sync layer: called from
        a request thread it would run the call right there on a throwaway loop
        (and fail with "attached to a different loop"). Looking the method up
        inside a coroutine on our loop makes it return a plain coroutine instead.
        """

        async def call() -> Any:
            return await getattr(self._client, method)(*args)

        return self._run(call())

    @contextlib.contextmanager
    def _operation(self, *states: State) -> Iterator[None]:
        """Run one user operation: reject concurrent ones, check state, map errors."""
        if not self._op_lock.acquire(blocking=False):
            raise GuiError("正在处理上一个操作，请稍候", status=409)
        try:
            self._require(*states)
            try:
                yield
            except GuiError:
                raise
            except Exception as e:
                raise self._map_error(e) from e
        finally:
            self._op_lock.release()

    def _map_error(self, e: BaseException, change_state: bool = True) -> GuiError:
        """Translate an exception into a user-facing error, updating state if needed."""
        if isinstance(e, FloodWait):
            return GuiError(f"操作太频繁，请 {e.value} 秒后再试")
        for error_type, message in _SIMPLE_ERRORS:
            if isinstance(e, error_type):
                return GuiError(message)
        if isinstance(e, (ApiIdInvalid, ApiIdPublishedFlood)):
            if change_state:
                self._set_state(State.NEED_CONFIG, API_ERROR)
            return GuiError(API_ERROR)
        if isinstance(e, _TIMEOUTS):
            if change_state:
                self._set_state(State.ERROR, NETWORK_ERROR)
            return GuiError(NETWORK_ERROR, status=502)
        logger.exception(e)
        message = f"出错了：{type(e).__name__}，详情见日志"
        if change_state:
            self._set_state(State.ERROR, message)
        return GuiError(message, status=500)

    # ---- status

    def status(self) -> Dict[str, Any]:
        """Snapshot for the page's 1-second poll."""
        with self._state_lock:
            configs = list(self._app.chat_download_config.values())
            return {
                "state": self._state.value,
                "error": self._error,
                "notice": self._notice,
                "password_hint": self._password_hint,
                "me": self._me,
                "chat_count": len(configs),
                "progress": {
                    "total": sum(c.node.total_task for c in configs),
                    "done": sum(c.finish_task for c in configs),
                    # files actually downloaded; total/done count every message
                    "downloaded": self._app.total_download_task,
                },
                "backup": self._downloader.backup_status(),
                "uploads": self._downloader.upload_status(),
                "skips": self._downloader.skip_status(),
                # month being worked through + its videos still queued
                "month": self._downloader.month_status(),
                # "download" or "backup": what a DOWNLOADING run is busy with
                "phase": self._downloader.run_phase()
                if self._state is State.DOWNLOADING
                else "",
            }

    def set_notice(self, notice: str) -> None:
        """Show a one-off message in the status bar (e.g. config was repaired)."""
        with self._state_lock:
            self._notice = notice

    # ---- connection

    def start(self) -> None:
        """Called once at startup: connect if credentials are configured."""
        if self._app.api_id and self._app.api_hash:
            self._begin_connect(clear_notice=False)
        else:
            self._set_state(State.NEED_CONFIG)

    def retry(self) -> None:
        """Reconnect after a connection error.

        Goes through `_operation` so a second concurrent click gets the 409
        "正在处理上一个操作" instead of racing `_begin_connect` and starting
        two connects.
        """
        with self._operation(State.ERROR):
            self._begin_connect()

    def _begin_connect(self, clear_notice: bool = True) -> None:
        """Start (or restart) connecting in the background.

        `clear_notice` reaches `_finish_login` if the saved session logs
        straight in. start() passes False: the silent login at launch must
        not wipe a startup repair notice before anyone has seen it.
        """
        with self._state_lock:
            if self._connect_future is not None and not self._connect_future.done():
                self._connect_future.cancel()
            self._state = State.CONNECTING
            self._error = ""
            self._me = None
            self._dialogs = None
            self._resolved = {}
            self._connect_future = asyncio.run_coroutine_threadsafe(
                self._connect(clear_notice), self._loop
            )

    async def _connect(self, clear_notice: bool = True) -> None:
        """Create a fresh client and connect; ends in READY, LOGGED_OUT or ERROR.

        CONNECT_TIMEOUT bounds `client_factory()` + `client.connect()` *and*,
        when the session is already authorized, the whole finish-login
        sequence that follows — pyrogram's own retry loop can otherwise keep
        GetState/get_me spinning for minutes after a proxy drops the
        connection mid-handshake. Creating the client is inside the guarded
        block too, so a `client_factory()` failure ends in ERROR instead of
        leaving an exception on an unread future.
        """
        await self._disconnect()
        client = None
        try:
            client = self._client_factory()
            self._client = client
            await asyncio.wait_for(
                self._connect_and_login(client, clear_notice), CONNECT_TIMEOUT
            )
        except Exception as e:
            await self._handle_connect_failure(client, e)

    async def _connect_and_login(self, client: Any, clear_notice: bool = True) -> None:
        """Connect `client` and, if it is already authorized, finish login."""
        authorized = await client.connect()
        if authorized:
            await self._finish_login(clear_notice)
        else:
            self._set_state(State.LOGGED_OUT)

    async def _handle_connect_failure(self, client: Any, e: BaseException) -> None:
        """Clean up after a failed/cancelled connect and land in ERROR.

        A revoked session is detected either directly — `e` is an
        `Unauthorized` error other than `SessionPasswordNeeded` — or
        indirectly: cleaning up a half-open client can itself surface one
        (pyrogram's transport -404 `Unauthorized` raised from inside
        `session.stop()` after a Ping timeout, which the outer
        CONNECT_TIMEOUT would otherwise turn into a plain NETWORK_ERROR
        forever). Either way, `_handle_revoked_session` runs instead of the
        generic ERROR path below.
        """
        direct = isinstance(e, Unauthorized) and not isinstance(
            e, SessionPasswordNeeded
        )
        cleanup_revoked = await self._cleanup_client(client)
        if self._client is client:
            self._client = None
        if direct or cleanup_revoked:
            await self._handle_revoked_session(client)
            return
        error = self._map_error(e)
        with self._state_lock:
            if self._state is State.CONNECTING:
                self._state, self._error = State.ERROR, error.message

    async def _handle_revoked_session(self, old_client: Any) -> None:
        """The saved login is no longer valid: drop it and start over.

        `old_client` has already been cleaned up by the caller. This
        deletes its local session storage (best-effort) and hands off to
        `_reconnect_after_revoke` for the fresh, timeout-bounded reconnect.
        """
        storage = getattr(old_client, "storage", None)
        if storage is not None:
            await self._safe_call(storage.delete, "storage.delete")
        await self._reconnect_after_revoke()

    async def _reconnect_after_revoke(self) -> None:
        """Create and connect a fresh, unauthorized client after a revoke.

        Bounded by CONNECT_TIMEOUT (creating the client included, same
        reasoning as `_connect`): success lands in LOGGED_OUT with the
        revoked-session notice; any failure or timeout — including one
        stuck creating a brand-new auth key against a dead network — cleans
        up the fresh client and lands in ERROR with NETWORK_ERROR instead of
        hanging in CONNECTING or leaking that client.
        """
        fresh_client = None
        try:
            fresh_client = self._client_factory()
            self._client = fresh_client
            await asyncio.wait_for(fresh_client.connect(), CONNECT_TIMEOUT)
        except Exception as e:
            await self._cleanup_client(fresh_client)
            if self._client is fresh_client:
                self._client = None
            logger.warning(f"reconnect after revoked session failed: {e}")
            self._set_state(State.ERROR, NETWORK_ERROR)
            return
        self._set_state(State.LOGGED_OUT)
        self.set_notice(REVOKED_NOTICE)

    async def _finish_login(self, clear_notice: bool = True) -> None:
        """The part of pyrogram's Client.start() that runs after authorization.

        A successful (re)login makes the notice stale (REVOKED_NOTICE, the
        startup repair notices), so it is cleared unless `clear_notice` is
        False - only for the automatic login at launch, see _begin_connect.
        """
        client = self._client
        await client.invoke(raw.functions.updates.GetState())
        client.me = await client.get_me()
        await client.initialize()
        with self._state_lock:
            self._me = describe_user(client.me)
            if clear_notice:
                self._notice = ""
        self._set_state(State.READY)

    async def _disconnect(self) -> None:
        """Stop and forget the current client, ignoring errors."""
        client, self._client = self._client, None
        await self._cleanup_client(client)

    async def _cleanup_client(self, client: Any) -> bool:
        """Best-effort release of a client's resources; never raises.

        Returns whether cleanup itself surfaced a revoked-session
        `Unauthorized` (other than `SessionPasswordNeeded`) — pyrogram can
        raise that from `session.stop()` (see `_handle_connect_failure`).

        `terminate()`/`disconnect()` are tried first, matching real
        pyrogram's own teardown (only a successful `disconnect()` closes
        the session/storage internally there). `session.stop()`/
        `storage.close()` are then tried too as a fallback whenever: the
        client was never connected/initialized in the first place (the
        half-open client from I2 — neither call even runs), or `terminate()`
        /`disconnect()` was attempted but raised partway through (F4) —
        either way the session/storage handle would otherwise leak.
        """
        if client is None:
            return False
        revoked = False
        initialized = getattr(client, "is_initialized", False)
        connected = getattr(client, "is_connected", False)
        terminate_failed = False
        if initialized:
            err = await self._safe_call(client.terminate, "terminate")
            revoked = revoked or self._is_revoked(err)
            terminate_failed = err is not None
        disconnect_failed = False
        if connected:
            err = await self._safe_call(client.disconnect, "disconnect")
            revoked = revoked or self._is_revoked(err)
            disconnect_failed = err is not None
        never_opened = not initialized and not connected
        if never_opened or terminate_failed or disconnect_failed:
            revoked = await self._cleanup_session_storage(client) or revoked
        return revoked

    async def _cleanup_session_storage(self, client: Any) -> bool:
        """Fallback half of `_cleanup_client`: stop the session, close storage."""
        revoked = False
        session = getattr(client, "session", None)
        if session is not None:
            err = await self._safe_call(session.stop, "session.stop")
            revoked = revoked or self._is_revoked(err)
        storage = getattr(client, "storage", None)
        if storage is not None:
            err = await self._safe_call(storage.close, "storage.close")
            revoked = revoked or self._is_revoked(err)
        return revoked

    @staticmethod
    def _is_revoked(err: Optional[BaseException]) -> bool:
        """Whether `err` is a revoked-session `Unauthorized` (not a password one)."""
        return isinstance(err, Unauthorized) and not isinstance(
            err, SessionPasswordNeeded
        )

    @staticmethod
    async def _safe_call(
        func: Callable[[], Any], label: str
    ) -> Optional[BaseException]:
        """Await `func()`, logging (not raising) on failure; returns the error, if any."""
        try:
            await func()
        except Exception as e:
            logger.warning(f"{label} failed: {e}")
            return e
        return None

    # ---- login

    def send_code(self, phone: str) -> None:
        """Step 1: ask Telegram to send a login code."""
        phone = normalize_phone(phone)
        with self._operation(State.LOGGED_OUT, State.CODE_SENT):
            sent = self._client_call("send_code", phone)
            self._phone, self._phone_code_hash = phone, sent.phone_code_hash
            self._set_state(State.CODE_SENT)

    def sign_in(self, code: str) -> None:
        """Step 2: sign in with the code; may require the two-step password."""
        code = "".join((code or "").split())
        if not code:
            raise GuiError("请输入验证码")
        with self._operation(State.CODE_SENT):
            try:
                result = self._client_call(
                    "sign_in", self._phone, self._phone_code_hash, code
                )
            except SessionPasswordNeeded:
                hint = self._client_call("get_password_hint")
                self._set_state(State.NEED_PASSWORD)
                with self._state_lock:
                    self._password_hint = hint or ""
                return
            except PhoneCodeExpired as e:
                self._set_state(State.LOGGED_OUT)
                raise GuiError("验证码已过期，请重新获取") from e
            # sign_in returns TermsOfService or False when the number is not registered
            if result is False or isinstance(result, pyrogram.types.TermsOfService):
                self._set_state(State.LOGGED_OUT)
                raise GuiError("该手机号还没有注册 Telegram，请先在手机上注册")
            self._run(self._finish_login())

    def check_password(self, password: str) -> None:
        """Step 3: the two-step verification password."""
        if not password:
            raise GuiError("请输入两步验证密码")
        with self._operation(State.NEED_PASSWORD):
            self._client_call("check_password", password)
            self._run(self._finish_login())

    def log_out(self) -> None:
        """Log out (deletes the session) and go back to the phone step."""
        with self._operation(State.READY):
            self._client_call("log_out")
            self._client = None
            self._begin_connect()

    # ---- configuration

    def get_config(self) -> Dict[str, Any]:
        """Basic settings for the settings form."""
        return read_basic_config(self._app)

    def save_config(self, form: Dict[str, Any]) -> None:
        """Validate and save basic settings; reconnect if connection settings changed."""
        basic = validate_basic_config(form)
        allowed = [s for s in State if s not in (State.DOWNLOADING, State.STOPPING)]
        with self._operation(*allowed):
            before = _connection_key(self._app)
            write_basic_config(self._config_path, basic)
            self._app.load_config()
            changed = _connection_key(self._app) != before
            if changed or self._state in (State.NEED_CONFIG, State.ERROR):
                self._begin_connect()

    # ---- chats

    def list_dialogs(self, refresh: bool = False) -> List[Dict[str, Any]]:
        """Channels and groups the account has joined (cached until refresh)."""
        self._require(State.READY, State.DOWNLOADING)
        if self._dialogs is None or refresh:
            try:
                dialogs = self._run(self._fetch_dialogs(), timeout=120)
            except Exception as e:
                raise self._map_error(e, change_state=False) from e
            with self._state_lock:
                self._dialogs = dialogs
        return list(self._dialogs or [])

    async def _fetch_dialogs(self) -> List[Dict[str, Any]]:
        """Collect the joined channels and groups."""
        result = []
        async for dialog in self._client.get_dialogs():
            if dialog.chat.type in LISTED_CHAT_TYPES:
                result.append(describe_chat(dialog.chat))
        return result

    def resolve_chat(self, link: str) -> Dict[str, Any]:
        """Look up a public chat from a t.me link or @username."""
        username = parse_chat_link(link)
        self._require(State.READY)
        try:
            chat = self._client_call("get_chat", username)
        except _CHAT_NOT_FOUND as e:
            raise GuiError("找不到这个频道，请确认链接是公开的频道或群组") from e
        except Exception as e:
            raise self._map_error(e, change_state=False) from e
        info = describe_chat(chat)
        with self._state_lock:
            self._resolved[info["id"]] = info
        return info

    def _known_chats(self) -> Dict[Any, Dict[str, Any]]:
        """Dialogs plus chats resolved from links, keyed by chat id."""
        with self._state_lock:
            known = {d["id"]: d for d in (self._dialogs or [])}
            known.update(self._resolved)
            return known

    def current_chats(self) -> List[Dict[str, Any]]:
        """Chats saved in config.yaml, matched to known dialogs where possible."""
        known = self._known_chats().values()
        result = []
        for item in read_chats(self._config_path):
            chat_id = item.get("chat_id")
            match = find_chat(known, chat_id)
            result.append(
                {
                    "chat_id": chat_id,
                    "dialog_id": match["id"] if match else None,
                    "title": match["title"] if match else str(chat_id),
                    "start_month": str(item.get("start_month") or ""),
                    "max_file_size_mb": item.get("max_file_size_mb") or "",
                    "backup_to_saved": bool(item.get("backup_to_saved")),
                }
            )
        return result

    def save_chats(
        self,
        chat_ids: List[ChatId],
        max_file_sizes: Any = None,
        start_months: Any = None,
        skip_duplicate_media: Any = None,
        duplicate_min_size_mb: Any = None,
        backups: Any = None,
    ) -> None:
        """Save the selected chats, keeping progress of chats that stay selected.

        Repeated ids are dropped first: update_config maps
        chat_download_config back onto config["chat"] by position, so the
        two must stay one-to-one. A new chat known only from a pasted link
        (not a joined dialog) is saved by its username, because its numeric
        id only resolves while the session's peer cache still remembers it,
        which is no longer true after logging out and back in.
        """
        if not isinstance(chat_ids, list) or any(
            isinstance(c, bool) or not isinstance(c, (int, str)) for c in chat_ids
        ):
            raise GuiError("频道列表格式不正确")
        limits = validate_max_file_sizes(max_file_sizes)
        months = validate_start_months(start_months)
        backup_settings = validate_backups(backups)
        skip_duplicates = None
        if skip_duplicate_media is not None:
            skip_duplicates = validate_skip_duplicate_media(skip_duplicate_media)
        min_size = None
        if duplicate_min_size_mb is not None:
            min_size = validate_duplicate_min_size(duplicate_min_size_mb)
        chat_ids = unique_chat_ids(chat_ids)
        with self._operation(State.READY):
            with self._state_lock:
                joined = {d["id"] for d in (self._dialogs or [])}
                known = self._known_chats()
            usernames = {
                c: known[c]["username"]
                for c in chat_ids
                if c in known and known[c]["username"]
            }
            by_username = {c: u for c, u in usernames.items() if c not in joined}
            chats = merge_chats(
                read_chats(self._config_path), chat_ids, usernames, by_username
            )
            set_start_months(chats, months, usernames)
            set_max_file_sizes(chats, limits, usernames)
            set_backups(chats, backup_settings, usernames)
            write_chats(self._config_path, chats)
            if skip_duplicates is not None or min_size is not None:
                write_duplicate_options(
                    self._config_path,
                    self._app.skip_duplicate_media
                    if skip_duplicates is None
                    else skip_duplicates,
                    self._app.duplicate_min_size_mb if min_size is None else min_size,
                )
            self._app.load_config()

    # ---- downloading

    def start_download(self) -> None:
        """Reload config and start downloading every saved chat."""
        with self._operation(State.READY):
            self._app.load_config()
            if not self._app.chat_download_config:
                raise GuiError("请先在「频道」里选择要下载的频道")
            self._app.total_download_task = 0
            self._run(self._downloader.start_download(self._client))
            with self._state_lock:
                self._notice = ""
                self._state = State.DOWNLOADING
            self._watch_future = asyncio.run_coroutine_threadsafe(
                self._watch_until_finished(), self._loop
            )

    def start_backup(self) -> None:
        """Reload config and run the backup pipeline for the chats with backup on.

        Each file is downloaded, uploaded to Saved Messages and deleted
        locally, so the disk holds only the files in flight. Runs in the
        DOWNLOADING state, so Stop and the busy UI work as for a download run.
        """
        with self._operation(State.READY):
            self._app.load_config()
            if not any(
                c.backup_to_saved for c in self._app.chat_download_config.values()
            ):
                raise GuiError("请先在「频道」里给要备份的频道勾选「备份」")
            self._run(self._downloader.start_backup(self._client))
            with self._state_lock:
                self._notice = ""
                self._state = State.DOWNLOADING
            self._watch_future = asyncio.run_coroutine_threadsafe(
                self._watch_until_finished("备份完成"), self._loop
            )

    async def _watch_until_finished(self, notice: Optional[str] = None) -> None:
        """When a run completes on its own, hand off to `_finish_run` for READY."""
        await self._downloader.wait_until_finished()
        with self._state_lock:
            if self._state is not State.DOWNLOADING:
                return  # stop_download() or shutdown() is handling it
            self._state = State.STOPPING
            self._start_stop_future(
                notice or f"下载完成，本次共下载 {self._app.total_download_task} 个文件"
            )

    def _start_stop_future(self, notice: str) -> concurrent.futures.Future:
        """Start the one tracked coroutine that stops the downloader.

        Called with the state already set to STOPPING, from whichever path
        is entering it (user Stop, natural finish, or shutdown), so every
        path shares the same `_finish_run` result instead of racing
        separate calls to `stop_download()`. Returns the future too, so a
        caller that just started it can use it without relying on mypy to
        narrow `self._stop_future` from `Optional`.
        """
        self._stop_future = asyncio.run_coroutine_threadsafe(
            self._finish_run(notice), self._loop
        )
        return self._stop_future

    async def _finish_run(self, notice: str) -> Optional[str]:
        """Stop the downloader; report success via `notice` or failure by return.

        Runs as `self._stop_future`. Never raises: a failure from the
        downloader lands the controller in ERROR and is handed back as a
        message instead, so every caller can read `future.result()` without
        a try/except of its own.
        """
        try:
            await self._downloader.stop_download()
        except Exception as e:
            logger.exception(e)
            message = f"停止下载时出错：{type(e).__name__}，详情见日志"
            self._set_state(State.ERROR, message)
            return message
        with self._state_lock:
            self._notice = notice
        self._set_state(State.READY)
        return None

    def stop_download(self) -> None:
        """Stop the current run; progress is saved so the next start resumes."""
        with self._state_lock:
            if self._state is not State.DOWNLOADING:
                raise InvalidState()
            self._state = State.STOPPING
            stop_future = self._start_stop_future("已停止，下次开始会从中断处继续")
        try:
            error = stop_future.result(STOP_WAIT)
        except concurrent.futures.TimeoutError as e:
            raise GuiError("仍在停止，请稍候", status=409) from e
        if error:
            raise GuiError(error, status=500)

    def shutdown(self, timeout: float = 10) -> None:
        """Stop any download, save progress and disconnect (window closing)."""
        with self._state_lock:
            if self._state is State.DOWNLOADING:
                self._state = State.STOPPING
                self._start_stop_future("已停止，下次开始会从中断处继续")
            stop_future = self._stop_future
            if self._connect_future is not None:
                self._connect_future.cancel()
        if stop_future is not None:
            try:
                stop_future.result(timeout)
            except Exception as e:
                logger.warning(f"shutdown: stop did not finish cleanly: {e}")
        if self._watch_future is not None:
            self._watch_future.cancel()
        try:
            self._run(self._disconnect(), timeout=5)
        except Exception as e:
            logger.warning(f"shutdown did not finish cleanly: {e}")
