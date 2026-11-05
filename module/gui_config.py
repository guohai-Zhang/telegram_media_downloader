"""Pure helpers for the GUI: validation, parsing and config.yaml persistence.

Nothing here talks to Telegram or starts threads, so it is easy to unit test.
"""

import os
import re
import shutil
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

from ruamel import yaml

from module.app import DEFAULT_FILE_FORMATS, DEFAULT_MEDIA_TYPES

_yaml = yaml.YAML()
# a ruamel YAML instance is not thread-safe, and Flask serves requests on
# several threads (GET /api/chats, for one, is not behind the op lock)
_yaml_lock = threading.Lock()

ChatId = Union[int, str]

# Telegram Desktop's public credentials, used by the GUI until the user enters their
# own; third-party use of them can get an account restricted (see the settings page)
DEFAULT_API_ID = 2040
DEFAULT_API_HASH = "b18441a1ff607e10a989891a5462e627"

MAX_FILE_SIZE_MB_LIMIT = 1_000_000

MAX_DOWNLOAD_TASK_MIN = 1
MAX_DOWNLOAD_TASK_MAX = 10
PROXY_SCHEMES = ("socks5", "http")
PHONE_ERROR = "手机号格式不正确，请带国家区号，例如 +8613800000000"

_LINK_PREFIX = re.compile(r"^(?:https?://)?(?:www\.)?(?:t|telegram)\.me/(?:s/)?", re.I)
_USERNAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]{3,31}$")
_API_HASH = re.compile(r"^[0-9a-f]{32}$")
_PHONE = re.compile(r"^\+?\d{6,15}$")
_START_MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


class GuiError(Exception):
    """An error whose message is shown to the user as-is."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


class InvalidState(GuiError):
    """The requested operation is not allowed in the current state."""

    def __init__(self, message: str = "当前状态下不能执行这个操作"):
        super().__init__(message, status=409)


def _parse(path: str) -> Any:
    """Parse a YAML file as-is; an empty file gives None."""
    with open(path, encoding="utf-8") as f:
        with _yaml_lock:
            return _yaml.load(f)


def _load(path: str) -> Any:
    """Read a YAML file; an empty file counts as an empty mapping."""
    data = _parse(path)
    return data if data is not None else {}


def _dump(path: str, data: Any) -> None:
    """Write YAML via write-then-rename so a crash never leaves a truncated config."""
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        with _yaml_lock:
            _yaml.dump(data, f)
    os.replace(tmp_path, path)


def _parse_or_false(path: str) -> Any:
    """Parse a YAML file; False when it cannot be read or parsed."""
    try:
        return _parse(path)
    except Exception:
        return False


def _back_up(path: str) -> str:
    """Copy a broken file to `<name>.broken-<timestamp>`; returns the backup's name."""
    backup = f"{path}.broken-{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.copyfile(path, backup)
    return os.path.basename(backup)


def default_config(save_path: str) -> Dict[str, Any]:
    """Config written on first launch; credentials are left for the user."""
    return {
        "api_id": "",
        "api_hash": "",
        "chat": [],
        "media_types": list(DEFAULT_MEDIA_TYPES),
        "file_formats": {k: list(v) for k, v in DEFAULT_FILE_FORMATS.items()},
        "save_path": save_path,
        "file_path_prefix": ["chat_title", "media_datetime"],
    }


def ensure_config_file(path: str, save_path: str) -> Optional[str]:
    """Create config.yaml with defaults if missing, empty or unreadable.

    A config that exists but cannot be parsed is backed up first. Returns a
    notice for the user when that happens, otherwise None.
    """
    notice = None
    if os.path.exists(path):
        data = _parse_or_false(path)
        if isinstance(data, dict):
            return None
        if data is not None:
            notice = f"配置文件损坏，已备份为 {_back_up(path)} 并恢复默认配置"
    _dump(path, default_config(save_path))
    return notice


