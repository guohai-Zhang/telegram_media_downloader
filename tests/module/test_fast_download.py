"""test fast_download"""
import asyncio
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from pyrogram import raw

sys.path.append("..")  # Adds higher directory to python modules path.

from module import fast_download  # noqa: E402
from module.fast_download import (  # noqa: E402
    CHUNK_SIZE,
    FastDownloadMixin,
    RoundRobin,
    build_location,
    parallel_get_file,
)


def run(coro):
    # asyncio.run would unset the global loop other tests rely on
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


class FakeSession:
    """Serves a file whose every byte is the offset's chunk index."""

    def __init__(self, total_size: int, name: str = "s"):
        self.total_size = total_size
        self.name = name
        self.offsets = []

    async def invoke(self, query, **kwargs):
        self.offsets.append(query.offset)
        # a late first chunk proves the caller really waits for order
        await asyncio.sleep(0.01 if query.offset == 0 else 0)
        remaining = max(self.total_size - query.offset, 0)
        size = min(query.limit, remaining)
        index = query.offset // CHUNK_SIZE
        return raw.types.upload.File(
            type=raw.types.storage.FileUnknown(),
            mtime=0,
            bytes=bytes([index % 256]) * size,
        )


async def collect(gen):
    return [chunk async for chunk in gen]


class RoundRobinTestCase(unittest.TestCase):
    def test_cycles_through_every_item(self):
        pick = RoundRobin(["a", "b", "c"])
        self.assertEqual([pick() for _ in range(7)], list("abcabca"))

    def test_a_single_item_is_always_returned(self):
        pick = RoundRobin(["only"])
        self.assertEqual([pick() for _ in range(3)], ["only"] * 3)


class ParallelGetFileTestCase(unittest.TestCase):
    def test_chunks_are_yielded_in_order_despite_parallel_requests(self):
        total = CHUNK_SIZE * 4
        session = FakeSession(total)
        chunks = run(
            collect(
                parallel_get_file(
                    location="loc",
                    file_size=total,
                    pick_session=RoundRobin([session]),
                    chunks_in_flight=4,
                )
            )
        )
        self.assertEqual(b"".join(chunks), b"".join(
            bytes([i % 256]) * CHUNK_SIZE for i in range(4)
        ))

    def test_requests_run_concurrently(self):
        total = CHUNK_SIZE * 4
        session = FakeSession(total)
        run(
            collect(
                parallel_get_file(
                    location="loc",
                    file_size=total,
                    pick_session=RoundRobin([session]),
                    chunks_in_flight=4,
                )
            )
        )
        # all four requests went out before the slow first one came back
        self.assertEqual(session.offsets[:4], [CHUNK_SIZE * i for i in range(4)])

    def test_chunks_are_spread_over_the_session_pool(self):
        total = CHUNK_SIZE * 4
        first, second = FakeSession(total, "a"), FakeSession(total, "b")
        run(
            collect(
                parallel_get_file(
                    location="loc",
                    file_size=total,
                    pick_session=RoundRobin([first, second]),
                    chunks_in_flight=4,
                )
            )
        )
        self.assertEqual(first.offsets, [0, CHUNK_SIZE * 2])
        self.assertEqual(second.offsets, [CHUNK_SIZE, CHUNK_SIZE * 3])

    def test_a_trailing_partial_chunk_ends_the_file(self):
        total = CHUNK_SIZE * 2 + 123
        session = FakeSession(total)
        chunks = run(
            collect(
                parallel_get_file(
                    location="loc",
                    file_size=total,
                    pick_session=RoundRobin([session]),
                    chunks_in_flight=4,
                )
            )
        )
        self.assertEqual(sum(len(c) for c in chunks), total)
        self.assertEqual(len(chunks), 3)

    def test_no_request_is_sent_past_the_end_of_the_file(self):
        """file_size is known, so over-fetching would just waste FLOOD budget."""
        total = CHUNK_SIZE * 2
        session = FakeSession(total)
        run(
            collect(
                parallel_get_file(
                    location="loc",
                    file_size=total,
                    pick_session=RoundRobin([session]),
                    chunks_in_flight=8,
                )
            )
        )
        self.assertEqual(session.offsets, [0, CHUNK_SIZE])

    def test_progress_reports_cumulative_bytes(self):
        total = CHUNK_SIZE * 3
        session = FakeSession(total)
        seen = []

        async def progress(current, file_total, *args):
            seen.append((current, file_total, args))

        run(
            collect(
                parallel_get_file(
                    location="loc",
                    file_size=total,
                    pick_session=RoundRobin([session]),
                    chunks_in_flight=3,
                    progress=progress,
                    progress_args=("tag",),
                )
            )
        )
        self.assertEqual(
            seen,
            [
                (CHUNK_SIZE, total, ("tag",)),
                (CHUNK_SIZE * 2, total, ("tag",)),
                (total, total, ("tag",)),
            ],
        )

    def test_a_failing_chunk_cancels_the_outstanding_requests(self):
        class BoomSession(FakeSession):
            async def invoke(self, query, **kwargs):
                if query.offset == 0:
                    await asyncio.sleep(0.01)
                    raise ValueError("boom")
                return await super().invoke(query, **kwargs)

        total = CHUNK_SIZE * 4
        session = BoomSession(total)
        with self.assertRaises(ValueError):
            run(
                collect(
                    parallel_get_file(
                        location="loc",
                        file_size=total,
                        pick_session=RoundRobin([session]),
                        chunks_in_flight=4,
                    )
                )
            )


