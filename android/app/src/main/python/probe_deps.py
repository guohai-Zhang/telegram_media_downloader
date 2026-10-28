"""On-device verification that every Android dependency installs and imports.

`run()` returns one `OK` / `FAIL` line per entry in `requirements-android.txt`,
plus the application's own import chain. MainActivity writes the result to
logcat under the `PROBE` tag; a build that compiles is not evidence that the
imports work, so this is the task's actual proof.
"""

import os
import sys
import tempfile
import traceback

# (label, import-and-smoke-test callable) - one per requirements-android.txt
# entry, in the order they appear there.
CHECKS = []


def _check(label):
    def wrap(fn):
        CHECKS.append((label, fn))
        return fn

    return wrap


@_check("python")
def _python():
    import platform

    return "%s / %s" % (platform.python_version(), platform.machine())


@_check("pyrogram(fork)")
def _pyrogram():
    import pyrogram
    from pyrogram.types import Video  # the fork's patched types

    assert Video is not None
    return pyrogram.__version__


@_check("PyYAML")
def _pyyaml():
    import yaml

    assert yaml.safe_load("a: 1") == {"a": 1}
    return yaml.__version__


@_check("rich")
def _rich():
    import rich  # noqa: F401
    from importlib.metadata import version
    from rich.logging import RichHandler

    # rich 12.5.1 exposes no module-level __version__.
    assert RichHandler is not None
    return version("rich")


@_check("TgCrypto")
def _tgcrypto():
    import tgcrypto

    key = b"\x00" * 32
    iv = b"\x00" * 32
    data = b"\x01" * 16
    enc = tgcrypto.ige256_encrypt(data, key, iv)
    assert tgcrypto.ige256_decrypt(enc, key, iv) == data
    return "ige256 roundtrip ok"


@_check("loguru")
def _loguru():
    import loguru

    return loguru.__version__


@_check("Werkzeug")
def _werkzeug():
    import werkzeug
    from werkzeug.urls import url_quote  # removed in 2.3+, flask 2.2.2 needs it

    assert url_quote is not None
    return werkzeug.__version__


@_check("flask")
def _flask():
    import flask

    assert flask.Flask("probe") is not None
    return flask.__version__


@_check("ply")
def _ply():
    import ply
    import ply.lex  # noqa: F401

    return getattr(ply, "__version__", "ok")


@_check("ruamel.yaml")
def _ruamel():
    from ruamel import yaml

    assert yaml.YAML() is not None
    return yaml.version_info and ".".join(str(p) for p in yaml.version_info[:3])


@_check("flask-login")
def _flask_login():
    import flask_login

    assert flask_login.LoginManager is not None
    return flask_login.__version__


@_check("pycryptodome")
def _pycryptodome():
    from Crypto.Cipher import AES

    cipher = AES.new(b"\x00" * 16, AES.MODE_ECB)
    assert len(cipher.encrypt(b"\x01" * 16)) == 16
    return "AES block ok"


@_check("requests")
def _requests():
    import requests

    return requests.__version__


@_check("sqlite3")
def _sqlite3():
    import sqlite3

    return sqlite3.sqlite_version


def _app_workdir():
    """A writable directory holding the config files the app expects."""
    workdir = os.path.join(tempfile.gettempdir(), "probe_workdir")
    os.makedirs(workdir, exist_ok=True)
    os.chdir(workdir)
    from module.gui_config import ensure_config_file, ensure_data_file

    ensure_config_file(os.path.join(workdir, "config.yaml"), workdir)
    ensure_data_file(os.path.join(workdir, "data.yaml"))
    return workdir


@_check("module.app")
def _module_app():
    """bot.py and cloud_drive.py stay packaged; app.py imports CloudDrive at
    module level, so this proves that chain is intact on-device."""
    _app_workdir()
    from module.app import Application  # noqa: F401
    from module.cloud_drive import CloudDrive  # noqa: F401

    return "import chain ok (cloud_drive present)"


@_check("media_downloader")
def _media_downloader():
    """media_downloader imports module.bot at module level and constructs
    Application() at import time, hence the working directory above."""
    _app_workdir()
    import media_downloader  # noqa: F401
    from module.bot import start_download_bot  # noqa: F401

    return "import chain ok (bot present)"


@_check("android_main")
def _android_main():
    _app_workdir()
    import android_main

    assert callable(android_main.start)
    assert callable(android_main.token)
    assert callable(android_main.interrupted_notice)
    assert callable(android_main.journal)
    return "entry points present"


def run():
    """Return the full probe report as text, one line per dependency."""
    lines = []
    for label, fn in CHECKS:
        try:
            detail = fn()
            lines.append("OK   %-16s -> %s" % (label, detail))
        except Exception:  # noqa: BLE001 - the probe reports, never raises
            detail = traceback.format_exc().strip().splitlines()[-1]
            lines.append("FAIL %-16s -> %s" % (label, detail))
    failures = sum(1 for line in lines if line.startswith("FAIL"))
    lines.append(
        "SUMMARY %d/%d OK (python %s)"
        % (len(CHECKS) - failures, len(CHECKS), sys.version.split()[0])
    )
    return "\n".join(lines)