def ensure_data_file(path: str) -> Optional[str]:
    """Reset data.yaml (the retry ids) if it cannot be parsed or is not a mapping.

    Application.load_config would otherwise crash on it at every launch. A
    broken file is backed up and removed, and a notice is returned; an empty
    one is removed silently. Without the file the app starts with no retry
    data and writes a fresh one the next time it saves progress.
    """
    if not os.path.exists(path):
        return None
    data = _parse_or_false(path)
    if isinstance(data, dict):
        return None
    notice = None
    if data is not None:
        notice = f"下载记录文件损坏，已备份为 {_back_up(path)} 并重置"
    os.remove(path)
    return notice


def fill_default_credentials(path: str) -> bool:
    """Put the default api_id/api_hash into config.yaml when either is empty.

    GUI only: the CLI still refuses to start without credentials. Returns True
    when the file was changed.
    """
    data = _load(path)
    if data.get("api_id") and data.get("api_hash"):
        return False
    data["api_id"] = DEFAULT_API_ID
    data["api_hash"] = DEFAULT_API_HASH
    _dump(path, data)
    return True


def drop_global_max_file_size(path: str) -> bool:
    """Remove the global max_file_size_mb that older GUI builds filled in.

    The GUI now sets the limit per chat with no limit by default, and a
    leftover global value would silently cap every chat without the GUI
    showing it. Returns True when the file was changed.
    """
    data = _load(path)
    if "max_file_size_mb" not in data:
        return False
    del data["max_file_size_mb"]
    _dump(path, data)
    return True


def validate_max_file_sizes(raw: Any) -> Dict[str, int]:
    """Parse {chat_id: MB} from the chats page; "" or 0 means no limit.

    Keys are normalized like chat ids/usernames elsewhere in this module.
    """
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise GuiError("单个文件最大值格式不正确")
    error = GuiError("单个文件最大值应为正整数（单位 MB），留空表示不限")
    result: Dict[str, int] = {}
    for key, value in raw.items():
        if isinstance(value, (bool, float)):
            raise error
        text = "" if value is None else str(value).strip()
        try:
            limit = int(text) if text else 0
        except ValueError as e:
            raise error from e
        if not 0 <= limit <= MAX_FILE_SIZE_MB_LIMIT:
            raise error
        result[_norm(key)] = limit
    return result


def validate_skip_duplicate_media(raw: Any) -> bool:
    """Parse the skip-duplicates switch; only a real boolean is accepted."""
    if not isinstance(raw, bool):
        raise GuiError("跳过重复文件的开关格式不正确")
    return raw


def validate_duplicate_min_size(raw: Any) -> int:
    """Parse the smallest size in MB that the same-size duplicate rule covers."""
    error = GuiError("按大小判重的最小文件应为正整数，单位 MB")
    if raw is None or isinstance(raw, (bool, float)):
        raise error
    try:
        value = int(str(raw).strip())
    except ValueError as e:
        raise error from e
    if not 1 <= value <= MAX_FILE_SIZE_MB_LIMIT:
        raise error
    return value


def write_duplicate_options(
    path: str, skip_duplicate_media: bool, duplicate_min_size_mb: int
) -> None:
    """Store the duplicate-skip options; everything else in config.yaml is kept."""
    data = _load(path)
    data["skip_duplicate_media"] = skip_duplicate_media
    data["duplicate_min_size_mb"] = duplicate_min_size_mb
    _dump(path, data)


def validate_start_months(raw: Any) -> Dict[str, str]:
    """Parse {chat_id: "YYYY-MM" or ""} from the chats page ("" clears it).

    Keys are normalized like chat ids/usernames elsewhere in this module.
    """
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise GuiError("起始年月格式不正确")
    result: Dict[str, str] = {}
    for key, value in raw.items():
        text = str(value or "").strip()
        if text and not _START_MONTH.match(text):
            raise GuiError(f"起始年月格式应为 YYYY-MM，例如 2024-06（收到 {text}）")
        result[_norm(key)] = text
    return result


