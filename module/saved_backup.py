"""Stream a chat's media to Telegram Saved Messages, one file at a time.

For a chat with ``backup_to_saved`` on, the run is a pipeline:

    download one file -> upload it to Saved Messages -> delete it locally

so the disk never holds more than ``max_backup_task`` files at once,
whatever the size of the channel. Local storage is a staging area, not an
archive.

Saved Messages has no folders, so each file is sent with a caption whose
first line is its would-be local path, ``<chat folder>/<month>/<file>``,
followed by ``#<chat folder> #<month> #c<chat id>``. The first two tags
are for a human browsing their Saved Messages; the id tag is what this
code searches on, because a channel can be renamed at any time and the
folder name goes with it.

That caption is also the backup's only index. Progress is rebuilt from it
(`backed_up_ids`), so uninstalling, upgrading or moving to another machine
costs a search, not the progress.
"""
import asyncio
import os
import re
import shutil
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import pyrogram
from loguru import logger

from module.backup_cursor import BackupProgress, watermark
from utils.format import format_byte, validate_title

SAVED_MESSAGES = "me"
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm"}


def hashtag(text: str) -> str:
    """Telegram hashtags stop at spaces and punctuation, so keep word chars only."""
    return "#" + (re.sub(r"\W+", "_", text).strip("_") or "_")


def chat_tag(chat_id) -> str:
    """The tag a chat's backups are found by: ``#c`` plus the bare id.

    The minus sign of a channel id would end the hashtag, so it is dropped.
    Ids are unique without it.
    """
    try:
        return f"#c{abs(int(chat_id))}"
    except (TypeError, ValueError):
        return hashtag(f"c{chat_id}")


def caption_for(folder: str, month_dir: str, name: str, chat_id) -> str:
    """Caption of a backed-up file: its path, then the tags it is found by."""
    return (
        f"{folder}/{month_dir}/{name}\n"
        f"{hashtag(folder)} {hashtag(month_dir)} {chat_tag(chat_id)}"
    )


def parse_caption(caption: Optional[str]) -> Optional[Tuple[str, str, str]]:
    """``(folder, month, name)`` from a caption, or None if it is not ours.

    Saved Messages holds whatever the user put there, and captions can be
    edited by hand, so anything that does not look like our three-part path
    is simply not a backup.
    """
    if not caption:
        return None
    parts = caption.split("\n", 1)[0].split("/")
    if len(parts) != 3 or not all(p.strip() for p in parts):
        return None
    return parts[0], parts[1], parts[2]


def message_id_of(name: str) -> Optional[int]:
    """The message id a downloaded file name starts with, e.g. '123 - a.mp4'."""
    match = re.match(r"(\d+)", name)
    return int(match.group(1)) if match else None


async def _retry_flood_wait(send: Callable[[], Any], what: str):
    """Run send(), waiting out Telegram's FloodWait as often as it asks."""
    while True:
        try:
            return await send()
        except pyrogram.errors.FloodWait as wait_err:
            logger.warning(f"backup {what}: FloodWait {wait_err.value}s")
            await asyncio.sleep(wait_err.value + 1)


async def backed_up_ids(client: pyrogram.Client, chat_id, folder: str) -> Set[int]:
    """Source message ids already in Saved Messages for this chat.

    This is the authoritative progress. It must be complete or not used at
    all: a half-read result would look like lost progress and re-upload the
    tail of the channel, so FloodWait is waited out rather than caught and
    turned into an early return.
    """
    found: Set[int] = set()
    tag = chat_tag(chat_id)

    async def scan():
        async for message in client.search_messages(  # type: ignore
            SAVED_MESSAGES, query=tag
        ):
            parsed = parse_caption(getattr(message, "caption", None))
            if not parsed:
                continue
            caption_folder, _month, name = parsed
            # the same id tag should only ever carry this chat's folder;
            # anything else is a hand-made message that happens to match
            if folder and caption_folder != folder:
                continue
            message_id = message_id_of(name)
            if message_id is not None:
                found.add(message_id)

    await _retry_flood_wait(scan, f"scan {tag}")
    return found


