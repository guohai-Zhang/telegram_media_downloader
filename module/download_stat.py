"""Download Stat"""
import asyncio
import contextlib
import time
from collections import deque
from enum import Enum

from loguru import logger
from pyrogram import Client

from module.app import TaskNode


class DownloadState(Enum):
    """Download state"""

    Downloading = 1
    StopDownload = 2


_download_result: dict = {}
_total_downloaded: int = 0
# (time, cumulative bytes) over all files, newest last
_total_samples: deque = deque()
# transfers handed to pyrogram and not yet returned, including ones still
# waiting for their first byte
_in_flight: int = 0
_download_state: DownloadState = DownloadState.Downloading

# pyrogram reports progress once per 1MB chunk, so a slow file may report only
# every few tens of seconds. Speeds are averaged over this window and measured
# up to *now*, so a stalled transfer decays towards 0 instead of freezing on
# its last value.
SPEED_WINDOW = 10.0
# a gap between two chunks this long is worth a line in the log
SLOW_CHUNK_SECONDS = 5.0


def _push_sample(samples: deque, now: float, total: int):
    samples.append((now, total))
    # keep exactly one sample at or before the window start, as the anchor
    while len(samples) > 2 and now - samples[1][0] >= SPEED_WINDOW:
        samples.popleft()


def _window_speed(samples, now: float) -> int:
    if not samples:
        return 0
    anchor_time, anchor_bytes = samples[0]
    elapsed = now - anchor_time
    if elapsed <= 0:
        return 0
    return max(int((samples[-1][1] - anchor_bytes) / elapsed), 0)


def get_download_result() -> dict:
    """get global download result"""
    return _download_result


def file_download_speed(entry: dict, now: float = None) -> int:
    """Smoothed speed of one _download_result entry, in bytes per second."""
    if entry.get("down_byte") == entry.get("total_size"):
        return 0
    samples = entry.get("samples")
    if samples is None:
        return int(entry.get("download_speed", 0))
    return _window_speed(samples, time.time() if now is None else now)


def get_total_download_speed(now: float = None) -> int:
    """Smoothed speed over all files, in bytes per second."""
    return _window_speed(_total_samples, time.time() if now is None else now)


def get_downloaded_bytes() -> int:
    """Bytes received since the run started."""
    return _total_downloaded


def has_active_download() -> bool:
    """Whether any transfer is currently in pyrogram's hands.

    Progress entries are not usable for this: they are only created once the
    first chunk arrives, so a transfer stuck before its first byte would look
    idle, and they are never removed, so a file that failed mid-way would look
    active for the rest of the run.

    A paused run is not active either: the progress callback blocks inside the
    transfer, so it keeps the count up while no bytes arrive -- indistinguishable
    from a stuck connection.
    """
    if _download_state is DownloadState.StopDownload:
        return False
    return _in_flight > 0


@contextlib.contextmanager
def transfer_in_flight():
    """Count one transfer as in flight for the duration of the block."""
    # pylint: disable = W0603
    global _in_flight
    _in_flight += 1
    try:
        yield
    finally:
        _in_flight -= 1


def get_download_state() -> DownloadState:
    """get download state"""
    return _download_state


# pylint: disable = W0603
def set_download_state(state: DownloadState):
    """set download state"""
    global _download_state
    _download_state = state


def reset_download_stat():
    """Clear per-run progress so a new download run starts from a clean slate."""
    # pylint: disable = W0603
    global _total_downloaded
    global _download_state
    _download_result.clear()
    _total_downloaded = 0
    _total_samples.clear()
    _download_state = DownloadState.Downloading


async def update_download_status(
    down_byte: int,
    total_size: int,
    message_id: int,
    file_name: str,
    start_time: float,
    node: TaskNode,
    client: Client,
):
    """update_download_status"""
    # pylint: disable = W0603
    global _total_downloaded

    if node.is_stop_transmission:
        client.stop_transmission()

    chat_id = node.chat_id

    while get_download_state() == DownloadState.StopDownload:
        if node.is_stop_transmission:
            client.stop_transmission()
        await asyncio.sleep(1)

    cur_time = time.time()
    if not _download_result.get(chat_id):
        _download_result[chat_id] = {}

    entry = _download_result[chat_id].get(message_id)
    if entry is None:
        entry = {
            "down_byte": 0,
            "total_size": total_size,
            "file_name": file_name,
            "start_time": start_time,
            "end_time": start_time,
            "download_speed": 0,
            "task_id": node.task_id,
            "samples": deque([(start_time, 0)]),
            "chunks": 0,
            "max_gap": 0.0,
        }
        _download_result[chat_id][message_id] = entry

    # time spent waiting for this chunk: tells a throttled server (every chunk
    # equally slow) apart from a flaky link (occasional long stalls)
    gap = cur_time - entry["end_time"]
    if gap >= SLOW_CHUNK_SECONDS:
        logger.info(
            f"slow chunk: {file_name} waited {gap:.1f}s for "
            f"{down_byte - entry['down_byte']} bytes"
        )
    _total_downloaded += max(down_byte - entry["down_byte"], 0)
    entry["down_byte"] = down_byte
    entry["end_time"] = cur_time
    entry["chunks"] += 1
    entry["max_gap"] = max(entry["max_gap"], gap)
    _push_sample(entry["samples"], cur_time, down_byte)
    _push_sample(_total_samples, cur_time, _total_downloaded)
    entry["download_speed"] = _window_speed(entry["samples"], cur_time)

    if down_byte == total_size:
        spent = max(cur_time - start_time, 0.001)
        logger.info(
            f"download stat: {file_name} {total_size} bytes in {spent:.1f}s, "
            f"avg {int(total_size / spent)} B/s, {entry['chunks']} chunks, "
            f"slowest chunk {entry['max_gap']:.1f}s"
        )