class FakeFileId:
    def __init__(self, dc_id=2):
        from pyrogram.file_id import FileType

        self.dc_id = dc_id
        self.file_type = FileType.DOCUMENT
        self.media_id = 11
        self.access_hash = 22
        self.file_reference = b"ref"
        self.thumbnail_size = ""


class SequentialBase:
    """Stands in for pyrogram.Client.get_file."""

    def __init__(self):
        self.sequential_calls = 0

    async def get_file(self, *args, **kwargs):
        self.sequential_calls += 1
        yield b"sequential"


class FastClient(FastDownloadMixin, SequentialBase):
    pass


class BuildLocationTestCase(unittest.TestCase):
    def test_a_document_becomes_an_input_document_location(self):
        location = build_location(FakeFileId())
        self.assertIsInstance(location, raw.types.InputDocumentFileLocation)
        self.assertEqual(location.id, 11)
        self.assertEqual(location.access_hash, 22)
        self.assertEqual(location.file_reference, b"ref")


class FastDownloadMixinTestCase(unittest.TestCase):
    def _client(self, **attrs):
        client = FastClient()
        for key, value in attrs.items():
            setattr(client, key, value)
        return client

    def test_disabled_client_uses_pyrograms_sequential_download(self):
        client = self._client(fast_download=False)
        chunks = run(collect(client.get_file(FakeFileId(), file_size=CHUNK_SIZE)))
        self.assertEqual(chunks, [b"sequential"])
        self.assertEqual(client.sequential_calls, 1)

    def test_one_connection_and_one_chunk_is_also_sequential(self):
        """Nothing to gain, so do not take the new code path at all."""
        client = self._client(
            fast_download=True, fast_download_connections=1, fast_download_chunks=1
        )
        chunks = run(collect(client.get_file(FakeFileId(), file_size=CHUNK_SIZE)))
        self.assertEqual(chunks, [b"sequential"])
        self.assertEqual(client.sequential_calls, 1)

    def test_enabled_client_downloads_in_parallel(self):
        total = CHUNK_SIZE * 4
        session = FakeSession(total)
        client = self._client(
            fast_download=True, fast_download_connections=2, fast_download_chunks=4
        )

        async def fake_pool(_client, _dc_id, _size):
            return [session]

        with mock.patch.object(fast_download, "get_session_pool", fake_pool):
            chunks = run(collect(client.get_file(FakeFileId(), file_size=total)))

        self.assertEqual(sum(len(c) for c in chunks), total)
        self.assertEqual(client.sequential_calls, 0)

    def test_cdn_files_fall_back_to_the_sequential_path(self):
        """A CDN redirect cannot be served from our pool."""

        class CdnSession:
            async def invoke(self, query, **kwargs):
                return raw.types.upload.FileCdnRedirect(
                    dc_id=5,
                    file_token=b"t",
                    encryption_key=b"k",
                    encryption_iv=b"i",
                    file_hashes=[],
                )

        client = self._client(
            fast_download=True, fast_download_connections=2, fast_download_chunks=4
        )

        async def fake_pool(_client, _dc_id, _size):
            return [CdnSession()]

        with mock.patch.object(fast_download, "get_session_pool", fake_pool):
            chunks = run(collect(client.get_file(FakeFileId(), file_size=CHUNK_SIZE)))

        self.assertEqual(chunks, [b"sequential"])
        self.assertEqual(client.sequential_calls, 1)


if __name__ == "__main__":
    unittest.main()
