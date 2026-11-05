"""Unittest module for media downloader."""
import asyncio
import os
import platform
import queue
import shutil
import sys
import tempfile
import unittest
from types import SimpleNamespace
from datetime import datetime
from typing import List, Union

import mock
import pyrogram

import media_downloader
from media_downloader import (
    _can_download,
    _check_config,
    _get_media_meta,
    _is_exist,
    app,
    download_all_chat,
    download_media,
    download_task,
    main,
    save_msg_to_file,
    worker,
)
from module.app import Application, ChatDownloadConfig, DownloadStatus, TaskNode
from module.cloud_drive import CloudDriveConfig
from module.media_index import MediaIndex
from module.pyrogram_extension import (
    get_extension,
    record_download_status,
    reset_download_cache,
)
from module.resume import marker_path, write_marker

from .test_common import (
    Chat,
    Date,
    MockAudio,
    MockDocument,
    MockMessage,
    MockPhoto,
    MockVideo,
    MockVideoNote,
    MockVoice,
    get_extension,
    platform_generic_path,
)

MOCK_DIR: str = "/root/project"
if platform.system() == "Windows":
    MOCK_DIR = "\\root\\project"
MOCK_CONF = {
    "api_id": 123,
    "api_hash": "hasw5Tgawsuj67",
    "chat": [{"chat_id": 8654123, "last_read_message_id": 0, "ids_to_retry": [1, 2]}],
    "media_types": ["audio", "voice", "document", "photo", "video", "video_note"],
    "file_formats": {"audio": ["all"], "voice": ["all"], "video": ["all"]},
    "save_path": MOCK_DIR,
    "file_name_prefix": ["message_id", "caption", "file_name"],
}

event_str = "asyncio.AbstractEventLoop.run_forever"
if sys.version_info > (3, 8):
    event_str = "asyncio.ProactorEventLoop.run_forever"


def os_remove(_: str):
    pass


def is_exist(file: str):
    if os.path.basename(file).find("313 - sucess_exist_down.mp4") != -1:
        return True
    elif os.path.basename(file).find("422 - exception.mov") != -1:
        raise Exception
    return False


def os_get_file_size(file: str) -> int:
    if os.path.basename(file).find("311 - failed_down.mp4") != -1:
        return 0
    elif os.path.basename(file).find("312 - sucess_down.mp4") != -1:
        return 1024
    elif os.path.basename(file).find("313 - sucess_exist_down.mp4") != -1:
        return 1024
    return 0


def rest_app(conf: dict):
    config_test = os.path.join(os.path.abspath("."), "config_test.yaml")
    data_test = os.path.join(os.path.abspath("."), "data_test.yaml")
    if os.path.exists(config_test):
        os.remove(config_test)
    if os.path.exists(data_test):
        os.remove(data_test)
    app.total_download_task = 0
    app.is_running = True
    app.chat_download_config: dict = {}
    # app.already_download_ids_set = set()
    app.save_path = os.path.abspath(".")
    app.api_id: str = ""
    app.api_hash: str = ""
    app.media_types: List[str] = []
    app.file_formats: dict = {}
    app.proxy: dict = {}
    app.restart_program = False
    app.config: dict = {}
    app.app_data: dict = {}
    app.file_path_prefix: List[str] = ["chat_title", "media_datetime"]
    app.file_name_prefix: List[str] = ["message_id", "file_name"]
    app.file_name_prefix_split: str = " - "
    app.log_file_path = os.path.join(os.path.abspath("."), "log")
    app.cloud_drive_config = CloudDriveConfig()
    app.hide_file_name = False
    app.caption_name_dict: dict = {}
    app.max_concurrent_transmissions: int = 1
    app.web_host: str = "localhost"
    app.web_port: int = 5000
    app.config_file = "config_test.yaml"
    app.app_data_file = "data_test.yaml"
    app.config = conf
    app.assign_config(conf)
    app.assign_app_data(conf)
    # in memory, so tests never write media_index.json
    media_downloader._media_index = MediaIndex(None, 1024 * 1024)


def mock_manage_duplicate_file(file_path: str) -> str:
    return file_path


def raise_keyboard_interrupt():
    raise KeyboardInterrupt


async def new_upload_telegram_chat(
    client: pyrogram.Client,
    upload_user: pyrogram.Client,
    app: Application,
    node: TaskNode,
    message: pyrogram.types.Message,
    download_status: DownloadStatus,
    file_name: str = None,
):
    pass


def raise_exception():
    raise Exception


def load_config():
    raise ValueError("error load config")


class MyQueue:
    def __init__(self, queue_list_obj):
        self._queue = queue.Queue()
        for item in queue_list_obj:
            self._queue.put(item)

    async def get(self):
        if self._queue.empty():
            raise Exception
        return self._queue.get()


class MockEventLoop:
    def __init__(self):
        pass

    def run_until_complete(self, *args, **kwargs):
        return {"api_id": 1, "api_hash": "asdf", "ids_to_retry": [1, 2, 3]}


class MockAsync:
    def __init__(self):
        pass

    def get_event_loop(self):
        return MockEventLoop()


async def async_get_media_meta(chat_id, message, message_media, _type):
    result = await _get_media_meta(chat_id, message, message_media, _type)
    return result


async def async_download_media(
    client, message, media_types, file_formats, chat_id=-123
):
    node = TaskNode(chat_id=chat_id)
    return await download_media(client, message, media_types, file_formats, node)


def mock_move_to_download_path(temp_download_path: str, download_path: str):
    pass


def mock_check_download_finish(media_size: int, download_path: str, ui_file_name: str):
    pass


async def new_fetch_message(client: pyrogram.Client, message: pyrogram.types.Message):
    return message


async def get_chat_history(client, *args, **kwargs):
    items = [
        MockMessage(
            id=1213,
            media=True,
            voice=MockVoice(
                mime_type="audio/ogg",
                date=datetime(2019, 7, 25, 14, 53, 50),
            ),
        ),
        MockMessage(
            id=1214,
            media=False,
            text="test message 1",
        ),
        MockMessage(
            id=1215,
            media=False,
            text="test message 2",
        ),
        MockMessage(
            id=1216,
            media=False,
            text="test message 3",
        ),
    ]
    for item in items:
        yield item


