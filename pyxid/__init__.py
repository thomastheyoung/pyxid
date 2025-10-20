"""
Python port of the rs/xid library.

Provides globally unique, k-sortable 12-byte identifiers with a canonical,
MongoDB-compatible base32 string representation. IDs preserve creation-time
ordering (1-second granularity), are thread-safe via a shared counter, and
wrap after 16,777,216 increments per second per process. The layout matches the
Go reference implementation at https://github.com/rs/xid:

    Bytes 0-3  : Unix timestamp (seconds, big-endian)
    Bytes 4-6  : Machine identifier (platform/hostname/random fallback)
    Bytes 7-8  : Process identifier (lower 16 bits)
    Bytes 9-11 : Counter (24-bit monotonic)
"""

from __future__ import annotations

import binascii
import builtins
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import (
    Any,
    Callable,
    Iterable,
    List,
    MutableSequence,
    Optional,
    Protocol,
    Type,
    Union,
    cast,
)

try:
    import socket
except ImportError:  # pragma: no cover
    socket = None  # type: ignore[assignment]

__all__ = [
    "ENCODED_LEN",
    "RAW_LEN",
    "ErrInvalidID",
    "ID",
    "NilID",
    "from_bytes",
    "from_string",
    "new",
    "new_with_time",
    "sort_ids",
    "sort",
    "json_default",
    "IDJSONEncoder",
    "id_object_hook",
    "to_sql_value",
    "from_sql_value",
    "SQLAlchemyXID",
    "register_sqlite",
    "HAS_SQLALCHEMY",
    "id_field",
]


class _SupportsBytes(Protocol):
    def __bytes__(self) -> bytes:
        ...


BytesLike = Union[bytes, bytearray, memoryview]
ComparableID = Union["ID", _SupportsBytes, BytesLike]

# Custom base32 alphabet (compatible with MongoDB ObjectId, not RFC 4648)
ENCODING = b"0123456789abcdefghijklmnopqrstuv"
DECODING = bytearray([0xFF] * 256)
for idx, char in enumerate(ENCODING):
    DECODING[char] = idx
    if 97 <= char <= 122:  # map uppercase ASCII letters alongside lowercase glyphs
        DECODING[char - 32] = idx

ENCODED_LEN = 20
RAW_LEN = 12
_NIL_BYTES = b"\x00" * RAW_LEN


class ErrInvalidID(ValueError):
    """Raised when attempting to decode an invalid XID string or byte sequence."""

    def __init__(
        self,
        value: Optional[Union[str, bytes, bytearray, memoryview]] = None,
        reason: Optional[str] = None,
    ) -> None:
        if value is None:
            message = "xid: invalid ID"
        elif isinstance(value, str):
            message = f"xid: invalid ID: {value[:20]}"
        else:
            snippet_bytes = bytes(value)[:12]
            message = f"xid: invalid ID: {snippet_bytes.hex()}"
        if reason:
            message = f"{message} ({reason})"
        super().__init__(message)


class _MachineIDError(RuntimeError):
    pass


def _read_machine_id_from_env() -> Optional[bytes]:
    """Read and validate the machine identifier override from the environment.

    Returns:
        Three-byte machine identifier when `XID_MACHINE_ID` is set and valid,
        otherwise ``None``.

    Raises:
        _MachineIDError: If the environment value is not a base-10 integer in
            the inclusive range ``[0, 0xFFFFFF]``.
    """
    value = os.getenv("XID_MACHINE_ID")
    if not value:
        return None
    try:
        num = int(value)
    except ValueError as exc:
        raise _MachineIDError("XID_MACHINE_ID value is set to not a number") from exc
    if num < 0 or num > 0xFFFFFF:
        raise _MachineIDError("XID_MACHINE_ID out of range for 3 bytes")
    return bytes(((num >> 16) & 0xFF, (num >> 8) & 0xFF, num & 0xFF))


