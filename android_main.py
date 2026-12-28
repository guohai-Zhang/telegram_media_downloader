"""Entry point the Android foreground service calls to boot the app.

It mirrors gui_main's orchestration without the macOS-only parts: Android
guarantees a single instance, so there is no lock file; there is no native
alert and no pywebview window - the native layer opens a WebView on the port
this module returns; and there is no folder picker, because the save path is
injected through `overrides` instead.

Order matters, exactly as in gui_main: the working directory must point at
the data directory before media_downloader is imported, because
Application() resolves config, session, log and temp paths from the current
directory at construction time.
"""

import os
import secrets
import threading
from typing import Any, Callable, Dict, Optional

from loguru import logger

from module import platform_paths
from module.gui_config import (
    drop_global_max_file_size,
    ensure_config_file,
    ensure_data_file,
    fill_default_credentials,
)
from module.run_journal import RunJournal

LOG_ROTATION = "10 MB"
LOG_RETENTION = "10 days"
JOURNAL_NAME = "run_journal.json"

_token: Optional[str] = None
_journal: Optional["SafeJournal"] = None
_interrupted_notice: Optional[str] = None
_server: Any = None


class SafeJournal:
    """RunJournal whose writes can never break a download.

    The journal only exists to tell the user that the previous run was
    killed; losing a write (a full disk, a read-only data directory) must
    cost nothing more than that notice. RunJournal re-raises write failures
    so that its own tests can see them, so this wrapper - the first caller -
    is where they are contained and logged.

    Reads need no wrapping: RunJournal.last_interrupted already answers
    "no interruption recorded" for any journal it cannot read.

    Parameters
    ----------
    journal: RunJournal
        The journal to write through.
    """

    def __init__(self, journal: RunJournal):
        self._journal = journal

    def mark_running(self, chat_id: int, message_id: int, file_name: str) -> None:
        """Record the download in progress; never raises."""
        self._write(lambda: self._journal.mark_running(chat_id, message_id, file_name))

    def mark_clean_exit(self) -> None:
        """Record a normal exit; never raises."""
        self._write(self._journal.mark_clean_exit)

    def last_interrupted(self):
        """The download the previous run died in, or None."""
        return self._journal.last_interrupted()

    @staticmethod
    def _write(mark: Callable[[], None]) -> None:
        """Run a journal write, turning any failure into a log line."""
        try:
            mark()
        except Exception as e:  # pylint: disable = broad-except
            logger.warning(f"run journal not updated: {e}")


def token() -> str:
    """The per-launch token the native layer puts in the WebView URL.

    Generated once per process, so every call during a launch returns the
    same value.
    """
    global _token  # pylint: disable = global-statement
    if _token is None:
        _token = os.environ.get("TDL_GUI_TOKEN") or secrets.token_urlsafe(16)
    return _token


def journal() -> Optional[SafeJournal]:
    """The run journal of this launch, or None before `start`."""
    return _journal


def interrupted_notice() -> Optional[str]:
    """Message about the download the previous run was killed in, if any."""
    return _interrupted_notice


def enable_media_scan(context: Any) -> None:
    """Make finished downloads visible in the phone's gallery.

    Called by the native layer after `start`, with the Service as context.
    This is the whole of the platform difference: the download loop calls a
    nullable `app.on_file_saved` hook, the desktop leaves it None, and here
    - in the adapter, the only module that may know Android exists - it is
    pointed at MediaScannerConnection through StorageBridge.

    `java.jclass` only exists under Chaquopy, so the import is local: the
    desktop never calls this function and must never fail importing this
    module because of it. Wiring failures are logged and swallowed, since
    an app that downloads but does not update the gallery is still far more
    use than one that refuses to boot.
    """
    # pylint: disable = import-outside-toplevel
    try:
        from java import jclass  # type: ignore

        import media_downloader

        bridge = jclass("com.tmd.android.StorageBridge")
        media_downloader.app.on_file_saved = platform_paths.MediaScanner(
            lambda path: bridge.scanFile(context, path)
        )
        import module.saved_backup as saved_backup

        # backup chats delete each file after uploading it; rescanning the
        # vanished path removes its gallery entry
        saved_backup.on_file_removed = lambda path: bridge.scanFile(context, path)
        logger.info("media scan hook enabled")
    except Exception as e:  # pylint: disable = broad-except
        logger.warning(f"media scan hook not enabled: {e}")