class MockClient:
    def __init__(self, *args, **kwargs):
        pass

    def __aiter__(self):
        return self

    async def start(self):
        pass

    async def stop(self):
        pass

    async def get_messages(self, *args, **kwargs):
        if kwargs["message_ids"] == 7:
            return MockMessage(
                id=7,
                media=True,
                chat_id=123456,
                chat_title="123456",
                date=datetime.now(),
                video=MockVideo(
                    file_name="sample_video.mov",
                    mime_type="video/mov",
                ),
            )
        elif kwargs["message_ids"] == 8:
            return MockMessage(
                id=8,
                media=True,
                chat_id=234567,
                chat_title="234567",
                date=datetime.now(),
                video=MockVideo(
                    file_name="sample_video.mov",
                    mime_type="video/mov",
                ),
            )
        elif kwargs["message_ids"] == [1, 2]:
            return [
                MockMessage(
                    id=1,
                    media=True,
                    chat_id=234568,
                    chat_title="234568",
                    date=datetime.now(),
                    video=MockVideo(
                        file_name="sample_video.mov",
                        mime_type="video/mov",
                    ),
                ),
                MockMessage(
                    id=2,
                    media=True,
                    chat_id=234568,
                    chat_title="234568",
                    date=datetime.now(),
                    video=MockVideo(
                        file_name="sample_video2.mov",
                        mime_type="video/mov",
                    ),
                ),
            ]
        elif kwargs["message_ids"] == 313:
            return MockMessage(
                id=313,
                media=True,
                video=MockVideo(
                    file_name="sucess_exist_down.mp4",
                    mime_type="video/mp4",
                    file_size=1024,
                ),
            )
        elif kwargs["message_ids"] == 312:
            return MockMessage(
                id=312,
                media=True,
                video=MockVideo(
                    file_name="sucess_down.mp4",
                    mime_type="video/mp4",
                    file_size=1024,
                ),
            )
        elif kwargs["message_ids"] == 311:
            return MockMessage(
                id=311,
                media=True,
                video=MockVideo(
                    file_name="failed_down.mp4",
                    mime_type="video/mp4",
                    file_size=1024,
                ),
            )
        return []

    async def download_media(self, *args, **kwargs):
        mock_message = args[0]
        if mock_message.id in [7, 8]:
            raise pyrogram.errors.exceptions.bad_request_400.BadRequest
        elif mock_message.id == 9:
            raise pyrogram.errors.exceptions.unauthorized_401.Unauthorized
        elif mock_message.id == 11:
            raise TypeError
        elif mock_message.id == 420:
            raise pyrogram.errors.exceptions.flood_420.FloodWait(value=420)
        elif mock_message.id == 421:
            raise Exception
        return kwargs["file_name"]

    async def stream_media(self, *args, **kwargs):
        mock_message = args[0]
        if mock_message.id in [7, 8]:
            raise pyrogram.errors.exceptions.bad_request_400.BadRequest
        elif mock_message.id == 9:
            raise pyrogram.errors.exceptions.unauthorized_401.Unauthorized
        elif mock_message.id == 11:
            raise TypeError
        elif mock_message.id == 420:
            raise pyrogram.errors.exceptions.flood_420.FloodWait(value=420)
        elif mock_message.id == 421:
            raise Exception
        # a mocked download yields no bytes, so no temp file is touched
        for chunk in ():
            yield chunk

    async def edit_message_text(self, *args, **kwargs):
        return True