def _read_platform_machine_id() -> Optional[str]:
    """Best-effort platform specific machine identifier probe.

    Returns a stable platform identifier string when available, or ``None`` if
    the current operating system does not expose a machine UUID that matches
    the behaviour of the Go reference implementation.
    """
    platform = sys.platform
    try:
        if platform.startswith("linux"):
            for path in (
                Path("/etc/machine-id"),
                Path("/sys/class/dmi/id/product_uuid"),
            ):
                try:
                    data = path.read_text(encoding="ascii").strip()
                except (FileNotFoundError, PermissionError, OSError):
                    continue
                if data:
                    return data
        elif platform == "darwin":
            binary = shutil.which("ioreg")
            if not binary:
                return None
            result = subprocess.run(
                [binary, "-rd1", "-c", "IOPlatformExpertDevice"],
                check=False,
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                return None
            for line in result.stdout.splitlines():
                if "IOPlatformUUID" in line:
                    try:
                        uuid = line.split('" = "')[1].rstrip('"').strip()
                    except IndexError:
                        continue
                    if uuid:
                        return uuid.lower()
        elif platform.startswith("freebsd"):
            result = subprocess.run(
                ["sysctl", "-n", "kern.hostuuid"],
                check=False,
                capture_output=True,
                text=True,
            )
            if result.returncode == 0:
                data = result.stdout.strip()
                if data:
                    return data
        elif platform.startswith("openbsd"):
            result = subprocess.run(
                ["sysctl", "-n", "hw.uuid"],
                check=False,
                capture_output=True,
                text=True,
            )
            if result.returncode == 0:
                data = result.stdout.strip()
                if data:
                    return data
        elif platform == "win32":
            try:
                import winreg  # type: ignore[import-not-found]
            except ImportError:
                return None
            winreg_module = cast(Any, winreg)
            try:
                key = winreg_module.OpenKey(
                    winreg_module.HKEY_LOCAL_MACHINE,
                    r"SOFTWARE\Microsoft\Cryptography",
                    access=winreg_module.KEY_READ | winreg_module.KEY_WOW64_64KEY,
                )
            except OSError:
                return None
            try:
                value, _ = winreg_module.QueryValueEx(key, "MachineGuid")
                value = value.strip()
                if value:
                    return value
            finally:
                winreg_module.CloseKey(key)
    except OSError:
        return None
    return None


def _read_machine_id() -> bytes:
    """Resolve the 3-byte machine component used to seed new IDs.

    Precedence mirrors the Go library:
        1. `XID_MACHINE_ID` environment override.
        2. Platform specific machine identifier.
        3. Hostname based hash.
        4. Random bytes from `os.urandom`.
    """
    env_override = _read_machine_id_from_env()
    if env_override is not None:
        return env_override

    fallback_errors: list[str] = []

    platform_id = _read_platform_machine_id()
    if platform_id:
        digest = hashlib.sha256(platform_id.encode("utf-8")).digest()
        return digest[:3]
    fallback_errors.append("platform identifier unavailable")

    hostname: Optional[str] = None
    if socket is not None:
        try:
            hostname = socket.gethostname()
        except OSError as exc:
            fallback_errors.append(f"hostname lookup failed: {exc}")
            hostname = None
    if hostname:
        digest = hashlib.sha256(hostname.encode("utf-8")).digest()
        return digest[:3]
    elif socket is not None:
        fallback_errors.append("hostname lookup returned empty value")
    else:  # pragma: no cover - unlikely platform missing socket
        fallback_errors.append("socket module unavailable")

    try:
        return os.urandom(3)
    except OSError as exc:  # pragma: no cover - catastrophic failure
        context = "; ".join(fallback_errors) if fallback_errors else "no fallback recorded"
        raise _MachineIDError(
            f"xid: exhausted machine id fallbacks ({context}): {exc}"
        ) from exc


_MACHINE_ID: Optional[bytes] = None
_MACHINE_ID_LOCK = threading.Lock()


def _get_machine_id() -> bytes:
    """Return the cached 3-byte machine identifier, initialising lazily."""
    global _MACHINE_ID
    if _MACHINE_ID is None:
        with _MACHINE_ID_LOCK:
            if _MACHINE_ID is None:
                _MACHINE_ID = _read_machine_id()
    return _MACHINE_ID


# PID truncated to 16 bits to match XID specification
_PID = os.getpid() & 0xFFFF

try:
    cpuset_path = Path("/proc/self/cpuset")
    cpuset = cpuset_path.read_bytes()
except (FileNotFoundError, PermissionError, OSError):
    cpuset = b""
if cpuset and cpuset.strip() not in {b"", b"/"}:
    _PID ^= binascii.crc32(cpuset)

_COUNTER_LOCK = threading.Lock()
_COUNTER = int.from_bytes(os.urandom(3), "big")


def _next_counter() -> int:
    """Atomically increment the global counter and return the lower 24 bits."""
    global _COUNTER
    with _COUNTER_LOCK:
        _COUNTER += 1
        return _COUNTER & 0xFFFFFF


def _time_seconds(value: Union[int, float, datetime]) -> int:
    """Normalise timestamp inputs to integral seconds."""
    if isinstance(value, (int, float)):
        return int(value)
    if not isinstance(value, datetime):
        raise TypeError("expected int, float, or datetime")
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return int(value.timestamp())


def _encode(raw: bytes, out: Optional[MutableSequence[int]] = None) -> bytes:
    """Encode a 12-byte identifier to its canonical base32 representation."""
    if len(raw) != RAW_LEN:
        raise ValueError("raw id must be 12 bytes")
    if out is None:
        buf: MutableSequence[int] = bytearray(ENCODED_LEN)
    else:
        if len(out) < ENCODED_LEN:
            raise ValueError("destination buffer too small")
        buf = out

    buf[19] = ENCODING[(raw[11] << 4) & 0x1F]
    buf[18] = ENCODING[(raw[11] >> 1) & 0x1F]
    buf[17] = ENCODING[((raw[11] >> 6) | (raw[10] << 2)) & 0x1F]
    buf[16] = ENCODING[(raw[10] >> 3) & 0x1F]
    buf[15] = ENCODING[raw[9] & 0x1F]
    buf[14] = ENCODING[((raw[9] >> 5) | (raw[8] << 3)) & 0x1F]
    buf[13] = ENCODING[(raw[8] >> 2) & 0x1F]
    buf[12] = ENCODING[((raw[8] >> 7) | (raw[7] << 1)) & 0x1F]
    buf[11] = ENCODING[((raw[7] >> 4) | (raw[6] << 4)) & 0x1F]
    buf[10] = ENCODING[(raw[6] >> 1) & 0x1F]
    buf[9] = ENCODING[((raw[6] >> 6) | (raw[5] << 2)) & 0x1F]
    buf[8] = ENCODING[(raw[5] >> 3) & 0x1F]
    buf[7] = ENCODING[raw[4] & 0x1F]
    buf[6] = ENCODING[((raw[4] >> 5) | (raw[3] << 3)) & 0x1F]
    buf[5] = ENCODING[(raw[3] >> 2) & 0x1F]
    buf[4] = ENCODING[((raw[3] >> 7) | (raw[2] << 1)) & 0x1F]
    buf[3] = ENCODING[((raw[2] >> 4) | (raw[1] << 4)) & 0x1F]
    buf[2] = ENCODING[(raw[1] >> 1) & 0x1F]
    buf[1] = ENCODING[((raw[1] >> 6) | (raw[0] << 2)) & 0x1F]
    buf[0] = ENCODING[(raw[0] >> 3) & 0x1F]
    return bytes(buf)


def _decode(text: Union[str, bytes]) -> bytes:
    """Decode an xid string back into its raw 12-byte representation."""
    if isinstance(text, str):
        try:
            raw = text.encode("ascii")
        except UnicodeEncodeError as exc:
            raise ErrInvalidID(text, reason="non-ascii characters") from exc
    else:
        raw = text
    if len(raw) != ENCODED_LEN:
        raise ErrInvalidID(raw, reason="incorrect length")

    for byte in raw:
        if DECODING[byte] == 0xFF:
            raise ErrInvalidID(raw, reason="invalid character")

    dest = bytearray(RAW_LEN)
    dest[11] = (
        ((DECODING[raw[17]] << 6) | (DECODING[raw[18]] << 1) | (DECODING[raw[19]] >> 4))
        & 0xFF
    )
    if DECODING[raw[19]] != ((dest[11] << 4) & 0x1F):
        raise ErrInvalidID(raw, reason="invalid checksum")
    dest[10] = ((DECODING[raw[16]] << 3) | (DECODING[raw[17]] >> 2)) & 0xFF
    dest[9] = ((DECODING[raw[14]] << 5) | DECODING[raw[15]]) & 0xFF
    dest[8] = (
        (DECODING[raw[12]] << 7)
        | (DECODING[raw[13]] << 2)
        | (DECODING[raw[14]] >> 3)
    ) & 0xFF
    dest[7] = ((DECODING[raw[11]] << 4) | (DECODING[raw[12]] >> 1)) & 0xFF
    dest[6] = (
        (DECODING[raw[9]] << 6)
        | (DECODING[raw[10]] << 1)
        | (DECODING[raw[11]] >> 4)
    ) & 0xFF
    dest[5] = ((DECODING[raw[8]] << 3) | (DECODING[raw[9]] >> 2)) & 0xFF
    dest[4] = ((DECODING[raw[6]] << 5) | DECODING[raw[7]]) & 0xFF
    dest[3] = (
        (DECODING[raw[4]] << 7)
        | (DECODING[raw[5]] << 2)
        | (DECODING[raw[6]] >> 3)
    ) & 0xFF
    dest[2] = ((DECODING[raw[3]] << 4) | (DECODING[raw[4]] >> 1)) & 0xFF
    dest[1] = (
        (DECODING[raw[1]] << 6)
        | (DECODING[raw[2]] << 1)
        | (DECODING[raw[3]] >> 4)
    ) & 0xFF
    dest[0] = ((DECODING[raw[0]] << 3) | (DECODING[raw[1]] >> 2)) & 0xFF
    return bytes(dest)


def _new_raw(timestamp: int) -> bytes:
    """Construct the raw 12-byte payload for a given timestamp."""
    counter = _next_counter()
    raw = bytearray(RAW_LEN)
    raw[0] = (timestamp >> 24) & 0xFF
    raw[1] = (timestamp >> 16) & 0xFF
    raw[2] = (timestamp >> 8) & 0xFF
    raw[3] = timestamp & 0xFF
    raw[4:7] = _get_machine_id()
    raw[7] = (_PID >> 8) & 0xFF
    raw[8] = _PID & 0xFF
    raw[9] = (counter >> 16) & 0xFF
    raw[10] = (counter >> 8) & 0xFF
    raw[11] = counter & 0xFF
    return bytes(raw)


class ID:
    """Represents a 12-byte XID with utilities for inspection and conversion."""

    __slots__ = ("_bytes", "_str_cache")

    def __init__(self, raw: bytes):
        if isinstance(raw, ID):
            raw = raw._bytes
        if not isinstance(raw, (bytes, bytearray, memoryview)):
            raise TypeError("raw must be a bytes-like object")
        raw_bytes = bytes(raw)
        if len(raw_bytes) != RAW_LEN:
            raise ValueError("ID must be exactly 12 bytes")
        self._bytes: bytes = raw_bytes
        self._str_cache: Optional[str] = None

    @classmethod
    def new(cls) -> "ID":
        """Return a freshly generated identifier using the current time."""
        timestamp = int(time.time())
        return cls(_new_raw(timestamp))

    @classmethod
    def new_with_time(cls, value: Union[int, float, datetime]) -> "ID":
        """Create an identifier anchored to the provided timestamp value."""
        return cls(_new_raw(_time_seconds(value)))

    @classmethod
    def from_string(cls, value: Union[str, bytes]) -> "ID":
        """Parse an identifier from its canonical 20-character string.

        Args:
            value: Base32-encoded string (lowercase ``0-9a-v``) or ASCII bytes.

        Returns:
            Parsed :class:`ID` instance.

        Raises:
            ErrInvalidID: If ``value`` is not a 20-character canonical xid string.

        Example:
            >>> identifier = pyxid.from_string("9m4e2mr0ui3e8a215n4g")
            >>> identifier.time()
            datetime.datetime(2011, 3, 21, 20, 43, 39, tzinfo=datetime.timezone.utc)
        """
        return cls(_decode(value))

    @classmethod
    def from_bytes(cls, value: Union[bytes, bytearray, memoryview]) -> "ID":
        """Instantiate an ID from a 12-byte raw payload."""
        raw = bytes(value)
        if len(raw) != RAW_LEN:
            raise ErrInvalidID()
        return cls(raw)

    def __repr__(self) -> str:
        return f"ID('{str(self)}')"

    def __str__(self) -> str:
        if self._str_cache is None:
            self._str_cache = _encode(self._bytes).decode("ascii")
        return self._str_cache

    def __format__(self, format_spec: str) -> str:
        text = str(self)
        if not format_spec:
            return text

        prefix = ""
        for char in format_spec:
            if char.isalpha():
                prefix += char
            else:
                break
        rest = format_spec[len(prefix) :]
        lower_prefix = prefix.lower()

        if lower_prefix in {"", "s"}:
            return text if not rest else format(text, rest)

        if lower_prefix in {"upper", "u"}:
            formatted = text.upper()
            return formatted if not rest else format(formatted, rest)

        if lower_prefix in {"lower", "l"}:
            formatted = text.lower()
            return formatted if not rest else format(formatted, rest)

        if lower_prefix == "raw":
            hex_value = self._bytes.hex()
            if prefix.isupper():
                hex_value = hex_value.upper()
            return hex_value if not rest else format(hex_value, rest)

        return format(text, format_spec)

    def __bytes__(self) -> bytes:
        return self._bytes

    def __len__(self) -> int:
        return RAW_LEN

    def __bool__(self) -> bool:
        return not self.is_nil()

    def __hash__(self) -> int:
        return hash(self._bytes)

    def __reduce__(self):
        """Support pickling via the raw bytes payload."""
        return (self.__class__, (self._bytes,))

    def __copy__(self) -> "ID":
        return ID(self._bytes)

    def __deepcopy__(self, memo) -> "ID":
        return ID(self._bytes)

    def _compare_bytes(self, other: ComparableID) -> bytes:
        """Normalise comparison operands to raw bytes, validating length."""
        if isinstance(other, ID):
            return other._bytes
        if isinstance(other, (bytes, bytearray, memoryview)):
            other_bytes = bytes(other)
            if len(other_bytes) != RAW_LEN:
                raise ValueError("comparison argument must be 12 bytes")
            return other_bytes
        if hasattr(other, "__bytes__"):
            other_bytes = bytes(other)
            if len(other_bytes) != RAW_LEN:
                raise ValueError("comparison argument must be 12 bytes")
            return other_bytes
        raise TypeError("comparison requires ID or 12-byte sequence")

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, (ID, bytes, bytearray, memoryview)) and not hasattr(other, "__bytes__"):
            return NotImplemented
        try:
            return self._bytes == self._compare_bytes(other)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return NotImplemented

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, (ID, bytes, bytearray, memoryview)) and not hasattr(other, "__bytes__"):
            return NotImplemented
        return self.compare(other) < 0  # type: ignore[arg-type]

    def __le__(self, other: object) -> bool:
        if not isinstance(other, (ID, bytes, bytearray, memoryview)) and not hasattr(other, "__bytes__"):
            return NotImplemented
        return self.compare(other) <= 0  # type: ignore[arg-type]

    def __gt__(self, other: object) -> bool:
        if not isinstance(other, (ID, bytes, bytearray, memoryview)) and not hasattr(other, "__bytes__"):
            return NotImplemented
        return self.compare(other) > 0  # type: ignore[arg-type]

    def __ge__(self, other: object) -> bool:
        if not isinstance(other, (ID, bytes, bytearray, memoryview)) and not hasattr(other, "__bytes__"):
            return NotImplemented
        return self.compare(other) >= 0  # type: ignore[arg-type]

    def __ne__(self, other: object) -> bool:
        eq_result = self.__eq__(other)
        if eq_result is NotImplemented:
            return NotImplemented
        return not eq_result

    def __conform__(self, protocol):  # pragma: no cover - sqlite specific runtime hook
        """PEP 246 hook allowing DB-API adapters (e.g., sqlite3) to serialise IDs."""
        try:
            import sqlite3  # type: ignore
        except ImportError:  # pragma: no cover - sqlite absent
            return None
        if protocol is getattr(sqlite3, "PrepareProtocol", None):
            return str(self)
        return None

    def compare(self, other: ComparableID) -> int:
        """Three-way comparison returning ``-1``, ``0`` or ``1``."""
        other_bytes = self._compare_bytes(other)
        if self._bytes == other_bytes:
            return 0
        if self._bytes < other_bytes:
            return -1
        return 1

    def encode(self, out: Optional[MutableSequence[int]] = None) -> builtins.bytes:
        """Encode to the canonical string, optionally writing into ``out``."""
        return _encode(self._bytes, out)

    def bytes(self) -> builtins.bytes:
        """Return the raw 12-byte representation."""
        return self._bytes

    def time(self) -> datetime:
        """Return the embedded timestamp as a timezone-aware UTC datetime."""
        seconds = (
            (self._bytes[0] << 24)
            | (self._bytes[1] << 16)
            | (self._bytes[2] << 8)
            | self._bytes[3]
        )
        return datetime.fromtimestamp(seconds, tz=timezone.utc)

    def machine(self) -> builtins.bytes:
        """Return the three-byte machine identifier segment."""
        return self._bytes[4:7]

    def pid(self) -> int:
        """Process identifier as a 16-bit integer."""

        return (self._bytes[7] << 8) | self._bytes[8]

    def pid_bytes(self) -> builtins.bytes:
        """Process identifier as exactly two bytes."""

        return self._bytes[7:9]

    def counter(self) -> int:
        """Monotonic counter value as a 24-bit integer."""

        return (self._bytes[9] << 16) | (self._bytes[10] << 8) | self._bytes[11]

    def counter_bytes(self) -> builtins.bytes:
        """Counter value as exactly three bytes."""

        return self._bytes[9:12]

    def is_nil(self) -> bool:
        """Return ``True`` if the identifier is equal to :func:`NilID`."""
        return self._bytes == _NIL_BYTES

    def is_zero(self) -> bool:
        """Alias for :meth:`is_nil`, provided for drop-in Go compatibility."""
        return self.is_nil()

    def to_json_value(self) -> Optional[str]:
        """Return the JSON-serialisable form: string or ``None`` for Nil IDs."""
        return None if self.is_nil() else str(self)

    def marshal_text(self) -> builtins.bytes:
        """Return the textual representation as bytes (Go MarshalText parity)."""
        return _encode(self._bytes)

    def __marshal_text__(self) -> builtins.bytes:
        """PEP 544-style hook mirroring Go's MarshalText."""
        return self.marshal_text()

    def __unmarshal_text__(self, text: Union[str, builtins.bytes]) -> None:
        """Populate the identifier from its textual representation."""
        decoded = _decode(text)
        object.__setattr__(self, "_bytes", decoded)
        self._str_cache = None

    def __json__(self) -> Optional[str]:
        return self.to_json_value()

    @classmethod
    def from_json_value(cls, value: Optional[str]) -> "ID":
        """Reconstruct an :class:`ID` from the output of :meth:`to_json_value`."""
        if value is None:
            return NilID()
        return cls.from_string(value)

    @classmethod
    def from_text(cls, text: Union[str, builtins.bytes]) -> "ID":
        """Construct an identifier from its textual representation."""
        return cls(_decode(text))

    @classmethod
    def scan(cls, value: SqlValue) -> "ID":
        """Scan a database value into an ID (Go sql.Scanner compatibility)."""
        scanned = from_sql_value(value)
        return scanned if scanned is not None else cls(_NIL_BYTES)