def validate_backups(raw: Any) -> Dict[str, Tuple[bool, str]]:
    """Parse {chat_id: {"enabled": bool, "end_month": "YYYY-MM"}} from the chats page.

    A chat backed up needs its cut-off month: only finished months should be
    sent, and the channel decides which month is still being filled.
    """
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise GuiError("备份设置格式不正确")
    result: Dict[str, Tuple[bool, str]] = {}
    for key, value in raw.items():
        if not isinstance(value, dict) or not isinstance(
            value.get("enabled", False), bool
        ):
            raise GuiError("备份设置格式不正确")
        enabled = value.get("enabled", False)
        month = str(value.get("end_month") or "").strip()
        if month and not _START_MONTH.match(month):
            raise GuiError(f"截止年月格式应为 YYYY-MM，例如 2026-09（收到 {month}）")
        if enabled and not month:
            raise GuiError("打开备份的频道请填写截止年月")
        result[_norm(key)] = (enabled, month)
    return result


def _set_chat_field(
    chats: List[Any], field: str, values: Dict[str, Any], usernames: Dict[Any, str]
) -> None:
    """Write `field` into each chat's saved entry (a falsy value removes it).

    `values` is keyed like `_norm`; an entry matches by its chat id or, for
    chats saved by username, by that username.
    """
    names = {_norm(k): _norm(v) for k, v in usernames.items() if v}
    for key, value in values.items():
        wanted = {key}
        if key in names:
            wanted.add(names[key])
        for item in chats:
            if _norm(item.get("chat_id", "")) not in wanted:
                continue
            if value:
                item[field] = value
            elif field in item:
                del item[field]
            break


def set_start_months(
    chats: List[Any], start_months: Dict[str, str], usernames: Dict[Any, str]
) -> None:
    """Write each chat's start_month (from validate_start_months; "" removes it)."""
    _set_chat_field(chats, "start_month", start_months, usernames)


def set_backups(
    chats: List[Any], backups: Dict[str, Tuple[bool, str]], usernames: Dict[Any, str]
) -> None:
    """Write each chat's backup_to_saved / backup_end_month (from validate_backups)."""
    _set_chat_field(
        chats, "backup_to_saved", {k: v[0] for k, v in backups.items()}, usernames
    )
    _set_chat_field(
        chats, "backup_end_month", {k: v[1] for k, v in backups.items()}, usernames
    )


def set_max_file_sizes(
    chats: List[Any], max_file_sizes: Dict[str, int], usernames: Dict[Any, str]
) -> None:
    """Write each chat's max_file_size_mb (from validate_max_file_sizes; 0 removes it)."""
    _set_chat_field(chats, "max_file_size_mb", max_file_sizes, usernames)


def _validate_proxy(raw: Any) -> Optional[Dict[str, Any]]:
    """Normalize the proxy part of the form; None means no proxy."""
    if not raw:
        return None
    scheme = str(raw.get("scheme", "")).strip().lower()
    if scheme not in PROXY_SCHEMES:
        raise GuiError("代理类型只能是 SOCKS5 或 HTTP")
    hostname = str(raw.get("hostname", "")).strip()
    if not hostname:
        raise GuiError("请填写代理地址")
    try:
        port = int(raw.get("port"))
    except (TypeError, ValueError):
        port = 0
    if not 1 <= port <= 65535:
        raise GuiError("代理端口应在 1 到 65535 之间")
    proxy: Dict[str, Any] = {"scheme": scheme, "hostname": hostname, "port": port}
    username = str(raw.get("username") or "").strip()
    password = str(raw.get("password") or "")
    # Pyrogram would try to authenticate with an empty username, so only keep real ones
    if username:
        proxy["username"] = username
        if password:
            proxy["password"] = password
    return proxy


def _validate_save_path(raw: Any) -> str:
    """Expand ~, create the folder and make sure it is writable."""
    text = str(raw or "").strip()
    if not text:
        raise GuiError("请选择保存目录")
    path = os.path.abspath(os.path.expanduser(text))
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as e:
        raise GuiError(f"无法创建保存目录：{e.strerror}") from e
    if not os.access(path, os.W_OK):
        raise GuiError("保存目录没有写入权限，请换一个目录")
    return path


