"""Shared file safeguards for the command line and desktop exports."""

from __future__ import annotations

import os
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO


class OutputPathError(ValueError):
    """An export would replace an input document or create a misleading OFD file."""


def output_path(value: str | Path, sources: Sequence[Path]) -> Path:
    """Reject input aliases and OFD destinations before doing any work."""
    output = Path(value)
    resolved = output.resolve()
    try:
        current = output.stat()
    except FileNotFoundError:
        current = None
    for source in sources:
        same = resolved == source.resolve()
        if not same and current is not None:
            try:
                same = os.path.samestat(current, source.stat())
            except FileNotFoundError:
                pass
        if same:
            raise OutputPathError(f"输出文件不能与输入文件相同：{value}。请另选一个输出文件名。")
    if output.suffix.lower() == ".ofd" or resolved.suffix.lower() == ".ofd":
        raise OutputPathError("导出结果不能保存为 .ofd 文件。请另选一个输出文件名，并保留原 OFD 文件。")
    return output


@contextmanager
def atomic_output(path: Path) -> Iterator[BinaryIO]:
    """Replace a report only after a complete save to a file in the same folder."""
    # Replace the directory entry itself instead of writing through a link that
    # could have changed since the destination was checked.
    stream = NamedTemporaryFile(mode="wb", dir=path.parent, prefix=".ofdkit-", suffix=".tmp", delete=False)
    staged = Path(stream.name)
    try:
        with stream:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
        staged.replace(path)
    except BaseException:
        staged.unlink(missing_ok=True)
        raise