@mock.patch("media_downloader.get_extension", new=get_extension)
@mock.patch("module.pyrogram_extension.get_extension", new=get_extension)
@mock.patch("media_downloader.fetch_message", new=new_fetch_message)
@mock.patch("media_downloader.get_chat_history_v2", new=get_chat_history)
@mock.patch("media_downloader.RETRY_TIME_OUT", new=0)
class MediaDownloaderTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.loop = asyncio.get_event_loop()
        rest_app(MOCK_CONF)

    # @mock.patch("media_downloader.app.save_path", new=MOCK_DIR)
    def test_get_media_meta(self):
        rest_app(MOCK_CONF)
        app.save_path = MOCK_DIR
        # Test Voice notes
        message = MockMessage(
            id=1,
            media=True,
            chat_title="test1",
            date=datetime(2019, 7, 25, 14, 53, 50),
            voice=MockVoice(
                mime_type="audio/ogg",
                date=datetime(2019, 7, 25, 14, 53, 50),
            ),
        )
        result = self.loop.run_until_complete(
            async_get_media_meta(-123, message, message.voice, "voice")
        )

        self.assertEqual(
            (
                platform_generic_path(
                    "/root/project/test1/2019_07/1 - voice_2019-07-25T14_53_50.ogg"
                ),
                platform_generic_path(
                    os.path.join(
                        app.temp_save_path, "test1/1 - voice_2019-07-25T14_53_50.ogg"
                    )
                ),
                "ogg",
            ),
            result,
        )

        # Test photos
        message = MockMessage(
            id=2,
            media=True,
            date=datetime(2019, 8, 5, 14, 35, 12),
            chat_title="test2",
            photo=MockPhoto(
                date=datetime(2019, 8, 5, 14, 35, 12), file_unique_id="ADAVKJYIFV"
            ),
        )
        result = self.loop.run_until_complete(
            async_get_media_meta(-123, message, message.photo, "photo")
        )
        self.assertEqual(
            (
                platform_generic_path("/root/project/test2/2019_08/2 - ADAVKJYIFV.jpg"),
                platform_generic_path(
                    os.path.join(app.temp_save_path, "test2/2 - ADAVKJYIFV.jpg")
                ),
                None,
            ),
            result,
        )

        message = MockMessage(
            id=2,
            media=True,
            date=datetime(2019, 8, 5, 14, 35, 12),
            chat_title="test2",
            media_group_id="AAA213213",
            caption="#home #book",
            photo=MockPhoto(
                date=datetime(2019, 8, 5, 14, 35, 12), file_unique_id="ADAVKJYIFV"
            ),
        )
        result = self.loop.run_until_complete(
            async_get_media_meta(-123, message, message.photo, "photo")
        )
        self.assertEqual(
            (
                platform_generic_path(
                    "/root/project/test2/2019_08/2 - #home #book - ADAVKJYIFV.jpg"
                ),
                platform_generic_path(
                    os.path.join(
                        app.temp_save_path, "test2/2 - #home #book - ADAVKJYIFV.jpg"
                    )
                ),
                None,
            ),
            result,
        )

        # Test Documents
        message = MockMessage(
            id=3,
            media=True,
            chat_title="test2",
            document=MockDocument(
                file_name="sample_document.pdf",
                mime_type="application/pdf",
            ),
        )
        result = self.loop.run_until_complete(
            async_get_media_meta(-123, message, message.document, "document")
        )
        self.assertEqual(
            (
                platform_generic_path("/root/project/test2/0/3 - sample_document.pdf"),
                platform_generic_path(
                    os.path.join(app.temp_save_path, "test2/3 - sample_document.pdf")
                ),
                "pdf",
            ),
            result,
        )

        before_file_name_prefix_split = app.file_name_prefix_split
        app.file_name_prefix_split = "-"

        message = MockMessage(
            id=3,
            media=True,
            chat_title="test2",
            media_group_id="BBB213213",
            caption="#work",
            document=MockDocument(
                file_name="sample_document.pdf",
                mime_type="application/pdf",
            ),
        )
        result = self.loop.run_until_complete(
            async_get_media_meta(-123, message, message.document, "document")
        )
        self.assertEqual(
            (
                platform_generic_path(
                    "/root/project/test2/0/3-#work-sample_document.pdf"
                ),
                platform_generic_path(
                    os.path.join(
                        app.temp_save_path, "test2/3-#work-sample_document.pdf"
                    )
                ),
                "pdf",
            ),
            result,
        )

        app.file_name_prefix_split = before_file_name_prefix_split
        # Test audio
        message = MockMessage(
            id=4,
            media=True,
            date=datetime(2021, 8, 5, 14, 35, 12),
            chat_title="test2",
            audio=MockAudio(
                file_name="sample_audio.mp3",
                mime_type="audio/mp3",
            ),
        )
        result = self.loop.run_until_complete(
            async_get_media_meta(-123, message, message.audio, "audio")
        )
        self.assertEqual(
            (
                platform_generic_path(
                    "/root/project/test2/2021_08/4 - sample_audio.mp3"
                ),
                platform_generic_path(
                    os.path.join(app.temp_save_path, "test2/4 - sample_audio.mp3")
                ),
                "mp3",
            ),
            result,
        )

        # Test Video 1
        message = MockMessage(
            id=5,
            media=True,
            date=datetime(2022, 8, 5, 14, 35, 12),
            chat_title="test2",
            video=MockVideo(
                mime_type="video/mp4",
            ),
        )
        result = self.loop.run_until_complete(
            async_get_media_meta(-123, message, message.video, "video")
        )
        self.assertEqual(
            (
                platform_generic_path("/root/project/test2/2022_08/5.mp4"),
                platform_generic_path(os.path.join(app.temp_save_path, "test2/5.mp4")),
                "mp4",
            ),
            result,
        )

        # Test Video 2
        message = MockMessage(
            id=5,
            media=True,
            date=datetime(2022, 8, 5, 14, 35, 12),
            chat_title="test2",
            video=MockVideo(
                file_name="test.mp4",
                mime_type="video/mp4",
            ),
        )
        result = self.loop.run_until_complete(
            async_get_media_meta(-123, message, message.video, "video")
        )
        self.assertEqual(
            (
                platform_generic_path("/root/project/test2/2022_08/5 - test.mp4"),
                platform_generic_path(
                    os.path.join(app.temp_save_path, "test2/5 - test.mp4")
                ),
                "mp4",
            ),
            result,
        )

        # Test Video 3: not exist chat_title
        message = MockMessage(
            id=5,
            media=True,
            dis_chat=True,
            date=datetime(2022, 8, 5, 14, 35, 12),
            video=MockVideo(
                file_name="test.mp4",
                mime_type="video/mp4",
            ),
        )
        result = self.loop.run_until_complete(
            async_get_media_meta(-123, message, message.video, "video")
        )

        self.assertEqual(
            (
                platform_generic_path("/root/project/-123/2022_08/5 - test.mp4"),
                platform_generic_path(
                    os.path.join(app.temp_save_path, "-123/5 - test.mp4")
                ),
                "mp4",
            ),
            result,
        )

        # Test VideoNote
        message = MockMessage(
            id=6,
            media=True,
            date=datetime(2019, 7, 25, 14, 53, 50),
            chat_title="test2",
            video_note=MockVideoNote(
                mime_type="video/mp4",
                date=datetime(2019, 7, 25, 14, 53, 50),
            ),
        )
        result = self.loop.run_until_complete(
            async_get_media_meta(-123, message, message.video_note, "video_note")
        )
        self.assertEqual(
            (
                platform_generic_path(
                    "/root/project/test2/2019_07/6 - video_note_2019-07-25T14_53_50.mp4"
                ),
                platform_generic_path(
                    os.path.join(
                        app.temp_save_path,
                        "test2/6 - video_note_2019-07-25T14_53_50.mp4",
                    )
                ),
                "mp4",
            ),
            result,
        )

    @mock.patch("media_downloader.app.save_path", new=MOCK_DIR)
    @mock.patch("media_downloader.asyncio.sleep", return_value=None)
    @mock.patch("media_downloader.logger")
    @mock.patch("media_downloader._is_exist", new=is_exist)
    @mock.patch(
        "media_downloader._move_to_download_path", new=mock_move_to_download_path
    )
    @mock.patch(
        "media_downloader._check_download_finish", new=mock_check_download_finish
    )
    def test_download_media_counts_the_transfer_as_in_flight(
        self, mock_logger, patch_sleep
    ):
        """The watchdog must see a transfer that has not produced a byte yet."""
        from module import download_stat

        reset_download_cache()
        rest_app(MOCK_CONF)
        download_stat.reset_download_stat()
        observed = []

        class ObservingClient(MockClient):
            async def stream_media(self, *args, **kwargs):
                observed.append(download_stat.has_active_download())
                async for chunk in super().stream_media(*args, **kwargs):
                    yield chunk

        message = MockMessage(
            id=5,
            media=True,
            video=MockVideo(
                file_name="sample_video.mp4",
                mime_type="video/mp4",
            ),
        )
        self.loop.run_until_complete(
            async_download_media(
                ObservingClient(), message, ["video", "photo"], {"video": ["mp4"]}, -123
            )
        )
        self.assertEqual(observed, [True])
        self.assertFalse(download_stat.has_active_download())

    @mock.patch("media_downloader.asyncio.sleep", return_value=None)
    @mock.patch("media_downloader.logger")
    @mock.patch("media_downloader._is_exist", new=is_exist)
    @mock.patch(
        "media_downloader._move_to_download_path", new=mock_move_to_download_path
    )
    @mock.patch(
        "media_downloader._check_download_finish", new=mock_check_download_finish
    )
    def test_download_media(self, mock_logger, patch_sleep):
        reset_download_cache()
        rest_app(MOCK_CONF)
        client = MockClient()
        app.hide_file_name = True
        message = MockMessage(
            id=5,
            media=True,
            video=MockVideo(
                file_name="sample_video.mp4",
                mime_type="video/mp4",
            ),
        )
        result = self.loop.run_until_complete(
            async_download_media(
                client, message, ["video", "photo"], {"video": ["mp4"]}, -123
            )
        )
        self.assertEqual(
            (
                DownloadStatus.SuccessDownload,
                platform_generic_path("/root/project/-123/0/5 - sample_video.mp4"),
            ),
            result,
        )

        message = MockMessage(
            id=6,
            media=True,
            video=MockVideo(
                file_name="sample_video.mov",
                mime_type="video/mov",
            ),
        )
        result = self.loop.run_until_complete(
            async_download_media(
                client, message, ["video", "photo"], {"video": ["all"]}
            )
        )
        self.assertEqual(
            (
                DownloadStatus.SuccessDownload,
                platform_generic_path("/root/project/-123/0/6 - sample_video.mov"),
            ),
            result,
        )

        # Test re-fetch message success
        message = MockMessage(
            id=7,
            media=True,
            video=MockVideo(
                file_name="sample_video.mov",
                mime_type="video/mov",
            ),
        )
        result = self.loop.run_until_complete(
            async_download_media(
                client, message, ["video", "photo"], {"video": ["all"]}
            )
        )
        self.assertEqual((DownloadStatus.FailedDownload, None), result)
        mock_logger.warning.assert_called_with(
            "Message[7]: file reference expired, refetching..."
        )

        # Test re-fetch message failure
        message = MockMessage(
            id=8,
            media=True,
            video=MockVideo(
                file_name="sample_video.mov",
                mime_type="video/mov",
            ),
        )
        result = self.loop.run_until_complete(
            async_download_media(
                client, message, ["video", "photo"], {"video": ["all"]}
            )
        )
        self.assertEqual((DownloadStatus.FailedDownload, None), result)
        mock_logger.error.assert_called_with(
            "Message[8]: file reference expired for 3 retries, download skipped."
        )

        # Test other exception
        message = MockMessage(
            id=9,
            media=True,
            video=MockVideo(
                file_name="sample_video.mov",
                mime_type="video/mov",
            ),
        )
        result = self.loop.run_until_complete(
            async_download_media(
                client, message, ["video", "photo"], {"video": ["all"]}
            )
        )
        self.assertEqual((DownloadStatus.FailedDownload, None), result)

        # Check no media
        message = MockMessage(
            id=10,
            media=None,
        )
        result = self.loop.run_until_complete(
            async_download_media(
                client, message, ["video", "photo"], {"video": ["all"]}
            )
        )
        self.assertEqual((DownloadStatus.SkipDownload, None), result)

        # Test timeout
        message = MockMessage(
            id=11,
            media=True,
            video=MockVideo(
                file_name="sample_video.mov",
                mime_type="video/mov",
            ),
        )
        result = self.loop.run_until_complete(
            async_download_media(
                client, message, ["video", "photo"], {"video": ["all"]}
            )
        )
        self.assertEqual((DownloadStatus.FailedDownload, None), result)
        mock_logger.error.assert_called_with(
            "Message[11]: Timing out after 3 reties, download skipped."
        )

        # Test file name with out suffix
        message = MockMessage(
            id=12,
            media=True,
            video=MockVideo(
                file_name="sample_video",
                mime_type="video/mp4",
            ),
        )
        result = self.loop.run_until_complete(
            async_download_media(
                client, message, ["video", "photo"], {"video": ["all"]}
            )
        )
        self.assertEqual(
            (
                DownloadStatus.SuccessDownload,
                platform_generic_path("/root/project/-123/0/12 - sample_video.mp4"),
            ),
            result,
        )

        # Test FloodWait 420
        message = MockMessage(
            id=420,
            media=True,
            video=MockVideo(
                file_name="sample_video.mov",
                mime_type="video/mov",
            ),
        )
        result = self.loop.run_until_complete(
            async_download_media(
                client, message, ["video", "photo"], {"video": ["all"]}
            )
        )
        self.assertEqual((DownloadStatus.FailedDownload, None), result)
        mock_logger.warning.assert_called_with("Message[{}]: FlowWait {}", 420, 420)

        # Test other Exception
        message = MockMessage(
            id=421,
            media=True,
            video=MockVideo(
                file_name="sample_video.mov",
                mime_type="video/mov",
            ),
        )
        result = self.loop.run_until_complete(
            async_download_media(
                client, message, ["video", "photo"], {"video": ["all"]}
            )
        )
        self.assertEqual((DownloadStatus.FailedDownload, None), result)

        # Test other Exception
        message = MockMessage(
            id=422,
            media=True,
            video=MockVideo(
                file_name="422 - exception.mov",
                mime_type="video/mov",
            ),
        )
        result = self.loop.run_until_complete(
            async_download_media(
                client, message, ["video", "photo"], {"video": ["all"]}
            )
        )
        self.assertEqual((DownloadStatus.FailedDownload, None), result)

    @mock.patch("media_downloader.HookClient", new=MockClient)
    @mock.patch("media_downloader.asyncio.Queue.put")
    def test_download_task(self, moc_put):
        rest_app(MOCK_CONF)
        client = MockClient()
        app.chat_download_config[8654123].download_filter = "id != 1213"
        self.loop.run_until_complete(download_all_chat(client))
        moc_put.assert_called()

    def test_can_download(self):
        file_formats = {
            "audio": ["mp3"],
            "video": ["mp4"],
            "document": ["all"],
        }
        result = _can_download("audio", file_formats, "mp3")
        self.assertEqual(result, True)

        result1 = _can_download("audio", file_formats, "ogg")
        self.assertEqual(result1, False)

        result2 = _can_download("document", file_formats, "pdf")
        self.assertEqual(result2, True)

        result3 = _can_download("document", file_formats, "epub")
        self.assertEqual(result3, True)

    def test_is_exist(self):
        this_dir = os.path.dirname(os.path.abspath(__file__))
        result = _is_exist(os.path.join(this_dir, "__init__.py"))
        self.assertEqual(result, True)

        result1 = _is_exist(os.path.join(this_dir, "init.py"))
        self.assertEqual(result1, False)

        result2 = _is_exist(this_dir)
        self.assertEqual(result2, False)

    @mock.patch("media_downloader.os.makedirs")
    @mock.patch("builtins.open", new_callable=mock.mock_open)
    def test_save_msg_to_file(self, mock_open, mock_makedirs):
        rest_app(MOCK_CONF)
        app.enable_download_txt = True
        app.temp_save_path = "/tmp"
        app.date_format = "%Y_%m"

        message = MockMessage(
            id=123,
            dis_chat=True,
            chat=Chat(chat_id=456, chat_title="Test Chat"),
            date=datetime(2023, 5, 15, 10, 30, 0),
            text="This is a test message",
        )

        expected_file_path = platform_generic_path(
            "/root/project/Test Chat/2023_05/123.txt"
        )

        result = self.loop.run_until_complete(save_msg_to_file(app, 456, message))

        self.assertEqual(result, (DownloadStatus.SuccessDownload, expected_file_path))
        mock_makedirs.assert_called_once_with(
            os.path.dirname(expected_file_path), exist_ok=True
        )
        mock_open.assert_called_once_with(expected_file_path, "w", encoding="utf-8")
        mock_open().write.assert_called_once_with("This is a test message")

    @mock.patch("media_downloader.RETRY_TIME_OUT", new=0)
    @mock.patch("media_downloader.os.path.getsize", new=os_get_file_size)
    @mock.patch("media_downloader.os.remove", new=os_remove)
    @mock.patch("media_downloader._is_exist", new=is_exist)
    @mock.patch(
        "media_downloader._move_to_download_path", new=mock_move_to_download_path
    )
    def test_issues_311(self):
        # see https://github.com/Dineshkarthik/telegram_media_downloader/issues/311
        rest_app(MOCK_CONF)

        client = MockClient()
        # 1. test `TimeOutError`
        message = MockMessage(
            id=311,
            media=True,
            video=MockVideo(
                file_name="failed_down.mp4",
                mime_type="video/mp4",
                file_size=1024,
            ),
        )

        media_size = getattr(message.video, "file_size")
        self.assertEqual(media_size, 1024)

        res = self.loop.run_until_complete(
            async_download_media(
                client, message, ["video", "photo"], {"video": ["mp4"]}
            )
        )
        self.assertEqual(res, (DownloadStatus.FailedDownload, None))

        # 2. test sucess download
        rest_app(MOCK_CONF)
        message = MockMessage(
            id=312,
            media=True,
            video=MockVideo(
                file_name="sucess_down.mp4",
                mime_type="video/mp4",
                file_size=1024,
            ),
        )

        res = self.loop.run_until_complete(
            async_download_media(
                client, message, ["video", "photo"], {"video": ["mp4"]}
            )
        )

        self.assertEqual(
            res,
            (
                DownloadStatus.SuccessDownload,
                platform_generic_path("/root/project/-123/0/312 - sucess_down.mp4"),
            ),
        )

        rest_app(MOCK_CONF)
        # 3. test already download
        message = MockMessage(
            id=313,
            media=True,
            video=MockVideo(
                file_name="sucess_exist_down.mp4",
                mime_type="video/mp4",
                file_size=1024,
            ),
        )

        res = self.loop.run_until_complete(
            async_download_media(
                client, message, ["video", "photo"], {"video": ["mp4"]}
            )
        )

        self.assertEqual(res, (DownloadStatus.SkipDownload, None))

    @mock.patch("media_downloader.HookClient", new=MockClient)
    @mock.patch("media_downloader.RETRY_TIME_OUT", new=1)
    @mock.patch("media_downloader.logger")
    def test_main_with_bot(self, mock_logger):
        rest_app(MOCK_CONF)

        main()

        mock_logger.success.assert_called_with(
            "Updated last read message_id to config file,total download 0, total upload file 0"
        )

    @mock.patch("media_downloader.app.pre_run", new=raise_keyboard_interrupt)
    @mock.patch("media_downloader.HookClient", new=MockClient)
    @mock.patch("media_downloader.RETRY_TIME_OUT", new=1)
    @mock.patch("media_downloader.logger")
    def test_keyboard_interrupt(self, mock_logger):
        rest_app(MOCK_CONF)

        main()

        mock_logger.info.assert_any_call("KeyboardInterrupt")
        mock_logger.success.assert_called_with(
            "Updated last read message_id to config file,total download 0, total upload file 0"
        )

    @mock.patch("media_downloader.app.pre_run", new=raise_exception)
    @mock.patch("media_downloader.HookClient", new=MockClient)
    @mock.patch("media_downloader.RETRY_TIME_OUT", new=1)
    @mock.patch("media_downloader.logger")
    def test_other_exception(self, mock_logger):
        rest_app(MOCK_CONF)

        main()

        mock_logger.success.assert_called_with(
            "Updated last read message_id to config file,total download 0, total upload file 0"
        )

    @mock.patch("media_downloader._load_config", new=load_config)
    @mock.patch("media_downloader.logger")
    def test_check_config(self, mock_logger):
        _check_config()
        mock_logger.exception.assert_called_with("load config error: error load config")

    def test_check_config_suc(self):
        app.update_config()
        self.assertEqual(_check_config(), True)

    @mock.patch("media_downloader.logger")
    def test_check_config_requires_credentials(self, mock_logger):
        def load_without_credentials():
            app.api_id = ""
            app.api_hash = ""

        with mock.patch("media_downloader._load_config", new=load_without_credentials):
            self.assertFalse(_check_config())
        mock_logger.error.assert_called_with(
            "api_id and api_hash are required in config.yaml"
        )
        rest_app(MOCK_CONF)

    # @mock.patch(
    #     "media_downloader.queue",
    #     new=MyQueue(
    #         [
    #             (
    #                 MockMessage(
    #                     id=312,
    #                     media=True,
    #                     chat_id=8654123,
    #                     chat_title="8654123",
    #                     video=MockVideo(
    #                         file_name="sucess_down.mp4",
    #                         mime_type="video/mp4",
    #                         file_size=1024,
    #                     ),
    #                 ),
    #                 TaskNode(chat_id=8654123, upload_telegram_chat_id=123456),
    #             ),
    #             (
    #                 MockMessage(
    #                     id=333,
    #                     media=True,
    #                     chat_id=8654123,
    #                     chat_title="8654123",
    #                     text="123",
    #                 ),
    #                 TaskNode(chat_id=8654123, upload_telegram_chat_id=123456),
    #             ),
    #         ]
    #     ),
    # )
    # @mock.patch("media_downloader.app.set_download_id", new=new_set_download_id)
    # @mock.patch("media_downloader.upload_telegram_chat", new=new_upload_telegram_chat)
    # @mock.patch("media_downloader.os.remove")
    # @mock.patch(
    #     "media_downloader._move_to_download_path", new=mock_move_to_download_path
    # )
    # @mock.patch("media_downloader.os.path.getsize", new=os_get_file_size)
    # def test_upload_telegram_chat(self, mock_remove):
    #     rest_app(MOCK_CONF)
    #     client = MockClient()
    #     app.chat_download_config[8654123].last_read_message_id = 0
    #     self.loop.run_until_complete(worker(client))
    #     mock_remove.assert_called_with(
    #         platform_generic_path("/root/project/8654123/0/312 - sucess_down.mp4")
    #     )

    @classmethod
    def tearDownClass(cls):
        # cls.loop is app.loop (asyncio.get_event_loop() returns the loop
        # Application.__init__ created and installed as the default loop).
        # Later test classes in this module reuse app.loop across a whole
        # start/stop lifecycle, so it must stay open here.
        pass

    def test_download_media_skips_files_over_size_limit(self):
        rest_app(MOCK_CONF)
        app.max_file_size_mb = 1
        self.addCleanup(setattr, app, "max_file_size_mb", 0)
        media_downloader._skip_stats.clear()
        message = MockMessage(
            id=900,
            media=True,
            chat_title="test_size",
            date=datetime(2019, 7, 25, 14, 53, 50),
            video=MockVideo(
                file_name="big.mp4",
                mime_type="video/mp4",
                file_size=2 * 1024 * 1024,
            ),
        )
        downloads = []

        class RecordingClient(MockClient):
            async def stream_media(self, *args, **kwargs):
                downloads.append(args[0].id)
                for chunk in ():
                    yield chunk

        res = self.loop.run_until_complete(
            async_download_media(
                RecordingClient(), message, ["video"], {"video": ["all"]}
            )
        )
        self.assertEqual(downloads, [])
        # kept out of SkipDownload so it stays in ids_to_retry for a larger limit
        self.assertEqual(res, (DownloadStatus.FailedDownload, None))
        skips = media_downloader.skip_status()
        self.assertEqual((skips["oversize"], skips["duplicate"]), (1, 0))
        self.assertEqual(skips["chats"][0]["chat"], "test_size")
        self.assertEqual(skips["chats"][0]["oversize_size"], "2.0MB")

    def test_per_chat_size_limit_overrides_global(self):
        rest_app(MOCK_CONF)
        app.max_file_size_mb = 0
        app.chat_download_config[-7] = ChatDownloadConfig()
        app.chat_download_config[-7].max_file_size_mb = 1
        app.chat_download_config[-8] = ChatDownloadConfig()

        def big(msg_id):
            return MockMessage(
                id=msg_id,
                media=True,
                chat_title="test_size",
                date=datetime(2019, 7, 25, 14, 53, 50),
                video=MockVideo(
                    file_name=f"big{msg_id}.mp4",
                    mime_type="video/mp4",
                    file_size=2 * 1024 * 1024,
                ),
            )

        downloads = []

        class CountingClient(MockClient):
            async def stream_media(self, *args, **kwargs):
                downloads.append(1)
                for chunk in ():
                    yield chunk

        limited = self.loop.run_until_complete(
            async_download_media(
                CountingClient(), big(901), ["video"], {"video": ["all"]}, -7
            )
        )
        self.assertEqual(limited, (DownloadStatus.FailedDownload, None))
        self.assertEqual(downloads, [])

        self.loop.run_until_complete(
            async_download_media(
                CountingClient(), big(902), ["video"], {"video": ["all"]}, -8
            )
        )
        # the unlimited chat reaches the download call
        self.assertTrue(downloads)


