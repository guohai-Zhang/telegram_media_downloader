"""Plan how an interrupted download resumes from its temp file."""

import json
import os
from dataclasses import dataclass
from typing import Optional

# suffix of the sidecar file recording which media a temp file belongs to
MARKER_SUFFIX = ".part.json"

# `media_id` default meaning "the caller has no identity to check against",
# used by the size-only unit tests; production always passes an identity
_UNCHECKED = object()


@dataclass
class ResumePlan:
    """How to continue writing a temp file.

    Attributes
    ----------
    start_offset: int
        Byte offset the next chunk must be written at.
    discard_temp: bool
        True when the temp file is untrustworthy and the caller must
        delete it before downloading from the beginning.
    """

    start_offset: int
    discard_temp: bool


def marker_path(temp_path: str) -> str:
    """Path of the sidecar marker belonging to `temp_path`."""
    return temp_path + MARKER_SUFFIX


def write_marker(temp_path: str, media_id: Optional[str], media_size: int):
    """Record which media the temp file holds.

    Temp paths are built from the chat title, message id and file name, none
    of which is unique to the media, so two different medias can map to the
    same temp path. The marker lets `plan_resume` tell a resumable temp file
    from a stranger's bytes.

    Parameters
    ----------
    temp_path: str
        Temporary download path.
    media_id: Optional[str]
        Telegram's `file_unique_id` of the media being written.
    media_size: int
        Size the finished file must have.

    """
    with open(marker_path(temp_path), "w", encoding="utf-8") as marker:
        json.dump({"media_id": media_id, "media_size": media_size}, marker)


def clear_temp(temp_path: str):
    """Delete the temp file and its marker, ignoring missing ones."""
    for path in (temp_path, marker_path(temp_path)):
        try:
            os.remove(path)
        except OSError:
            pass


def _marker_matches(temp_path: str, media_id, media_size: int) -> bool:
    """Whether the marker proves the temp file holds this media."""
    try:
        with open(marker_path(temp_path), encoding="utf-8") as marker:
            recorded = json.load(marker)
    except (OSError, ValueError):
        # no marker, or one written by an older build: cannot verify
        return False

    return (
        recorded.get("media_id") == media_id
        and recorded.get("media_size") == media_size
    )


def plan_resume(
    temp_path: str, media_size: int, chunk_size: int, media_id=_UNCHECKED
) -> ResumePlan:
    """Decide where a download of `temp_path` should continue.

    Parameters
    ----------
    temp_path: str
        Path of the partially downloaded temp file.
    media_size: int
        Size the finished file must have, as reported by Telegram.
    chunk_size: int
        Size of the chunks the download is written in.
    media_id: Optional[str]
        Telegram's `file_unique_id` of the media being downloaded. When
        given, the temp file is only resumed if its marker records the same
        media; an unmarked or mismatched temp file is discarded. Left out,
        only sizes are considered.

    Returns
    -------
    ResumePlan
        `start_offset` is aligned down to a multiple of `chunk_size`,
        because the trailing incomplete chunk cannot be proven complete.
        A temp file that is as large as, or larger than, `media_size`
        was not written by an interrupted download of this media, so it
        is discarded and the download restarts from zero.
    """
    if not os.path.isfile(temp_path):
        return ResumePlan(start_offset=0, discard_temp=False)

    temp_size = os.path.getsize(temp_path)
    if temp_size >= media_size:
        return ResumePlan(start_offset=0, discard_temp=True)

    if media_id is not _UNCHECKED and not _marker_matches(
        temp_path, media_id, media_size
    ):
        return ResumePlan(start_offset=0, discard_temp=True)

    return ResumePlan(
        start_offset=temp_size - temp_size % chunk_size, discard_temp=False
    )