def _task_count(form: Dict[str, Any], key: str, default: int, label: str) -> int:
    """A worker count from the settings form, within the allowed range."""
    try:
        value = int(form.get(key, default))
    except (TypeError, ValueError):
        value = 0
    if not MAX_DOWNLOAD_TASK_MIN <= value <= MAX_DOWNLOAD_TASK_MAX:
        raise GuiError(
            f"{label}应在 {MAX_DOWNLOAD_TASK_MIN} 到 {MAX_DOWNLOAD_TASK_MAX} 之间"
        )
    return value


def validate_basic_config(form: Dict[str, Any]) -> Dict[str, Any]:
    """Validate the settings form and return normalized values."""
    try:
        api_id = int(str(form.get("api_id", "")).strip())
    except ValueError:
        api_id = 0
    if api_id <= 0:
        raise GuiError("api_id 应该是一串数字")

    api_hash = str(form.get("api_hash", "")).strip().lower()
    if not _API_HASH.match(api_hash):
        raise GuiError("api_hash 应该是 32 位的字母和数字组合")

    media_types = form.get("media_types")
    if (
        not isinstance(media_types, list)
        or not media_types
        or any(item not in DEFAULT_MEDIA_TYPES for item in media_types)
    ):
        raise GuiError("请至少选择一种媒体类型")

    max_download_task = _task_count(form, "max_download_task", 5, "同时下载文件数")
    max_backup_task = _task_count(form, "max_backup_task", 3, "同时备份文件数")
    try:
        speed_watchdog_min_kb = int(form.get("speed_watchdog_min_kb", 200))
    except (TypeError, ValueError):
        speed_watchdog_min_kb = 0
    if speed_watchdog_min_kb <= 0:
        raise GuiError("自动重连的速度阈值应为正整数（KB/s）")

    fast_download_connections = _task_count(
        form, "fast_download_connections", 4, "下载连接数"
    )
    fast_download_chunks = _task_count(form, "fast_download_chunks", 4, "并行分片数")

    return {
        "api_id": api_id,
        "api_hash": api_hash,
        "proxy": _validate_proxy(form.get("proxy")),
        "save_path": _validate_save_path(form.get("save_path")),
        "media_types": [item for item in DEFAULT_MEDIA_TYPES if item in media_types],
        "max_download_task": max_download_task,
        "max_backup_task": max_backup_task,
        "speed_watchdog": bool(form.get("speed_watchdog")),
        "speed_watchdog_min_kb": speed_watchdog_min_kb,
        "fast_download": bool(form.get("fast_download")),
        "fast_download_connections": fast_download_connections,
        "fast_download_chunks": fast_download_chunks,
    }


def write_basic_config(path: str, basic: Dict[str, Any]) -> None:
    """Update only the basic keys; comments and advanced keys are kept."""
    data = _load(path)
    for key in (
        "api_id",
        "api_hash",
        "save_path",
        "media_types",
        "max_download_task",
        "max_backup_task",
        "speed_watchdog",
        "speed_watchdog_min_kb",
        "fast_download",
        "fast_download_connections",
        "fast_download_chunks",
    ):
        data[key] = basic[key]
    if basic["proxy"]:
        data["proxy"] = basic["proxy"]
    elif "proxy" in data:
        del data["proxy"]
    _dump(path, data)


def read_basic_config(app: Any) -> Dict[str, Any]:
    """The basic settings as the settings form expects them."""
    return {
        "api_id": app.api_id or "",
        "api_hash": app.api_hash or "",
        "proxy": dict(app.proxy) if app.proxy else None,
        "save_path": app.save_path,
        "media_types": list(app.media_types),
        "max_download_task": app.max_download_task,
        "max_backup_task": app.max_backup_task,
        "speed_watchdog": app.speed_watchdog,
        "speed_watchdog_min_kb": app.speed_watchdog_min_kb,
        "fast_download": app.fast_download,
        "fast_download_connections": app.fast_download_connections,
        "fast_download_chunks": app.fast_download_chunks,
        "skip_duplicate_media": app.skip_duplicate_media,
        "duplicate_min_size_mb": app.duplicate_min_size_mb,
    }