async def video_count(client: pyrogram.Client, chat_id) -> int:
    """How many videos the chat holds, asked of Telegram directly.

    One call, no history walk. Returns 0 when the client or the server
    cannot answer, which the GUI shows as "总数未知" rather than a wrong
    number.
    """
    counter = getattr(client, "search_messages_count", None)
    if counter is None:
        return 0
    try:
        return int(
            await _retry_flood_wait(
                lambda: counter(chat_id, filter=pyrogram.enums.MessagesFilter.VIDEO),
                f"count videos in {chat_id}",
            )
            or 0
        )
    except Exception as e:
        logger.warning(f"backup: could not count videos in {chat_id}: {e}")
        return 0


async def _send_local(
    client: pyrogram.Client,
    path: str,
    caption: str,
    message: Optional[pyrogram.types.Message],
    temp_path: str,
    progress: Optional[Callable] = None,
):
    """Upload the local file: videos as videos, everything else as a file.

    The file extension decides the type. The source message, when known,
    only supplies a video's duration, size and thumbnail.
    """
    ext = os.path.splitext(path)[1].lower()
    kwargs = {"caption": caption, "parse_mode": pyrogram.enums.ParseMode.DISABLED}
    if progress:
        kwargs["progress"] = progress
    if ext in VIDEO_EXTS:
        thumb = None
        video = getattr(message, "video", None)
        if video:
            kwargs.update(
                duration=video.duration or 0,
                width=video.width or 0,
                height=video.height or 0,
            )
            # pylint: disable = C0415
            from module.pyrogram_extension import download_thumbnail

            try:
                thumb = await download_thumbnail(client, temp_path, message)
            except Exception as e:
                logger.warning(f"backup {path}: no thumbnail ({e})")
        try:
            await client.send_video(
                SAVED_MESSAGES, path, thumb=thumb, supports_streaming=True, **kwargs
            )
        finally:
            if thumb and os.path.exists(thumb):
                os.remove(thumb)
    else:
        # images too: as photos Telegram would recompress them, as files
        # they stay the original
        await client.send_document(SAVED_MESSAGES, path, **kwargs)


async def upload(
    client: pyrogram.Client,
    path: str,
    caption: str,
    message: Optional[pyrogram.types.Message] = None,
    temp_path: str = "",
    progress: Optional[Callable] = None,
):
    """Upload one local file to Saved Messages; nothing is forwarded or copied.

    progress(sent_bytes, total_bytes) is called as pyrogram sends the file.
    """
    await _retry_flood_wait(
        lambda: _send_local(client, path, caption, message, temp_path, progress),
        path,
    )


# Called with the path of each staged file once it is deleted, so a platform
# media library can drop its record of it. Android registers every finished
# download with the gallery; without this, uploaded-then-deleted backup files
# would linger there as broken entries. None on the desktop.
on_file_removed: Optional[Callable[[str], None]] = None


def _discard(path: str):
    """Delete a staged file, and its month folder once that empties.

    Never fatal: a file we cannot delete has still been backed up, and
    refusing to move on would re-upload it forever.
    """
    try:
        os.remove(path)
    except OSError as e:
        logger.warning(f"backup: could not delete {path}: {e}")
        return
    if on_file_removed is not None:
        try:
            on_file_removed(path)
        except Exception as e:  # pylint: disable = W0703
            logger.warning(f"backup: on_file_removed hook failed: {e}")
    try:
        os.rmdir(os.path.dirname(path))
    except OSError:
        # not empty yet, or gone already
        pass


async def backup_one(
    client: pyrogram.Client,
    message: Optional[pyrogram.types.Message],
    chat_id,
    folder: str,
    month_dir: str,
    file_path: str,
    temp_path: str = "",
    progress: Optional[Callable] = None,
) -> bool:
    """Upload one staged file, then remove it locally. True when it is backed up.

    The local file is discarded either way: a failed upload leaves no
    resumable state, and the message id goes back in the queue instead, so
    keeping the remnant would only fill the disk this design exists to keep
    empty.
    """
    name = os.path.basename(file_path)
    try:
        await upload(
            client,
            file_path,
            caption_for(folder, month_dir, name, chat_id),
            message,
            temp_path,
            progress,
        )
    except asyncio.CancelledError:
        _discard(file_path)
        raise
    except Exception as e:
        logger.error(f"backup of {folder}/{month_dir}/{name} failed: {e}")
        _discard(file_path)
        return False
    _discard(file_path)
    return True


