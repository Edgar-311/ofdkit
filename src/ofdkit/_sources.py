"""Read OFD files directly or from ZIP members, without extracting any files."""

from __future__ import annotations

import hashlib
import os
import zipfile
import zlib
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import BinaryIO

from ._guard import PathGuard
from .document import OFDDocument
from .package import MAX_ENTRIES, _entry_name, _normalize

EMPTY_ARCHIVE = "no .ofd files in this ZIP archive"
UNREADABLE_ARCHIVE = "cannot inspect ZIP contents; check access or download the archive again"
ARCHIVE_ENTRY_LIMIT = "cannot inspect ZIP contents: too many entries"
MAX_ARCHIVE_MEMBER_SIZE = 128 * 1024 * 1024


def _member_key(info: zipfile.ZipInfo) -> tuple[str, int, int, int, int, int, int]:
    return (info.orig_filename, info.header_offset, info.CRC, info.file_size,
            info.compress_size, info.compress_type, info.flag_bits)


@dataclass(frozen=True)
class ArchiveMember:
    """A receipt from reading a real entry, not a lookup by its display name."""
    ordinal: int  # One-based index in the entire central directory, before filtering or sorting.
    key: tuple[str, int, int, int, int, int, int]
    archive_stat: os.stat_result
    digest: bytes | None

    def read(self, stream: BinaryIO) -> bytes:
        try:
            with zipfile.ZipFile(stream) as archive:
                infos = archive.infolist()
                members = _members(archive)
                if members is not None and 1 <= self.ordinal <= len(infos):
                    info = infos[self.ordinal - 1]
                    if self.digest is not None and _member_key(info) == self.key:
                        for name, candidate in members:
                            if candidate is info:
                                item = _read_member(archive, info, name, name, MAX_ARCHIVE_MEMBER_SIZE)
                                if isinstance(item.source, bytes) and hashlib.sha256(item.source).digest() == self.digest:
                                    return item.source
                                break
        except (zipfile.BadZipFile, EOFError) as exc:
            raise ValueError("无法读取所选 ZIP，请重新检查。") from exc
        raise ValueError("ZIP 或所选条目已更改或无法读取，请重新检查。")


@dataclass(frozen=True)
class DocumentInput:
    file: str
    source: Path | bytes | None = None
    error: str | None = None
    member: str | None = None
    receipt: ArchiveMember | None = None


def _open_path(path: Path, guard: PathGuard | None) -> BinaryIO:
    return guard.open(path) if guard is not None else path.open("rb")


@contextmanager
def open_document_source(source: Path | bytes, guard: PathGuard | None = None) -> Iterator[OFDDocument]:
    if isinstance(source, Path):
        with _open_path(source, guard) as stream, OFDDocument(stream) as document:
            yield document
    else:
        with OFDDocument(source) as document:
            yield document


def _members(archive: zipfile.ZipFile) -> list[tuple[str, zipfile.ZipInfo]] | None:
    infos = archive.infolist()
    if len(infos) > MAX_ENTRIES:
        return None
    names = [(_normalize(_entry_name(info)), info) for info in infos if not info.is_dir()]
    if any(name.casefold() == "ofd.xml" for name, _ in names):
        return None  # This is itself an OFD file with a .zip suffix.
    return sorted(((name, info) for name, info in names if name.lower().endswith(".ofd")), key=lambda pair: pair[0])


def _contains_zip(archive: zipfile.ZipFile) -> bool:
    # Called only for a bounded, ordinary archive (not a document with attachments).
    return any(not info.is_dir() and info.filename.lower().endswith(".zip") for info in archive.infolist())


def has_ofd_members(
    path: Path, guard: PathGuard | None = None, *, issues: dict[Path, str] | None = None,
    include_ofd_package: bool = False, include_nested: bool = False,
) -> bool:
    """Find OFDs and, for desktop review, keep ZIP-only containers for a scope notice."""
    try:
        with _open_path(path, guard) as stream, zipfile.ZipFile(stream) as archive:
            if len(archive.infolist()) > MAX_ENTRIES:
                if issues is not None:
                    issues[path] = ARCHIVE_ENTRY_LIMIT
                return False
            # Below the limit, None means a root OFD.xml. The ordinary document
            # reader validates it, just as when selecting this ZIP directly.
            members = _members(archive)
            if members is None:
                return include_ofd_package
            return bool(members) or (include_nested and _contains_zip(archive))
    except (zipfile.BadZipFile, OSError, ValueError, EOFError):
        if issues is not None:
            issues[path] = UNREADABLE_ARCHIVE
        return False


def iter_document_inputs(
    path: Path, limit: int | None = None, guard: PathGuard | None = None,
    *, member_size_limit: int = MAX_ARCHIVE_MEMBER_SIZE, capture_members: bool = False,
    nested_sources: set[Path] | None = None,
) -> Iterator[DocumentInput]:
    """Yield a path or bounded ZIP member bytes, with an item for each read error.

    Consume each input before advancing to avoid retaining multiple member copies.
    Close the iterator if stopping early so that the archive handle is closed.
    """
    if limit is not None and limit <= 0:
        return
    if path.suffix.lower() == ".zip":
        is_archive = False
        try:
            with _open_path(path, guard) as stream, zipfile.ZipFile(stream) as archive:
                members = _members(archive)
                if members is not None:
                    is_archive = True
                    if nested_sources is not None and _contains_zip(archive):
                        nested_sources.add(path)
                        if not members:
                            return  # Unknown scope, not a failed document or an empty archive.
                    if not members:
                        yield DocumentInput(str(path), error=EMPTY_ARCHIVE)
                    # Optional desktop evidence; other consumers do not hash members or build this index.
                    identity = None
                    if capture_members:
                        try:
                            identity = os.fstat(stream.fileno())
                        except OSError:
                            pass  # Missing preview evidence must not discard ordinary scan results.
                    ordinals = {v: i for i, v in enumerate(archive.infolist(), 1)} if identity is not None else {}
                    for name, info in members[:limit]:
                        # The normalized member name is a label only, never a local path.
                        label = f"{path}{os.sep}{name.replace('/', os.sep)}"
                        item = _read_member(archive, info, name, label, member_size_limit)
                        if identity is not None:
                            digest = hashlib.sha256(item.source).digest() if isinstance(item.source, bytes) else None
                            item = replace(item, receipt=ArchiveMember(ordinals[info], _member_key(info), identity, digest))
                        yield item
                        del item  # Release the member bytes before opening the next entry.
        except (zipfile.BadZipFile, OSError, ValueError, EOFError) as exc:
            if is_archive:
                yield DocumentInput(str(path), error=f"cannot read the archive: {exc}")
        if is_archive:
            return
    yield DocumentInput(str(path), source=path)


def _read_member(
    archive: zipfile.ZipFile, info: zipfile.ZipInfo, name: str, label: str, size_limit: int
) -> DocumentInput:
    if info.file_size > size_limit:
        return DocumentInput(label, error=f"too large to read from the archive ({info.file_size} bytes)", member=name)
    try:
        with archive.open(info) as stream:
            data = stream.read(size_limit + 1)
    except (zipfile.BadZipFile, zlib.error, RuntimeError, NotImplementedError, EOFError) as exc:
        # RuntimeError includes password-protected entries.
        return DocumentInput(label, error=f"cannot read from the archive: {exc}", member=name)
    if len(data) > size_limit:
        return DocumentInput(label, error=f"too large to read from the archive (over {size_limit} bytes)", member=name)
    return DocumentInput(label, source=data, member=name)
