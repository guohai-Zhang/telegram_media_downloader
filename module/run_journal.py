"""Record what is downloading so a killed run can be reported next launch."""

import json
import os
from dataclasses import dataclass
from typing import Optional

_RUNNING = "running"
_CLEAN = "clean"


@dataclass
class InterruptedRun:
    """The download that was in progress when the previous run died.

    Attributes
    ----------
    chat_id: int
        Chat the media belongs to.
    message_id: int
        Message carrying the media.
    file_name: str
        Name of the file being downloaded.
    """

    chat_id: int
    message_id: int
    file_name: str


class RunJournal:
    """Single-file JSON journal of the current download.

    A process killed by the system cannot announce it, so the journal says
    "running" while work is in flight and "clean" after a normal exit.
    Finding "running" at the next launch means the previous run was
    interrupted.

    The journal may itself be killed mid-write, so writes are atomic and
    any unreadable journal is treated as "no interruption recorded".

    Parameters
    ----------
    path: str
        Location of the journal file.
    """

    def __init__(self, path: str):
        self.path = path

    def mark_running(self, chat_id: int, message_id: int, file_name: str) -> None:
        """Record that `file_name` of the given message is being downloaded."""
        self._write(
            {
                "state": _RUNNING,
                "chat_id": chat_id,
                "message_id": message_id,
                "file_name": file_name,
            }
        )

    def mark_clean_exit(self) -> None:
        """Record that the app is exiting normally."""
        self._write({"state": _CLEAN})

    def last_interrupted(self) -> Optional[InterruptedRun]:
        """Return the download the previous run died in, if any.

        Returns
        -------
        Optional[InterruptedRun]
            `None` after a clean exit, with no journal, or when the journal
            is empty, corrupt or not shaped as expected.
        """
        try:
            with open(self.path, encoding="utf-8") as journal:
                data = json.load(journal)

            if data["state"] != _RUNNING:
                return None

            chat_id, message_id = data["chat_id"], data["message_id"]
            file_name = data["file_name"]
            if (
                not isinstance(chat_id, int)
                or not isinstance(message_id, int)
                or not isinstance(file_name, str)
            ):
                return None
            return InterruptedRun(chat_id, message_id, file_name)
        except Exception:  # pylint: disable=broad-except
            # a damaged journal must never keep the app from starting
            return None

    def _write(self, data: dict) -> None:
        """Replace the journal atomically via a temp file and `os.replace`."""
        directory = os.path.dirname(self.path)
        if directory:
            os.makedirs(directory, exist_ok=True)

        tmp_path = self.path + ".tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as tmp:
                json.dump(data, tmp)
                tmp.flush()
                os.fsync(tmp.fileno())
            os.replace(tmp_path, self.path)
        except BaseException:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
            raise
