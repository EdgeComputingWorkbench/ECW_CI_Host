"""Firmware the MCP adapter may send: a regular .hex or .bin file inside a configured build folder."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import os
import re
import stat

FIRMWARE_SUFFIXES = (".hex", ".bin")
# The backend refuses anything larger for every suite.
FIRMWARE_LIMIT = 16 * 1024 * 1024
NAME_LIMIT = 64
UNSAFE_NAME_CHARACTERS = re.compile(r"[^A-Za-z0-9._]")
READ_FLAGS = (os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
              | getattr(os, "O_NONBLOCK", 0))


class FirmwareError(ValueError):
    """A firmware path the adapter refuses; the message is written for the agent."""


@dataclass(frozen=True)
class Firmware:
    path: str
    filename: str
    sha256: str
    content: bytes = field(repr=False)


def read_firmware(artifact_path, build_dirs):
    """Read a file that lies inside a build folder both as written and once links are resolved.

    The written path is checked before the file system is touched, so a path anywhere else, a
    network share for one, is never opened, not even to resolve it.
    """
    if not build_dirs:
        raise FirmwareError("Set ECW_MCP_BUILD_DIRS to the folders firmware may be sent from, then restart the server")
    folders = ", ".join(build_dirs)
    if "\x00" in artifact_path:
        raise FirmwareError("artifact_path must not contain NUL characters")
    if not os.path.isabs(artifact_path):
        raise FirmwareError(f"artifact_path must be an absolute path inside one of the build folders: {folders}")
    try:
        roots = [os.path.realpath(folder) for folder in build_dirs]
    except (OSError, ValueError):
        raise FirmwareError(f"Cannot resolve the build folders: {folders}") from None
    written = os.path.normpath(artifact_path)
    if not any(_contains(root, written) for root in {*map(os.path.normpath, build_dirs), *roots}):
        raise FirmwareError(f"{artifact_path} is not inside the build folders: {folders}")
    try:
        resolved = os.path.realpath(written)
    except (OSError, ValueError):
        raise FirmwareError(f"Cannot resolve {artifact_path}") from None
    if not any(_contains(root, resolved) for root in roots):
        raise FirmwareError(f"{artifact_path} leads outside the build folders: {folders}")
    if os.path.splitext(resolved)[1].lower() not in FIRMWARE_SUFFIXES:
        raise FirmwareError(f"{artifact_path} must be a .hex or .bin firmware file")
    try:
        descriptor = os.open(resolved, READ_FLAGS)
    except FileNotFoundError:
        raise FirmwareError(f"{artifact_path} does not exist; build the firmware first") from None
    except OSError as error:
        if os.path.isdir(resolved):
            raise FirmwareError(f"{artifact_path} is a folder, not a firmware file") from None
        raise FirmwareError(f"Cannot read {artifact_path}: {error.strerror or error}") from None
    try:
        opened = os.fstat(descriptor)
        _check_file(artifact_path, opened)
        content = _read(descriptor, opened.st_size)
    except OSError as error:
        raise FirmwareError(f"Cannot read {artifact_path}: {error.strerror or error}") from None
    finally:
        os.close(descriptor)
    if len(content) != opened.st_size or not _unchanged(artifact_path, resolved, opened):
        raise FirmwareError(f"{artifact_path} changed while it was read; send it again once the build has finished")
    return Firmware(resolved, _safe_name(resolved), hashlib.sha256(content).hexdigest(), content)


def _contains(folder, path):
    folder, path = os.path.normcase(folder), os.path.normcase(path)
    try:
        return path != folder and os.path.commonpath([folder, path]) == folder
    except ValueError:  # Different drives on Windows.
        return False


def _check_file(artifact_path, info):
    if stat.S_ISDIR(info.st_mode):
        raise FirmwareError(f"{artifact_path} is a folder, not a firmware file")
    if not stat.S_ISREG(info.st_mode):
        raise FirmwareError(f"{artifact_path} is not a regular file")
    if info.st_size == 0:
        raise FirmwareError(f"{artifact_path} is empty")
    if info.st_size > FIRMWARE_LIMIT:
        raise FirmwareError(f"{artifact_path} is larger than 16 MiB, the most ECW accepts")


def _read(descriptor, size):
    chunks, remaining = [], size + 1
    while remaining > 0 and (chunk := os.read(descriptor, remaining)):
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _unchanged(artifact_path, resolved, opened):
    """The path still resolves to the file that was read, so a swapped folder or file is noticed."""
    try:
        current = os.stat(resolved)
    except OSError:
        return False
    return (os.path.realpath(artifact_path) == resolved
            and (current.st_dev, current.st_ino) == (opened.st_dev, opened.st_ino))


def _safe_name(path):
    """The backend's upload name rule: [A-Za-z0-9._] only, at most 64 characters, extension kept."""
    stem, suffix = os.path.splitext(UNSAFE_NAME_CHARACTERS.sub("_", os.path.basename(path)))
    return stem[:NAME_LIMIT - len(suffix)] + suffix.lower()