def new() -> ID:
    """Convenience wrapper returning :meth:`ID.new`."""
    timestamp = int(time.time())
    return ID(_new_raw(timestamp))


def new_with_time(value: Union[int, float, datetime]) -> ID:
    """Functional wrapper mirroring :meth:`ID.new_with_time`."""
    seconds = _time_seconds(value)
    return ID(_new_raw(seconds))


def from_string(value: Union[str, bytes]) -> ID:
    """Parse an :class:`ID` from its canonical 20-character string.

    Example:
        >>> pyxid.from_string("9m4e2mr0ui3e8a215n4g")
        ID('9m4e2mr0ui3e8a215n4g')
    """
    raw = _decode(value)
    return ID(raw)


def from_bytes(value: Union[bytes, bytearray, memoryview]) -> ID:
    """Instantiate an :class:`ID` from raw bytes, validating length."""
    raw = bytes(value)
    if len(raw) != RAW_LEN:
        raise ErrInvalidID()
    return ID(raw)


def NilID() -> ID:
    """Return the zero-valued identifier."""
    return ID(_NIL_BYTES)


def sort_ids(ids: List[ID]) -> None:
    """Sort identifiers in place using their natural ordering."""
    ids.sort()


sort = sort_ids


def json_default(obj: object) -> Optional[str]:
    """`json.dumps` helper that serialises :class:`ID` instances."""
    if isinstance(obj, ID):
        return obj.to_json_value()
    raise TypeError(f"Object of type {obj.__class__.__name__} is not JSON serializable")