async def _noop(*_args, **_kwargs):
    return None


async def _sleep_forever(*_args, **_kwargs):
    await asyncio.sleep(3600)


@mock.patch("media_downloader.fetch_message", new=new_fetch_message)
@mock.patch("media_downloader._move_to_download_path", new=mock_move_to_download_path)
@mock.patch("media_downloader._check_download_finish", new=mock_check_download_finish)
class DuplicateMediaTestCase(unittest.TestCase):
    """Within one chat, a file already downloaded is not downloaded again."""

    MB = 1024 * 1024

    def setUp(self):
        reset_download_cache()
        rest_app(MOCK_CONF)
        self.loop = app.loop
        self.downloads: List[str] = []
        downloads = self.downloads

        class RecordingClient(MockClient):
            async def stream_media(self, *args, **kwargs):
                await asyncio.sleep(0)
                downloads.append(args[0].id)
                for chunk in ():
                    yield chunk

        self.client = RecordingClient()

    def tearDown(self):
        rest_app(MOCK_CONF)

    def message(self, msg_id, month, **video):
        video.setdefault("file_size", 50 * self.MB)
        return MockMessage(
            id=msg_id,
            media=True,
            chat_title="dup_test",
            date=datetime(2024, month, 1),
            video=MockVideo(
                file_name=f"clip{msg_id}.mp4", mime_type="video/mp4", **video
            ),
        )

    def download(self, message, chat_id=-123):
        return self.loop.run_until_complete(
            async_download_media(
                self.client, message, ["video"], {"video": ["all"]}, chat_id
            )
        )

    def test_reposted_file_in_a_later_month_is_skipped(self):
        first = self.download(self.message(1, 3, file_unique_id="A"))
        second = self.download(self.message(2, 5, file_unique_id="A"))
        self.assertEqual(first[0], DownloadStatus.SuccessDownload)
        self.assertEqual(second, (DownloadStatus.SkipDownload, None))
        self.assertEqual(len(self.downloads), 1)

    def test_reupload_with_same_size_and_duration_is_skipped(self):
        self.download(self.message(1, 3, file_unique_id="A", duration=600))
        second = self.download(self.message(2, 5, file_unique_id="B", duration=600))
        self.assertEqual(second, (DownloadStatus.SkipDownload, None))

    def test_same_size_different_duration_downloads(self):
        self.download(self.message(1, 3, file_unique_id="A", duration=600))
        second = self.download(self.message(2, 5, file_unique_id="B", duration=601))
        self.assertEqual(second[0], DownloadStatus.SuccessDownload)

    def test_same_file_in_another_chat_downloads(self):
        self.download(self.message(1, 3, file_unique_id="A"), chat_id=-1)
        second = self.download(self.message(2, 5, file_unique_id="A"), chat_id=-2)
        self.assertEqual(second[0], DownloadStatus.SuccessDownload)

    def test_failed_download_is_not_a_duplicate_source(self):
        class FailingClient(MockClient):
            def stream_media(self, *args, **kwargs):
                raise ValueError("boom")

        failed = self.loop.run_until_complete(
            async_download_media(
                FailingClient(),
                self.message(1, 3, file_unique_id="A"),
                ["video"],
                {"video": ["all"]},
            )
        )
        self.assertEqual(failed[0], DownloadStatus.FailedDownload)
        second = self.download(self.message(2, 5, file_unique_id="A"))
        self.assertEqual(second[0], DownloadStatus.SuccessDownload)

    def test_concurrent_copies_download_once(self):
        async def both():
            return await asyncio.gather(
                async_download_media(
                    self.client,
                    self.message(1, 3, file_unique_id="A"),
                    ["video"],
                    {"video": ["all"]},
                ),
                async_download_media(
                    self.client,
                    self.message(2, 5, file_unique_id="A"),
                    ["video"],
                    {"video": ["all"]},
                ),
            )

        results = self.loop.run_until_complete(both())
        self.assertEqual(len(self.downloads), 1)
        self.assertIn((DownloadStatus.SkipDownload, None), results)

    def test_disabled_downloads_every_copy(self):
        app.skip_duplicate_media = False
        self.download(self.message(1, 3, file_unique_id="A"))
        second = self.download(self.message(2, 5, file_unique_id="A"))
        self.assertEqual(second[0], DownloadStatus.SuccessDownload)