class UploadTracker:
    """Files being uploaded right now, with progress and speed, for the GUI."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self.files: Dict[str, Dict[str, Any]] = {}

    def start(self, path: str, folder: str, month_dir: str) -> Callable:
        """Register a file; returns the progress callback to hand to pyrogram."""
        now = self.clock()
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        entry = {
            "chat": folder,
            "month": month_dir,
            "name": os.path.basename(path),
            "size": size,
            "sent": 0,
            "speed": 0,
            "_mark_bytes": 0,
            "_mark_time": now,
        }
        self.files[path] = entry

        def progress(current: int, total: int):
            entry["sent"] = current
            entry["size"] = total or entry["size"]
            now = self.clock()
            # speed over at least a second, like the download list
            if now - entry["_mark_time"] >= 1.0:
                entry["speed"] = int(
                    (current - entry["_mark_bytes"]) / (now - entry["_mark_time"])
                )
                entry["_mark_bytes"] = current
                entry["_mark_time"] = now

        return progress

    def finish(self, path: str):
        """The file is sent, failed or cancelled: it leaves the list."""
        self.files.pop(path, None)

    def snapshot(self) -> Dict[str, Any]:
        """{"files": [...], "speed": bytes per second over all files}."""
        files = [
            {k: v for k, v in entry.items() if not k.startswith("_")}
            for entry in self.files.values()
        ]
        return {"files": files, "speed": sum(f["speed"] for f in files)}


class SavedBackup:
    """Runs the download-upload-delete pipeline for every chat with backup on.

    Chats are handled one at a time. Within a chat, up to
    ``app.max_backup_task`` files are in flight, which is what bounds the
    disk: peak usage is that many files, never the channel.
    """

    def __init__(self, app: Any, state_path: str, download_one: Callable):
        self.app = app
        self.progress = BackupProgress(state_path)
        self.uploads = UploadTracker()
        # chat key -> what is happening right now, for the GUI
        self.current: Dict[str, str] = {}
        # chat key -> how many videos the chat holds, 0 when unknown
        self.totals: Dict[str, int] = {}
        # download_one(client, chat_id, message) -> local path, or None
        # when the message was skipped or could not be downloaded. chat_id
        # is the key config uses, which may be a username, not message.chat.id
        self.download_one = download_one
        self._folders: Dict[str, str] = {}

    async def _folder(self, client: pyrogram.Client, chat_id) -> str:
        """The chat's download folder name, as download_media names it."""
        key = str(chat_id)
        if key not in self._folders:
            chat = await client.get_chat(chat_id)
            self._folders[key] = validate_title(chat.title or key)
        return self._folders[key]

    async def _done_set(self, client: pyrogram.Client, chat_id, folder: str) -> Set[int]:
        """Ids this chat need not look at again.

        The local cache is only trusted as a fast path: when it has no
        cursor for the chat (fresh install, upgrade, new machine) the set is
        rebuilt from Saved Messages, which is the real record.
        """
        key = str(chat_id)
        done = self.progress.done(key)
        if self.progress.cursor(key):
            return done
        self.current[key] = "正在检查收藏夹里已有的文件…"
        remote = await backed_up_ids(client, chat_id, folder)
        self.progress.extend_sent(key, remote)
        return done | remote

    def _clear_staging(self, folder: str):
        """Empty this chat's staging folder before the walk starts.

        Everything a backup chat downloads is deleted once uploaded, so
        anything still there is a remnant of a killed run. Left alone it
        would make download_media report "already downloaded" and return no
        path, and the message would never be uploaded.

        `folder` comes from the channel's own title, which its owner can
        change at any time, and validate_title does not strip dots: a
        channel called ".." would otherwise aim this delete at the parent
        of save_path. Nothing is removed unless it resolves to a direct
        child of save_path.
        """
        base = os.path.realpath(self.app.save_path)
        root = os.path.realpath(os.path.join(base, folder))
        if os.path.dirname(root) != base or root == base:
            logger.warning(
                f"backup: refusing to clear {root!r}, "
                f"not a folder directly inside {base!r}"
            )
            return
        if os.path.isdir(root):
            shutil.rmtree(root, ignore_errors=True)

    async def sync_chat(self, client: pyrogram.Client, chat_id, chat_config):
        """Walk this chat from its watermark, staging one file at a time."""
        # pylint: disable = C0415
        from module.get_chat_history_v2 import get_chat_history_v2

        key = str(chat_id)
        folder = await self._folder(client, chat_id)
        self.totals[key] = await video_count(client, chat_id)
        self._clear_staging(folder)
        done = await self._done_set(client, chat_id, folder)
        cursor = self.progress.cursor(key)

        limit = asyncio.Semaphore(max(1, self.app.max_backup_task))
        seen: List[int] = []
        tasks: List[asyncio.Task] = []

        async def handle(message):
            async with limit:
                if not self.app.is_running:
                    return
                file_path = await self.download_one(client, chat_id, message)
                if not file_path:
                    # skipped for good (oversize, duplicate, no media) or
                    # failed; either way download_one has recorded which
                    return
                month_dir = os.path.basename(os.path.dirname(file_path))
                self.current[key] = (
                    f"正在上传 {month_dir}/{os.path.basename(file_path)}"
                )
                report = self.uploads.start(file_path, folder, month_dir)
                try:
                    ok = await backup_one(
                        client,
                        message,
                        chat_id,
                        folder,
                        month_dir,
                        file_path,
                        self.app.temp_save_path,
                        report,
                    )
                finally:
                    self.uploads.finish(file_path)
                if ok:
                    self.progress.add_sent(key, message.id)
                    logger.info(f"backed up {folder}/{month_dir}/{message.id}")

        def advance():
            """Move the cursor over the leading run of ids that are all done.

            History is walked oldest first, so `seen` is already ascending.
            Ids at or below the new mark are settled and are dropped, which
            keeps this O(what is still in flight) rather than O(channel).
            """
            mark = watermark(self.progress.done(key), seen)
            if mark:
                self.progress.set_cursor(key, mark)
                del seen[: seen.index(mark) + 1]

        try:
            async for message in get_chat_history_v2(  # type: ignore
                client, chat_id, offset_id=cursor, reverse=True
            ):
                if not self.app.is_running:
                    break
                if getattr(message, "empty", False):
                    continue
                seen.append(message.id)
                if message.id in done:
                    advance()
                    continue
                tasks.append(asyncio.ensure_future(handle(message)))
                # keep the task list from growing with the channel
                if len(tasks) >= self.app.max_backup_task * 4:
                    await asyncio.gather(*tasks)
                    tasks = []
                    advance()
            if tasks:
                await asyncio.gather(*tasks)
                tasks = []
        finally:
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            advance()
            self.current.pop(key, None)

    async def run(self, client: pyrogram.Client):
        """One pass over every chat with backup on, one chat at a time."""
        if self.app.file_path_prefix[:2] != ["chat_title", "media_datetime"]:
            if any(c.backup_to_saved for c in self.app.chat_download_config.values()):
                logger.warning(
                    "backup to Saved Messages needs file_path_prefix to start "
                    "with chat_title, media_datetime; skipped"
                )
            return
        for chat_id, chat_config in list(self.app.chat_download_config.items()):
            if not chat_config.backup_to_saved or not self.app.is_running:
                continue
            try:
                await self.sync_chat(client, chat_id, chat_config)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.exception(f"backup of {chat_id} failed: {e}")
            finally:
                self.current.pop(str(chat_id), None)

    def record_skip(self, chat_id, message_id: int):
        """Never look at this message again (oversize, duplicate, no media)."""
        self.progress.add_skipped(str(chat_id), message_id)

    def status(self) -> Dict[str, Dict[str, Any]]:
        """Per-chat backup progress, for the GUI."""
        result = {}
        for chat_id, config in self.app.chat_download_config.items():
            if not config.backup_to_saved:
                continue
            key = str(chat_id)
            counts = self.progress.counts(key)
            counts["current"] = self.current.get(key, "")
            counts["total"] = self.totals.get(key, 0)
            result[key] = counts
        return result

    def upload_status(self) -> Dict[str, Any]:
        """Files being uploaded, for the GUI's uploading tab."""
        snapshot = self.uploads.snapshot()
        return {
            "files": [
                {
                    "chat": f["chat"],
                    "month": f["month"],
                    "name": f["name"],
                    "size": format_byte(f["size"]),
                    "progress": round(f["sent"] / f["size"] * 100, 1)
                    if f["size"]
                    else 0,
                    "speed": format_byte(f["speed"]) + "/s",
                }
                for f in snapshot["files"]
            ],
            "speed": format_byte(snapshot["speed"]) + "/s",
            "months": {k: v for k, v in self.current.items() if v},
        }
