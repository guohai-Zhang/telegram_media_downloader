"""Download a file over several connections, several chunks at a time.

pyrogram keeps one connection per DC and pulls a file one 1 MB chunk at a
time, waiting for each response before asking for the next. That caps a single
file at CHUNK_SIZE / RTT no matter how much bandwidth is available -- at a
300 ms round trip a 1 Gbps link still only yields ~3 MB/s -- and it puts every
concurrent download on one TCP connection, so one degraded path slows all of
them and one stalled connection stalls everything.

This module lifts both caps: a pool of sessions per DC, and several chunk
requests in flight at once, spread over that pool. Chunks are still yielded in
order, because the caller writes them to the file sequentially.

Both are off by default. More connections and more in-flight requests mean
more load on Telegram's side, which answers with FLOOD_WAIT, so the limits are
deliberately small and configurable rather than maximised.
"""
import asyncio
from typing import Any, Callable, List, Optional, Sequence

import pyrogram
from pyrogram import raw
from pyrogram.errors import AuthBytesInvalid
from pyrogram.session import Session
from pyrogram.session.auth import Auth

# pyrogram's transfer chunk size; Telegram requires a power-of-two limit that
# divides the offset, so this is not a free parameter
CHUNK_SIZE = 1024 * 1024


class RoundRobin:
    """Hand out the items of a pool one after another, forever."""

    def __init__(self, items: Sequence[Any]):
        if not items:
            raise ValueError("round robin over an empty pool")
        self._items = list(items)
        self._next = 0

    def __call__(self) -> Any:
        item = self._items[self._next % len(self._items)]
        self._next += 1
        return item


async def _new_media_session(client: pyrogram.Client, dc_id: int) -> Session:
    """Start one more media session for dc_id, outside pyrogram's cache.

    Mirrors pyrogram's own get_session, minus the caching: the point here is
    to end up with several connections to the same DC.
    """
    test_mode = await client.storage.test_mode()
    is_home_dc = dc_id == await client.storage.dc_id()
    auth_key = (
        await client.storage.auth_key()
        if is_home_dc
        else await Auth(client, dc_id, test_mode).create()
    )
    session = Session(client, dc_id, auth_key, test_mode, is_media=True)
    await session.start()

    if is_home_dc:
        return session

    for _ in range(3):
        exported_auth = await client.invoke(
            raw.functions.auth.ExportAuthorization(dc_id=dc_id)
        )
        try:
            await session.invoke(
                raw.functions.auth.ImportAuthorization(
                    id=exported_auth.id, bytes=exported_auth.bytes
                )
            )
        except AuthBytesInvalid:
            continue
        else:
            break
    else:
        await session.stop()
        raise AuthBytesInvalid

    return session


async def get_session_pool(
    client: pyrogram.Client, dc_id: int, pool_size: int
) -> List[Session]:
    """The sessions to spread this DC's chunk requests over.

    The first one is pyrogram's own cached session, so everything that does
    not go through this module keeps working unchanged.
    """
    # pylint: disable = import-outside-toplevel
    from pyrogram.methods.messages.inline_session import get_session

    if not hasattr(client, "media_session_pool"):
        client.media_session_pool = {}
        client.media_session_pool_lock = asyncio.Lock()

    async with client.media_session_pool_lock:
        pool = client.media_session_pool.setdefault(dc_id, [])
        if not pool:
            pool.append(await get_session(client, dc_id))
        while len(pool) < pool_size:
            pool.append(await _new_media_session(client, dc_id))
        return pool[:pool_size]


def pooled_sessions(client: pyrogram.Client) -> List[Session]:
    """Every extra session this module opened, for the speed watchdog."""
    pool = getattr(client, "media_session_pool", {})
    return [session for sessions in pool.values() for session in sessions]