def _add_log_file(log_dir: str, level: Any) -> int:
    """Add the tdl.log sink (rotated like the CLI's) and return its loguru id."""
    sink_id: int = logger.add(
        os.path.join(log_dir, "tdl.log"),
        rotation=LOG_ROTATION,
        retention=LOG_RETENTION,
        level=level,
    )
    return sink_id


def _start_thread(target: Callable[[], Any], name: str) -> None:
    """Run `target` on a daemon thread."""
    threading.Thread(target=target, daemon=True, name=name).start()


def _read_interrupted_notice(safe_journal: SafeJournal) -> Optional[str]:
    """Describe the interrupted download and clear the journal.

    The journal is marked clean right after it is read, so the same
    interruption is reported once and not at every later launch.
    """
    interrupted = safe_journal.last_interrupted()
    safe_journal.mark_clean_exit()
    if interrupted is None:
        return None
    return (
        f"上次下载被中断：{interrupted.file_name}。"
        "未下完的部分已保留，重新开始下载会从断点继续。"
    )


# pylint: disable = R0914
def start(overrides: Optional[Dict[str, str]] = None) -> int:
    """Boot the web server and the download controller.

    Parameters
    ----------
    overrides: Optional[Dict[str, str]]
        Directories supplied by the Android native layer, keyed by the
        `platform_paths.Paths` field names.

    Returns
    -------
    int
        The port the web server listens on, for the WebView URL. The port
        the config asks for may be taken, in which case a free one is used.
    """
    global _journal, _interrupted_notice, _server  # pylint: disable = global-statement

    paths = platform_paths.resolve(overrides=overrides)
    os.makedirs(paths.data_dir, exist_ok=True)
    os.chdir(paths.data_dir)
    os.makedirs(paths.log_dir, exist_ok=True)
    os.makedirs(paths.temp_dir, exist_ok=True)
    sink_id = _add_log_file(paths.log_dir, "INFO")

    _journal = SafeJournal(RunJournal(os.path.join(paths.data_dir, JOURNAL_NAME)))
    _interrupted_notice = _read_interrupted_notice(_journal)

    config_path = os.path.join(paths.data_dir, "config.yaml")
    # The interrupted-run message is deliberately NOT in here: the native
    # layer reads it from interrupted_notice() and raises a dialog, which is
    # its owner. Adding it as an in-page banner too shows the same sentence
    # twice on every interrupted start.
    notices = [
        ensure_config_file(config_path, paths.save_path),
        ensure_data_file(os.path.join(paths.data_dir, "data.yaml")),
    ]
    notice = "；".join(n for n in notices if n)
    fill_default_credentials(config_path)
    drop_global_max_file_size(config_path)

    # pylint: disable = import-outside-toplevel
    import media_downloader
    from module.controller import CONNECT_TIMEOUT, Controller
    from module.pyrogram_extension import HookClient
    from module.web import make_web_server, register_gui

    app = media_downloader.app
    app.load_config()
    app.pre_run()
    app.on_download_start = _journal.mark_running
    app.on_download_end = _journal.mark_clean_exit
    # the native layer may put temp files outside the data directory, which
    # is the only place Application() can resolve them from on its own
    app.temp_save_path = paths.temp_dir
    if str(app.log_level).upper() != "INFO":
        # add the configured level before dropping the early INFO sink, so a
        # bad log_level still leaves a sink to record the error
        _add_log_file(paths.log_dir, app.log_level)
        logger.remove(sink_id)

    _start_thread(app.loop.run_forever, "asyncio")

    def make_client():
        return HookClient(
            "media_downloader",
            api_id=app.api_id,
            api_hash=app.api_hash,
            proxy=app.proxy or None,
            workdir=app.session_file_path,
            start_timeout=CONNECT_TIMEOUT,
            no_updates=True,
        )

    controller = Controller(
        app=app,
        loop=app.loop,
        client_factory=make_client,
        downloader=media_downloader,
        config_path=config_path,
    )
    if notice:
        controller.set_notice(notice)

    # native=None: /api/native/* answer 404, which is right on Android - the
    # folder picker is gone and the save path arrives through `overrides`.
    #
    # require_token_everywhere=True: on Android the loopback interface is
    # shared with every other installed app, so the plain GET pages the
    # desktop leaves open - /get_download_list above all - must be guarded
    # too. The WebView carries the token on its first navigation and then on
    # the cookie that navigation plants.
    register_gui(
        controller,
        token(),
        native=None,
        require_token_everywhere=True,
        platform="android",
    )
    _server, port = make_web_server("127.0.0.1", app.web_port)
    _start_thread(_server.serve_forever, "web")
    logger.info(f"Android web server listening on 127.0.0.1:{port}")
    controller.start()
    return port