class IDJSONEncoder(json.JSONEncoder):
    """JSON encoder that serialises :class:`ID` instances automatically."""

    def default(self, obj: object) -> object:  # type: ignore[override]
        """Serialise IDs via :meth:`ID.to_json_value`, else defer upstream."""
        if isinstance(obj, ID):
            return obj.to_json_value()
        return super().default(obj)


def id_object_hook(keys: Optional[Iterable[str]] = None) -> Callable[[dict], dict]:
    """Return an object_hook converting specified keys into ID instances.

    Args:
        keys: Iterable of dictionary keys that should be converted. When ``None``,
            keys named ``"id"`` or ``"ID"`` are converted.

    Returns:
        Callable suitable for ``json.loads(object_hook=...)`` that converts the
        selected keys to :class:`ID` instances (or :func:`NilID` for ``None`` values).
    """

    convert_keys: Optional[set] = set(keys) if keys is not None else None

    def hook(obj: dict) -> dict:
        target_keys = convert_keys or {"id", "ID"}
        for key in list(obj.keys()):
            if key not in target_keys:
                continue
            value = obj[key]
            if value is None:
                obj[key] = NilID()
                continue
            if isinstance(value, str):
                try:
                    obj[key] = ID.from_string(value)
                except ErrInvalidID:
                    continue
        return obj

    return hook