class DownloadLifecycleTestCase(unittest.TestCase):
    """start_download/stop_download must be repeatable inside one process."""

    def setUp(self):
        rest_app(MOCK_CONF)
        self.loop = app.loop

    def tearDown(self):
        rest_app(MOCK_CONF)

    def run_async(self, coro):
        return self.loop.run_until_complete(coro)

    def test_backup_only_run(self):
        client = mock.Mock(spec=[])
        backup = mock.Mock()
        backup.run = _noop
        with mock.patch("media_downloader._get_saved_backup", return_value=backup):
            self.run_async(media_downloader.start_backup(client))
            self.assertEqual(len(media_downloader._run_tasks), 1)
            self.assertEqual(media_downloader.run_phase(), "backup")
            # chats never download in this run, so only the backup is awaited
            self.run_async(asyncio.wait_for(media_downloader.wait_until_finished(), 2))
            self.run_async(media_downloader.stop_download())
            self.assertEqual(media_downloader._run_tasks, [])
            self.assertFalse(app.is_running)

    def test_backup_only_run_allows_parallel_uploads(self):
        # pyrogram defaults to one transfer at a time
        client = SimpleNamespace(max_concurrent_transmissions=1)
        backup = mock.Mock()
        backup.run = _noop
        app.max_concurrent_transmissions = 2
        app.max_backup_task = 4
        with mock.patch("media_downloader._get_saved_backup", return_value=backup):
            self.run_async(media_downloader.start_backup(client))
            self.run_async(media_downloader.stop_download())
        self.assertEqual(client.max_concurrent_transmissions, 4)
        self.assertEqual(client.save_file_semaphore._value, 4)

    def test_start_then_stop_twice(self):
        client = mock.Mock(spec=[])
        with mock.patch("media_downloader.download_all_chat", new=_noop), mock.patch(
            "media_downloader.worker", new=_sleep_forever
        ):
            app.max_download_task = 3
            self.run_async(media_downloader.start_download(client))
            first_queue = media_downloader.queue
            self.assertEqual(len(media_downloader._run_tasks), 5)  # + the backup task
            self.assertTrue(app.is_running)
            tasks = list(media_downloader._run_tasks)

            self.run_async(media_downloader.stop_download())
            self.assertEqual(media_downloader._run_tasks, [])
            self.assertFalse(app.is_running)
            for task in tasks:
                self.assertTrue(task.done())

            self.run_async(media_downloader.start_download(client))
            self.assertIsNot(media_downloader.queue, first_queue)
            self.assertTrue(app.is_running)
            self.run_async(media_downloader.stop_download())

    def test_stop_download_is_prompt_with_idle_workers(self):
        # Real workers block in queue.get() when idle; stop_download() must
        # not wait for them to notice app.is_running before cancelling.
        client = mock.Mock(spec=[])
        with mock.patch("media_downloader.download_all_chat", new=_noop):
            app.max_download_task = 3
            self.run_async(media_downloader.start_download(client))
            self.run_async(asyncio.wait_for(media_downloader.stop_download(), 1))

    def test_stop_download_clears_the_downloading_list(self):
        from module import download_stat

        with mock.patch("media_downloader.download_all_chat", new=_noop), mock.patch(
            "media_downloader.worker", new=_noop
        ):
            self.run_async(media_downloader.start_download(mock.Mock(spec=[])))
        download_stat.get_download_result()[8654123] = {5: {"down_byte": 1}}
        self.run_async(media_downloader.stop_download())
        self.assertEqual(download_stat.get_download_result(), {})

    def test_start_download_applies_concurrency(self):
        class Client:
            max_concurrent_transmissions = 1

        client = Client()
        app.max_concurrent_transmissions = 7
        with mock.patch("media_downloader.download_all_chat", new=_noop), mock.patch(
            "media_downloader.worker", new=_noop
        ):
            self.run_async(media_downloader.start_download(client))
            self.run_async(media_downloader.stop_download())
        self.assertEqual(client.max_concurrent_transmissions, 7)

    def test_stop_download_marks_unfinished_for_retry(self):
        with mock.patch("media_downloader.download_all_chat", new=_noop), mock.patch(
            "media_downloader.worker", new=_noop
        ):
            self.run_async(media_downloader.start_download(mock.Mock(spec=[])))
        config = app.chat_download_config[8654123]
        config.node.download_status[5] = DownloadStatus.Downloading
        config.node.download_status[6] = DownloadStatus.SuccessDownload

        self.run_async(media_downloader.stop_download())

        self.assertIn(5, config.ids_to_retry)
        self.assertNotIn(6, config.ids_to_retry)
        self.assertTrue(config.node.is_stop_transmission)

    def test_wait_until_finished_returns_once_stopped(self):
        app.is_running = False
        self.run_async(asyncio.wait_for(media_downloader.wait_until_finished(), 2))

    def test_wait_until_finished_returns_when_all_chats_done(self):
        app.is_running = True
        for value in app.chat_download_config.values():
            value.need_check = True
            value.total_task = 3
            value.finish_task = 3
        self.run_async(asyncio.wait_for(media_downloader.wait_until_finished(), 2))


