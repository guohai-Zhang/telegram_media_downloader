"""Plan how an interrupted download resumes from its temp file."""

import os
from dataclasses import dataclass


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


def plan_resume(temp_path: str, media_size: int, chunk_size: int) -> ResumePlan:
    """Decide where a download of ``temp_path`` should continue.

    Parameters
    ----------
    temp_path: str
        Path of the partially downloaded temp file.
    media_size: int
        Size the finished file must have, as reported by Telegram.
    chunk_size: int
        Size of the chunks the download is written in.

    Returns
    -------
    ResumePlan
        ``start_offset`` is aligned down to a multiple of ``chunk_size``,
        because the trailing incomplete chunk cannot be proven complete.
        A temp file that is as large as, or larger than, ``media_size``
        was not written by an interrupted download of this media, so it
        is discarded and the download restarts from zero.
    """
    if not os.path.isfile(temp_path):
        return ResumePlan(start_offset=0, discard_temp=False)

    temp_size = os.path.getsize(temp_path)
    if temp_size >= media_size:
        return ResumePlan(start_offset=0, discard_temp=True)

    return ResumePlan(
        start_offset=temp_size - temp_size % chunk_size, discard_temp=False
    )