# pylint: disable = R0914
async def parallel_get_file(
    location: Any,
    file_size: int,
    pick_session: Callable[[], Any],
    chunks_in_flight: int,
    offset: int = 0,
    limit: int = 0,
    progress: Optional[Callable] = None,
    progress_args: tuple = (),
):
    """Yield a file's chunks in order, keeping several requests in flight.

    Args:
        location: the InputFileLocation to read.
        file_size: the file's size, used to avoid asking past its end.
        pick_session: returns the session the next request should go on.
        chunks_in_flight: how many chunk requests may be outstanding.
        offset: first chunk to fetch, in chunks.
        limit: how many chunks to fetch at most; 0 means to the end.
        progress: called with (bytes so far, file_size, *progress_args).
    """
    start_byte = abs(offset) * CHUNK_SIZE
    total_chunks = None
    if file_size:
        remaining = max(file_size - start_byte, 0)
        total_chunks = -(-remaining // CHUNK_SIZE)
    if limit:
        wanted = abs(limit)
        total_chunks = wanted if total_chunks is None else min(total_chunks, wanted)

    def request(index: int) -> asyncio.Task:
        session = pick_session()
        return asyncio.ensure_future(
            session.invoke(
                raw.functions.upload.GetFile(
                    location=location,
                    offset=start_byte + index * CHUNK_SIZE,
                    limit=CHUNK_SIZE,
                ),
                sleep_threshold=30,
            )
        )

    def may_request(index: int) -> bool:
        return total_chunks is None or index < total_chunks

    in_flight: List[asyncio.Task] = []
    next_index = 0
    while len(in_flight) < chunks_in_flight and may_request(next_index):
        in_flight.append(request(next_index))
        next_index += 1

    delivered = 0
    try:
        while in_flight:
            result = await in_flight.pop(0)
            if not isinstance(result, raw.types.upload.File):
                # a CDN redirect cannot be served from this pool; the caller
                # falls back to pyrogram's own sequential path
                raise TypeError("unexpected upload response, cannot download in parallel")

            chunk = result.bytes
            yield chunk

            delivered += len(chunk)
            if progress:
                await progress(
                    min(start_byte + delivered, file_size) if file_size else delivered,
                    file_size,
                    *progress_args,
                )

            if len(chunk) < CHUNK_SIZE:
                # short chunk means end of file; anything still in flight is
                # reading past the end
                break
            if may_request(next_index):
                in_flight.append(request(next_index))
                next_index += 1
    finally:
        for task in in_flight:
            task.cancel()
        if in_flight:
            await asyncio.gather(*in_flight, return_exceptions=True)


def build_location(file_id) -> Any:
    """The InputFileLocation pyrogram would build for this file.

    Mirrors pyrogram's get_file so the parallel path asks for exactly the same
    bytes as the sequential one.
    """
    # pylint: disable = import-outside-toplevel
    from pyrogram import utils
    from pyrogram.file_id import FileType, ThumbnailSource

    file_type = file_id.file_type

    if file_type == FileType.CHAT_PHOTO:
        if file_id.chat_id > 0:
            peer = raw.types.InputPeerUser(
                user_id=file_id.chat_id, access_hash=file_id.chat_access_hash
            )
        elif file_id.chat_access_hash == 0:
            peer = raw.types.InputPeerChat(chat_id=-file_id.chat_id)
        else:
            peer = raw.types.InputPeerChannel(
                channel_id=utils.get_channel_id(file_id.chat_id),
                access_hash=file_id.chat_access_hash,
            )
        return raw.types.InputPeerPhotoFileLocation(
            peer=peer,
            photo_id=file_id.media_id,
            big=file_id.thumbnail_source == ThumbnailSource.CHAT_PHOTO_BIG,
        )

    if file_type == FileType.PHOTO:
        return raw.types.InputPhotoFileLocation(
            id=file_id.media_id,
            access_hash=file_id.access_hash,
            file_reference=file_id.file_reference,
            thumb_size=file_id.thumbnail_size,
        )

    return raw.types.InputDocumentFileLocation(
        id=file_id.media_id,
        access_hash=file_id.access_hash,
        file_reference=file_id.file_reference,
        thumb_size=file_id.thumbnail_size,
    )


class FastDownloadMixin:
    """Serve get_file from a pool of connections, several chunks at a time.

    Falls back to pyrogram's sequential download whenever the faster path does
    not apply: switched off, nothing to gain from it, or a CDN file. The
    fallback is only safe before the first chunk has been handed out, so it is
    decided on the first response and never mid-file.
    """

    fast_download: bool = False
    fast_download_connections: int = 1
    fast_download_chunks: int = 1

    async def get_file(  # pylint: disable = too-many-arguments
        self,
        file_id,
        file_size: int = 0,
        limit: int = 0,
        offset: int = 0,
        progress: Optional[Callable] = None,
        progress_args: tuple = (),
    ):
        """Yield the file's chunks in order."""
        connections = max(int(getattr(self, "fast_download_connections", 1)), 1)
        chunks = max(int(getattr(self, "fast_download_chunks", 1)), 1)
        use_pool = getattr(self, "fast_download", False) and (
            connections > 1 or chunks > 1
        )

        if use_pool:
            delivered = 0
            try:
                pool = await get_session_pool(self, file_id.dc_id, connections)
                async for chunk in parallel_get_file(
                    location=build_location(file_id),
                    file_size=file_size,
                    pick_session=RoundRobin(pool),
                    chunks_in_flight=chunks,
                    offset=offset,
                    limit=limit,
                    progress=progress,
                    progress_args=progress_args,
                ):
                    delivered += 1
                    yield chunk
                return
            except TypeError:
                if delivered:
                    # bytes are already written to the file; restarting here
                    # would duplicate them
                    raise

        async for chunk in super().get_file(
            file_id, file_size, limit, offset, progress, progress_args
        ):
            yield chunk