def read_chats(path: str) -> List[Any]:
    """The `chat` list from config.yaml, understanding the legacy single-chat format."""
    data = _load(path)
    if data.get("chat"):
        return list(data["chat"])
    if data.get("chat_id"):
        return [
            {
                "chat_id": data["chat_id"],
                "last_read_message_id": data.get("last_read_message_id", 0),
            }
        ]
    return []


def write_chats(path: str, chats: List[Any]) -> None:
    """Replace the `chat` list and drop the legacy single-chat keys."""
    data = _load(path)
    data["chat"] = chats
    for key in ("chat_id", "last_read_message_id"):
        if key in data:
            del data[key]
    _dump(path, data)


def _norm(value: Any) -> str:
    """Compare chat ids and usernames case-insensitively, ignoring a leading @."""
    return str(value).strip().lstrip("@").lower()


def unique_chat_ids(chat_ids: List[ChatId]) -> List[ChatId]:
    """Drop repeated chat ids (compared like `_norm`), keeping the first, in order."""
    seen = set()
    result: List[ChatId] = []
    for chat_id in chat_ids:
        key = _norm(chat_id)
        if key not in seen:
            seen.add(key)
            result.append(chat_id)
    return result


def merge_chats(
    existing: List[Any],
    chat_ids: List[ChatId],
    usernames: Dict[ChatId, str],
    new_ids: Optional[Dict[ChatId, ChatId]] = None,
) -> List[Any]:
    """Rebuild config['chat'] in `chat_ids` order, keeping matching entries intact.

    An existing entry matches by chat id or, for configs written with usernames,
    by the chat's username. New chats start from the first message and are
    written with `new_ids[chat_id]` as their chat_id when given, else the id.
    An id naming a chat that is already in the result (by its other id or
    username) is skipped, so no chat is listed twice.
    """
    new_ids = new_ids or {}
    remaining = list(existing)
    result: List[Any] = []
    for chat_id in chat_ids:
        wanted = {_norm(chat_id)}
        if usernames.get(chat_id):
            wanted.add(_norm(usernames[chat_id]))
        if any(_norm(item.get("chat_id", "")) in wanted for item in result):
            continue
        match = next(
            (item for item in remaining if _norm(item.get("chat_id", "")) in wanted),
            None,
        )
        if match is None:
            chat = new_ids.get(chat_id, chat_id)
            result.append({"chat_id": chat, "last_read_message_id": 0})
        else:
            remaining.remove(match)
            result.append(match)
    return result


def find_chat(
    chats: Iterable[Dict[str, Any]], chat_id: ChatId
) -> Optional[Dict[str, Any]]:
    """Find a described chat by numeric id or username."""
    wanted = _norm(chat_id)
    for chat in chats:
        if _norm(chat["id"]) == wanted:
            return chat
        if chat.get("username") and _norm(chat["username"]) == wanted:
            return chat
    return None


def parse_chat_link(text: str) -> str:
    """Extract a public username from t.me links, @name or a bare name."""
    value = _LINK_PREFIX.sub("", (text or "").strip())
    if value.startswith("+") or value.lower().startswith("joinchat/"):
        raise GuiError("暂不支持私有邀请链接，请先在 Telegram 里加入该群或频道，之后它会出现在上面的列表里")
    value = value.lstrip("@").split("/")[0].split("?")[0]
    if not _USERNAME.match(value):
        raise GuiError("无法识别的链接，请粘贴形如 t.me/xxx 或 @xxx 的公开链接")
    return value


def normalize_phone(text: str) -> str:
    """Strip spaces, dashes and brackets; require 6-15 digits with optional +."""
    phone = re.sub(r"[\s\-()]", "", text or "")
    if not _PHONE.match(phone):
        raise GuiError(PHONE_ERROR)
    return phone