SqlValue = Optional[Union["ID", str, builtins.bytes, bytearray, memoryview]]


_SAString: Any
_SATypeDecorator: Any


def to_sql_value(value: SqlValue) -> Optional[str]:
    """Convert an ID-like value into its database representation."""

    if value is None:
        return None

    candidate: ID
    if isinstance(value, ID):
        candidate = value
    elif isinstance(value, str):
        candidate = ID.from_string(value)
    elif isinstance(value, (bytes, bytearray, memoryview)):
        candidate = ID.from_bytes(bytes(value))
    else:
        raise TypeError(
            f"Unsupported value type for SQL conversion: {type(value).__name__}"
        )

    return None if candidate.is_nil() else str(candidate)


def from_sql_value(value: SqlValue) -> Optional[ID]:
    """Convert a database value back into an ID instance."""

    if value is None:
        return None
    if isinstance(value, ID):
        return value
    if isinstance(value, str):
        return ID.from_string(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return ID.from_bytes(bytes(value))
    raise TypeError(f"Unsupported value type for SQL conversion: {type(value).__name__}")


try:  # Optional SQLAlchemy support
    from sqlalchemy.types import String as _SAString
    from sqlalchemy.types import TypeDecorator as _SATypeDecorator

    HAS_SQLALCHEMY = True
except ImportError:
    _SAString = cast(Any, None)
    _SATypeDecorator = cast(Any, None)
    HAS_SQLALCHEMY = False


if HAS_SQLALCHEMY:
    _SQLAlchemyBase: Type[Any] = _SATypeDecorator  # type: ignore[assignment]
else:

    class _SQLAlchemyUnavailable:
        """Placeholder base raising when SQLAlchemy is unavailable."""

        def __init__(self, *args, **kwargs) -> None:  # pragma: no cover - simple guard
            raise ImportError("SQLAlchemy must be installed to use SQLAlchemyXID")

    _SQLAlchemyBase = _SQLAlchemyUnavailable  # type: ignore[assignment]


class SQLAlchemyXID(_SQLAlchemyBase):  # type: ignore[misc]
    """SQLAlchemy type decorator/polymorphic placeholder for IDs."""

    if HAS_SQLALCHEMY:
        impl = _SAString(ENCODED_LEN)  # type: ignore[operator]
        cache_ok = True

        def process_bind_param(self, value: SqlValue, dialect) -> Optional[str]:
            """Convert IDs or compatible inputs to their database string form."""
            return to_sql_value(value)

        def process_result_value(self, value: SqlValue, dialect) -> Optional[ID]:
            """Rehydrate database values into :class:`ID` instances."""
            return from_sql_value(value)

    else:  # pragma: no cover - simple guard
        def __init__(self, *args, **kwargs) -> None:
            raise ImportError("SQLAlchemy must be installed to use SQLAlchemyXID")


def register_sqlite(module: Optional[Any] = None, type_name: str = "XID") -> None:
    """Register adapters/converters for sqlite3 (or compatible DB-API driver).

    Args:
        module: sqlite3-compatible module. Defaults to the standard library
            `sqlite3` module.
        type_name: Declared SQL type that should map back to :class:`ID` when
            used with ``detect_types=sqlite3.PARSE_DECLTYPES``.
    """

    try:
        import sqlite3  # type: ignore
    except ImportError as exc:  # pragma: no cover - sqlite not available
        raise ImportError("sqlite3 is required to register adapters") from exc

    dbapi = cast(Any, module or sqlite3)

    def _adapter(value: SqlValue) -> Optional[str]:
        return to_sql_value(value)

    def _converter(raw: bytes) -> Optional[ID]:
        if raw is None:  # pragma: no cover - sqlite skips converter for NULL
            return None
        text = raw.decode("ascii")
        if not text:  # pragma: no cover - defensive guard
            return None
        if len(text) != ENCODED_LEN:  # pragma: no cover - defensive guard
            raise ErrInvalidID()
        return from_sql_value(text)

    dbapi.register_adapter(ID, _adapter)
    dbapi.register_converter(type_name, _converter)


def id_field(*, default_factory=new, **kwargs):
    """Dataclass helper returning a field whose default factory generates IDs."""
    from dataclasses import field

    return field(default_factory=default_factory, **kwargs)
