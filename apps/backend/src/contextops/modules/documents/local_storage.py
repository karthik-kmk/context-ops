import os
import re
import stat
import sys
import time
from collections.abc import AsyncIterable, AsyncIterator, Iterator
from contextlib import ExitStack, asynccontextmanager, contextmanager, suppress
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from anyio import CancelScope, to_thread
from anyio.lowlevel import checkpoint_if_cancelled

from .storage import (
    StorageError,
    StorageObjectExists,
    StorageObjectMissing,
    StoredSource,
)
from .storage_stream import run_file_operation, write_pdf

_UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_KEY = re.compile(rf"tenants/{_UUID}/documents/{_UUID}/{_UUID}/source\.pdf")
_SOURCE = "source.pdf"
_READ_SIZE = 64 * 1024


def _parent_parts(key: str) -> list[str]:
    if _KEY.fullmatch(key) is None:
        raise StorageError("Invalid document storage key")
    return key.split("/")[:-1]


class LocalDocumentStorage:
    def __init__(self, root: Path) -> None:
        if sys.platform != "linux":
            raise StorageError("Local document storage requires Linux")
        if not root.is_absolute() or ".." in root.parts or root == Path(root.anchor):
            raise StorageError("Document storage root must be an absolute directory")
        self._root = root

    async def put(self, key: str, chunks: AsyncIterable[bytes]) -> StoredSource:
        parts = _parent_parts(key)
        resources = ExitStack()
        try:
            with CancelScope(shield=True):
                parent, temporary, file = await run_file_operation(
                    self._stage, resources, parts
                )
            result = await write_pdf(file, chunks)
            await run_file_operation(self._sync_file, file)
            await checkpoint_if_cancelled()
            # Linking is the commit point. A cancellation after it cannot undo
            # a source which a concurrent reader may already have opened.
            with CancelScope(shield=True):
                await run_file_operation(self._publish, parent, temporary)
            return result
        except OSError:
            raise StorageError("Document source could not be stored") from None
        finally:
            await self._close(resources)

    @asynccontextmanager
    async def open(self, key: str) -> AsyncIterator[AsyncIterator[bytes]]:
        parts = _parent_parts(key)
        resources = ExitStack()
        try:
            with CancelScope(shield=True):
                file = await run_file_operation(self._open_source, resources, parts)
            yield self._read(file)
        finally:
            await self._close(resources)

    async def exists(self, key: str) -> bool:
        return await to_thread.run_sync(self._check_source, _parent_parts(key), False)

    async def delete(self, key: str) -> None:
        await to_thread.run_sync(self._check_source, _parent_parts(key), True)

    def scan_sources(self) -> Iterator[str | None]:
        """Yield once per directory entry so a maintenance tick can cap work."""
        yield from self._scan([])

    def _scan(self, parts: list[str]) -> Iterator[str | None]:
        import fcntl

        with self._directory(parts) as parent, os.scandir(parent) as entries:
            for entry in entries:
                yield None
                name = entry.name
                try:
                    if len(parts) < 5:
                        expected = {0: "tenants", 2: "documents"}.get(len(parts), _UUID)
                        if re.fullmatch(expected, name) and entry.is_dir(
                            follow_symlinks=False
                        ):
                            yield from self._scan([*parts, name])
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_mtime > time.time() - 86400
                    ):
                        continue
                    if name == _SOURCE:
                        yield "/".join([*parts, name])
                    elif re.fullmatch(r"\.[0-9a-f]{32}\.part", name):
                        fd = os.open(
                            name,
                            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                            dir_fd=parent,
                        )
                        try:
                            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            if os.path.samestat(info, os.fstat(fd)):
                                os.unlink(name, dir_fd=parent)
                        finally:
                            os.close(fd)
                except (FileNotFoundError, NotADirectoryError, BlockingIOError):
                    continue

    @contextmanager
    def _directory(self, parts: list[str], create: bool = False) -> Iterator[int]:
        flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
        fd = os.open(self._root.anchor, flags)
        try:
            try:
                for part in self._root.parts[1:]:
                    child = os.open(part, flags, dir_fd=fd)
                    os.close(fd)
                    fd = child
            except OSError:
                raise StorageError("Document storage root is unavailable") from None
            for part in parts:
                if create:
                    with suppress(FileExistsError):
                        os.mkdir(part, mode=0o700, dir_fd=fd)
                child = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd
        finally:
            os.close(fd)

    def _stage(
        self, resources: ExitStack, parts: list[str]
    ) -> tuple[int, str, BinaryIO]:
        parent = resources.enter_context(self._directory(parts, create=True))
        temporary = f".{uuid4().hex}.part"
        fd = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            mode=0o600,
            dir_fd=parent,
        )
        resources.callback(os.unlink, temporary, dir_fd=parent)
        file = resources.enter_context(os.fdopen(fd, "wb"))
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX)
        return parent, temporary, file

    @staticmethod
    def _sync_file(file: BinaryIO) -> None:
        file.flush()
        os.fsync(file.fileno())

    @staticmethod
    def _publish(parent: int, temporary: str) -> None:
        try:
            os.link(
                temporary,
                _SOURCE,
                src_dir_fd=parent,
                dst_dir_fd=parent,
                follow_symlinks=False,
            )
        except FileExistsError:
            raise StorageObjectExists("Document source already exists") from None

    def _open_source(self, resources: ExitStack, parts: list[str]) -> BinaryIO:
        try:
            parent = resources.enter_context(self._directory(parts))
            fd = os.open(
                _SOURCE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent
            )
            file = resources.enter_context(os.fdopen(fd, "rb"))
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise StorageError("Invalid document source")
            return file
        except FileNotFoundError:
            raise StorageObjectMissing("Document source is unavailable") from None
        except OSError:
            raise StorageError("Document source could not be opened") from None

    @staticmethod
    async def _read(file: BinaryIO) -> AsyncIterator[bytes]:
        try:
            while chunk := await run_file_operation(file.read, _READ_SIZE):
                yield chunk
        except OSError:
            raise StorageError("Document source could not be read") from None

    def _check_source(self, parts: list[str], delete: bool) -> bool:
        try:
            with self._directory(parts) as parent:
                info = os.stat(_SOURCE, dir_fd=parent, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode):
                    raise StorageError("Invalid document source")
                if delete:
                    os.unlink(_SOURCE, dir_fd=parent)
                return True
        except FileNotFoundError:
            return False
        except OSError:
            raise StorageError("Document source could not be accessed") from None

    @staticmethod
    async def _close(resources: ExitStack) -> None:
        with CancelScope(shield=True):
            try:
                await run_file_operation(resources.close)
            except OSError:
                raise StorageError("Document storage cleanup failed") from None
