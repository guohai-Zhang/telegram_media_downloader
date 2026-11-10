"""Backup progress: the watermark cursor and its local cache.

The cursor is a *watermark*: the last message id up to which every message
has been dealt with (backed up, or permanently skipped). It is never the
largest finished id. With several files in flight, 100 and 103 can finish
while 102 is still uploading; the watermark stays at 100 so a crash cannot
make 102 be skipped forever.

The cache here is only a fast path. The authoritative progress lives in
Saved Messages itself (see `module.saved_backup.backed_up_ids`), so
uninstalling the app or moving to another machine loses nothing: the
cursor is rebuilt from the captions of the backed-up files.
"""
import json
import os
from typing import Dict, Iterable, List, Set

from loguru import logger

STATE_FILE_NAME = "backup_progress.json"


def watermark(done: Set[int], candidates: Iterable[int]) -> int:
    """The last id of the leading run of `candidates` that is entirely done.

    `candidates` must be ascending and hold only the ids this backup is
    responsible for. Ids missing from it (deleted messages, text-only
    messages) are not holes: they were never ours to back up.

    `done` must include permanently skipped ids as well as backed-up ones.
    An oversize file never reaches Saved Messages, so leaving it out would
    park the cursor in front of it forever.
    """
    last = 0
    for message_id in candidates:
        if message_id not in done:
            break
        last = message_id
    return last


class BackupProgress:
    """Per-chat backup progress, cached as JSON next to data.yaml.

    Every mutation is written through, so a kill never costs more than the
    file currently in flight.

    * ``cursor``  - the watermark, see `watermark`.
    * ``skipped`` - ids permanently skipped (oversize, duplicate, no media).
                    They never appear in Saved Messages, so only this cache
                    remembers them; losing it just means they get looked at
                    once more, which costs one metadata read each.
    * ``sent``    - ids uploaded recently. Telegram's search lags behind a
                    fresh upload, so a restart right after one would not see
                    it yet; this cache covers that window.
    """

    def __init__(self, path: str):
        self.path = path
        self.cursors: Dict[str, int] = {}
        self.skips: Dict[str, List[int]] = {}
        self.sends: Dict[str, List[int]] = {}
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self.cursors = data.get("cursors") or {}
                self.skips = data.get("skipped") or {}
                self.sends = data.get("sent") or {}
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            logger.warning(f"ignoring unreadable {path}: {e}")

    def _save(self):
        tmp = f"{self.path}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "cursors": self.cursors,
                        "skipped": self.skips,
                        "sent": self.sends,
                    },
                    f,
                    ensure_ascii=False,
                    indent=1,
                )
            os.replace(tmp, self.path)
        except OSError as e:
            # the cache is an optimisation; failing to write it must not
            # take the backup down, it only costs a rebuild next time
            logger.warning(f"could not write {self.path}: {e}")

    def cursor(self, chat_key: str) -> int:
        """The watermark, or 0 when this chat has no cached progress."""
        return int(self.cursors.get(chat_key, 0) or 0)

    def set_cursor(self, chat_key: str, value: int):
        """Move the watermark forward; it never goes back."""
        if value > self.cursor(chat_key):
            self.cursors[chat_key] = value
            self._save()

    def skipped(self, chat_key: str) -> Set[int]:
        """Ids permanently skipped for this chat."""
        return set(self.skips.get(chat_key, []))

    def add_skipped(self, chat_key: str, message_id: int):
        """Never look at this message again."""
        ids = self.skips.setdefault(chat_key, [])
        if message_id not in ids:
            ids.append(message_id)
            self._save()

    def sent(self, chat_key: str) -> Set[int]:
        """Ids uploaded by this install, search index or not."""
        return set(self.sends.get(chat_key, []))

    def add_sent(self, chat_key: str, message_id: int):
        """Record one upload right away, so a crash cannot make it resend."""
        ids = self.sends.setdefault(chat_key, [])
        if message_id not in ids:
            ids.append(message_id)
            self._save()

    def extend_sent(self, chat_key: str, message_ids: Iterable[int]):
        """Record many uploads with a single write.

        Used when the set is rebuilt from Saved Messages: a per-id write
        would mean one disk write per backed-up file, tens of thousands of
        them for a large channel.
        """
        ids = self.sends.setdefault(chat_key, [])
        known = set(ids)
        added = [i for i in message_ids if i not in known]
        if added:
            ids.extend(added)
            self._save()

    def done(self, chat_key: str) -> Set[int]:
        """Everything this chat no longer needs to look at."""
        return self.sent(chat_key) | self.skipped(chat_key)

    def counts(self, chat_key: str) -> Dict[str, int]:
        """What the GUI shows: how much is backed up and how much was skipped."""
        return {
            "cursor": self.cursor(chat_key),
            "done": len(self.sends.get(chat_key, [])),
            "skipped": len(self.skips.get(chat_key, [])),
        }