class RetryBatchTestCase(unittest.TestCase):
    """Retry ids left by a stopped run must all be re-queued, not just the first
    200 (Telegram returns at most 200 messages per get_messages call)."""

    def setUp(self):
        rest_app(MOCK_CONF)

    def tearDown(self):
        rest_app(MOCK_CONF)

    def test_retry_ids_are_fetched_in_batches(self):
        calls = []

        class Client:
            async def get_messages(self, chat_id, message_ids):
                ids = list(message_ids)
                calls.append(ids)
                return [
                    MockMessage(id=i, media=True, chat_id=chat_id, chat_title="c")
                    for i in ids[:200]
                ]

        async def no_history(*_args, **_kwargs):
            return
            yield  # pylint: disable = unreachable

        config = ChatDownloadConfig()
        config.ids_to_retry = list(range(1, 451))
        node = TaskNode(chat_id=8654123)
        media_downloader.queue = asyncio.Queue()
        with mock.patch("media_downloader.get_chat_history_v2", new=no_history):
            app.loop.run_until_complete(
                media_downloader.download_chat_task(Client(), config, node)
            )

        self.assertEqual(node.total_task, 450)
        self.assertTrue(all(len(ids) <= 200 for ids in calls))
        self.assertEqual(sorted(i for ids in calls for i in ids), list(range(1, 451)))

    def test_retry_skips_messages_before_start_month(self):
        class Client:
            async def get_messages(self, chat_id, message_ids):
                return [
                    MockMessage(
                        id=1, media=True, chat_id=chat_id, date=datetime(2024, 1, 5)
                    ),
                    MockMessage(
                        id=2, media=True, chat_id=chat_id, date=datetime(2024, 8, 5)
                    ),
                ]

        async def no_history(*_args, **_kwargs):
            return
            yield  # pylint: disable = unreachable

        config = ChatDownloadConfig()
        config.ids_to_retry = [1, 2]
        config.start_date = datetime(2024, 6, 1)
        node = TaskNode(chat_id=8654123)
        media_downloader.queue = asyncio.Queue()
        with mock.patch("media_downloader.get_chat_history_v2", new=no_history):
            app.loop.run_until_complete(
                media_downloader.download_chat_task(Client(), config, node)
            )
        self.assertEqual(node.total_task, 1)
        self.assertIs(node.download_status[1], DownloadStatus.SkipDownload)


@mock.patch("media_downloader.get_extension", new=get_extension)
@mock.patch("module.pyrogram_extension.get_extension", new=get_extension)
class ResumeFixtures:
    """Temp dir, message and client helpers for streaming-download tests."""

    CHUNK = 1024 * 1024

    def setUp(self):
        reset_download_cache()
        rest_app(MOCK_CONF)
        self.loop = app.loop
        self.tmp = tempfile.mkdtemp()
        app.save_path = os.path.join(self.tmp, "save")
        app.temp_save_path = os.path.join(self.tmp, "temp")
        app.hide_file_name = False
        app.skip_duplicate_media = False

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        rest_app(MOCK_CONF)

    def _message(self, msg_id: int, media_size: int, media_id: str = "A"):
        return MockMessage(
            id=msg_id,
            media=True,
            chat_title="resume_test",
            date=datetime(2024, 3, 1),
            video=MockVideo(
                file_name=f"clip{msg_id}.mp4",
                mime_type="video/mp4",
                file_size=media_size,
                file_unique_id=media_id,
            ),
        )

    @staticmethod
    def _write_temp(temp_path: str, payload: bytes, marker_for=None, marker_size=0):
        """Leave a temp file behind, optionally with a resume marker."""
        os.makedirs(os.path.dirname(temp_path), exist_ok=True)
        with open(temp_path, "wb") as handle:
            handle.write(payload)
        if marker_for is not None:
            write_marker(temp_path, marker_for, marker_size)

    def _temp_path(self, message) -> str:
        _, temp_file_name, _ = self.loop.run_until_complete(
            async_get_media_meta(-123, message, message.video, "video")
        )
        return temp_file_name

    def _download(self, client, message):
        return self.loop.run_until_complete(
            async_download_media(client, message, ["video"], {"video": ["all"]}, -123)
        )

    @staticmethod
    def _streaming_client(*scripts):
        """A client whose stream_media replays one script per call.

        Each script is a list of byte chunks; an exception inside the list
        is raised after the chunks before it have been yielded.
        """
        client = MockClient()
        remaining = list(scripts)

        def stream_media(*args, **kwargs):
            script = remaining.pop(0)

            async def generator():
                for item in script:
                    if isinstance(item, BaseException):
                        raise item
                    yield item

            return generator()

        client.stream_media = mock.MagicMock(side_effect=stream_media)
        return client


@mock.patch("media_downloader.fetch_message", new=new_fetch_message)
@mock.patch("media_downloader.RETRY_TIME_OUT", new=0)
class ResumeDownloadTestCase(ResumeFixtures, unittest.TestCase):
    """A download continues from what the temp file already holds."""

    def test_resumes_from_existing_temp_offset(self):
        chunk = self.CHUNK
        media_size = 5 * chunk
        message = self._message(5001, media_size)
        temp_path = self._temp_path(message)
        self._write_temp(
            temp_path, b"x" * (3 * chunk + 17), marker_for="A", marker_size=media_size
        )

        client = self._streaming_client([b"y" * chunk, b"y" * chunk])
        status, file_name = self._download(client, message)

        self.assertEqual(status, DownloadStatus.SuccessDownload)
        # pyrogram counts stream_media's offset in 1 MiB chunks, not bytes
        self.assertEqual(client.stream_media.call_args.kwargs["offset"], 3)
        self.assertEqual(os.path.getsize(file_name), media_size)
        self.assertFalse(os.path.exists(temp_path))
        self.assertFalse(os.path.exists(marker_path(temp_path)))

    def test_temp_file_of_another_media_is_discarded(self):
        chunk = self.CHUNK
        media_size = 2 * chunk
        message = self._message(5003, media_size, media_id="A")
        temp_path = self._temp_path(message)
        # another media wrote this temp file at the same path
        self._write_temp(
            temp_path, b"x" * chunk, marker_for="B", marker_size=7 * chunk
        )

        client = self._streaming_client([b"y" * chunk, b"y" * chunk])
        status, file_name = self._download(client, message)

        self.assertEqual(status, DownloadStatus.SuccessDownload)
        self.assertEqual(client.stream_media.call_args.kwargs["offset"], 0)
        self.assertEqual(os.path.getsize(file_name), media_size)
        with open(file_name, "rb") as handle:
            # none of the stranger's bytes survived into the download
            self.assertEqual(handle.read(), b"y" * media_size)

    def test_sub_chunk_temp_file_is_truncated_before_appending(self):
        chunk = self.CHUNK
        media_size = 2 * chunk
        message = self._message(5004, media_size)
        temp_path = self._temp_path(message)
        # a partial flush at kill time left less than one whole chunk
        self._write_temp(temp_path, b"x" * 17, marker_for="A", marker_size=media_size)

        client = self._streaming_client([b"y" * chunk, b"y" * chunk])
        status, file_name = self._download(client, message)

        self.assertEqual(status, DownloadStatus.SuccessDownload)
        self.assertEqual(client.stream_media.call_args.kwargs["offset"], 0)
        self.assertEqual(os.path.getsize(file_name), media_size)
        with open(file_name, "rb") as handle:
            self.assertEqual(handle.read(), b"y" * media_size)

    def test_file_reference_expired_keeps_partial_and_resumes(self):
        chunk = self.CHUNK
        media_size = 4 * chunk
        message = self._message(5002, media_size)
        temp_path = self._temp_path(message)

        expired = pyrogram.errors.exceptions.bad_request_400.BadRequest()
        client = self._streaming_client(
            [b"y" * chunk, b"y" * chunk, expired],
            [b"y" * chunk, b"y" * chunk],
        )

        fetches = []

        def assert_partial_kept(*args, **kwargs):
            fetches.append(1)
            if len(fetches) > 1:
                # the refetch after the expired reference must not have
                # thrown away what the first stream already wrote
                self.assertTrue(os.path.exists(temp_path))
                self.assertEqual(os.path.getsize(temp_path), 2 * chunk)
            return message

        with mock.patch(
            "media_downloader.fetch_message", side_effect=assert_partial_kept
        ):
            status, file_name = self._download(client, message)

        self.assertEqual(status, DownloadStatus.SuccessDownload)
        self.assertEqual(client.stream_media.call_args.kwargs["offset"], 2)
        self.assertEqual(os.path.getsize(file_name), media_size)


@mock.patch("media_downloader.fetch_message", new=new_fetch_message)
@mock.patch("media_downloader.RETRY_TIME_OUT", new=0)
class DownloadJournalHookTestCase(ResumeFixtures, unittest.TestCase):
    """The loop reports each download to `app.on_download_start`, if set."""

    def setUp(self):
        super().setUp()
        app.on_download_start = None
        app.on_download_end = None

    def tearDown(self):
        app.on_download_start = None
        app.on_download_end = None
        super().tearDown()

    def test_download_marks_running_in_journal(self):
        message = self._message(6001, 2 * self.CHUNK)
        calls = []
        app.on_download_start = lambda *args: calls.append(args)

        client = self._streaming_client([b"y" * self.CHUNK, b"y" * self.CHUNK])
        status, _ = self._download(client, message)

        self.assertEqual(status, DownloadStatus.SuccessDownload)
        self.assertEqual(calls, [(-123, 6001, "6001 - clip6001.mp4")])

    def test_journal_write_failure_does_not_abort_download(self):
        message = self._message(6002, 2 * self.CHUNK)
        hook = mock.MagicMock(side_effect=OSError("disk full"))
        app.on_download_start = hook

        client = self._streaming_client([b"y" * self.CHUNK, b"y" * self.CHUNK])
        status, file_name = self._download(client, message)

        hook.assert_called_once()
        self.assertEqual(status, DownloadStatus.SuccessDownload)
        self.assertEqual(os.path.getsize(file_name), 2 * self.CHUNK)

    def test_end_hook_fires_after_success(self):
        message = self._message(6004, self.CHUNK)
        events = []
        app.on_download_start = lambda *args: events.append("start")
        app.on_download_end = lambda: events.append("end")

        client = self._streaming_client([b"y" * self.CHUNK])
        status, _ = self._download(client, message)

        self.assertEqual(status, DownloadStatus.SuccessDownload)
        self.assertEqual(events, ["start", "end"])

    def test_end_hook_fires_when_retries_are_exhausted(self):
        message = self._message(6005, self.CHUNK)
        events = []
        app.on_download_end = lambda: events.append("end")

        client = self._streaming_client(
            *[[TypeError("timeout")] for _ in range(3)]
        )
        status, _ = self._download(client, message)

        self.assertEqual(status, DownloadStatus.FailedDownload)
        self.assertEqual(events, ["end"])

    def test_end_hook_waits_for_the_last_concurrent_download(self):
        events = []
        app.on_download_end = lambda: events.append("end")
        first = self._message(6006, self.CHUNK)
        second = self._message(6007, self.CHUNK)
        gate = asyncio.Event()

        async def slow_stream_client():
            client = self._streaming_client([b"y" * self.CHUNK])
            real = client.stream_media

            def stream_media(*args, **kwargs):
                inner = real(*args, **kwargs)

                async def generator():
                    await gate.wait()
                    async for chunk in inner:
                        yield chunk

                return generator()

            client.stream_media = stream_media
            return client

        async def scenario():
            slow = asyncio.ensure_future(
                async_download_media(
                    await slow_stream_client(), first, ["video"], {"video": ["all"]}, -123
                )
            )
            await asyncio.sleep(0.1)
            await async_download_media(
                self._streaming_client([b"y" * self.CHUNK]),
                second,
                ["video"],
                {"video": ["all"]},
                -123,
            )
            events.append("second done")
            gate.set()
            await slow

        self.loop.run_until_complete(scenario())
        self.assertEqual(events, ["second done", "end"])

    def test_raising_end_hook_does_not_alter_download(self):
        message = self._message(6008, self.CHUNK)
        app.on_download_end = mock.MagicMock(side_effect=OSError("disk full"))

        client = self._streaming_client([b"y" * self.CHUNK])
        status, file_name = self._download(client, message)

        app.on_download_end.assert_called_once()
        self.assertEqual(status, DownloadStatus.SuccessDownload)
        self.assertEqual(os.path.getsize(file_name), self.CHUNK)

    def test_no_hook_is_a_no_op(self):
        message = self._message(6003, self.CHUNK)
        client = self._streaming_client([b"y" * self.CHUNK])
        status, _ = self._download(client, message)
        self.assertEqual(status, DownloadStatus.SuccessDownload)


@mock.patch("media_downloader.fetch_message", new=new_fetch_message)
@mock.patch("media_downloader.RETRY_TIME_OUT", new=0)
class FileSavedHookTestCase(ResumeFixtures, unittest.TestCase):
    """The loop reports the final path to `app.on_file_saved`, if set."""

    def setUp(self):
        super().setUp()
        app.on_file_saved = None

    def tearDown(self):
        app.on_file_saved = None
        super().tearDown()

    def test_completed_download_reports_its_final_path(self):
        message = self._message(6101, self.CHUNK)
        saved = []
        app.on_file_saved = saved.append

        client = self._streaming_client([b"y" * self.CHUNK])
        status, file_name = self._download(client, message)

        self.assertEqual(status, DownloadStatus.SuccessDownload)
        # the final path, never the temp one: a partial file must not reach
        # the gallery
        self.assertEqual(saved, [file_name])
        self.assertNotIn(app.temp_save_path, saved[0])

    def test_raising_hook_does_not_alter_download(self):
        message = self._message(6102, self.CHUNK)
        app.on_file_saved = mock.MagicMock(side_effect=OSError("no scanner"))

        client = self._streaming_client([b"y" * self.CHUNK])
        status, file_name = self._download(client, message)

        app.on_file_saved.assert_called_once()
        self.assertEqual(status, DownloadStatus.SuccessDownload)
        self.assertEqual(os.path.getsize(file_name), self.CHUNK)

    def test_no_hook_is_a_no_op(self):
        message = self._message(6103, self.CHUNK)
        client = self._streaming_client([b"y" * self.CHUNK])
        status, _ = self._download(client, message)
        self.assertEqual(status, DownloadStatus.SuccessDownload)
