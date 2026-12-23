from __future__ import annotations

import hashlib
import io
import shutil
import zlib
from pathlib import Path

import py7zr
import pytest

from backend.core import archives, chd, headers
from backend.core.errors import StopRequested, UnreadableFile
from backend.core.hashing import StreamHasher
from tests.conftest import chd_v5, nes_rom

FIXTURES = Path(__file__).parent / "fixtures"


def no_stop(_: int) -> None:
    return None


def sha1(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


@pytest.mark.parametrize("chunk", [1, 7, 511, 512, 513, 100_000])
def test_headered_and_headerless_hashes_do_not_depend_on_chunk_size(chunk: int) -> None:
    body = bytes(range(256)) * 64
    rom = nes_rom(body)
    hasher = StreamHasher(len(rom), "nes")
    for start in range(0, len(rom), chunk):
        hasher.feed(rom[start : start + chunk])
    result = hasher.finish()
    assert (result.sha1, result.nh_sha1) == (sha1(rom), sha1(body))
    assert result.crc32 == f"{zlib.crc32(rom):08x}"
    assert result.nh_crc32 == f"{zlib.crc32(body):08x}"
    assert result.nh_md5 == hashlib.md5(body).hexdigest()
    assert (result.header_kind, result.header_size) == ("ines", 16)


@pytest.mark.parametrize(
    ("data", "ext", "kind", "size"),
    [
        (b"LYNX" + bytes(60) + b"rom", "lnx", "lynx", 64),
        (b"\x01ATARI7800" + bytes(118) + b"rom", "a78", "a7800", 128),
        (b"FDS\x1a" + bytes(12) + b"disk", "fds", "fds", 16),
        (bytes(512) + b"\x55" * 32768, "smc", "snes_copier", 512),
    ],
)
def test_known_headers(data: bytes, ext: str, kind: str, size: int) -> None:
    hasher = StreamHasher(len(data), ext)
    hasher.feed(data)
    result = hasher.finish()
    assert (result.header_kind, result.header_size) == (kind, size)
    assert result.nh_sha1 == sha1(data[size:])


def test_snes_rom_without_copier_header_is_left_alone() -> None:
    assert headers.detect(bytes(512), 32768, "sfc") is None
    # The same odd size on another system means nothing.
    assert headers.detect(bytes(512), 32768 + 512, "gba") is None


def test_file_that_is_only_a_header_has_no_headerless_hash() -> None:
    assert headers.detect(b"NES\x1a" + bytes(12), 16, "nes") is None


def test_empty_file() -> None:
    result = StreamHasher(0, "nes").finish()
    assert (result.size, result.crc32, result.sha1) == (0, "00000000", sha1(b""))


def test_chd_v5_header() -> None:
    info = chd.read_header(chd_v5(b"\xaa" * 20, b"\xbb" * 20, 734_003_200))
    assert (info.version, info.logical_bytes) == (5, 734_003_200)
    assert (info.sha1, info.raw_sha1, info.parent_sha1) == ("aa" * 20, "bb" * 20, None)


@pytest.mark.parametrize("head", [b"", b"nope" * 40, b"MComprHD", chd_v5(bytes(20), bytes(20))])
def test_bad_chd_is_reported(head: bytes) -> None:
    with pytest.raises(UnreadableFile):
        chd.read_header(head)


def make_7z(path: Path, members: dict[str, bytes]) -> Path:
    with py7zr.SevenZipFile(path, "w") as archive:
        for name, data in members.items():
            archive.writef(io.BytesIO(data), name)
    return path


def test_7z_members_are_hashed_with_header_detection(tmp_path: Path) -> None:
    body = b"\x07" * 40_000
    snes = bytes(512) + b"\x33" * 65_536
    path = make_7z(
        tmp_path / "a.7z",
        {
            "Game (USA).nes": nes_rom(body),
            "sub/Other.smc": snes,
            "empty.bin": b"",
            ".DS_Store": b"j",
        },
    )
    found = {r.member: r for r in archives.hash_members(path, "7z", no_stop)}
    assert set(found) == {"Game (USA).nes", "sub/Other.smc", "empty.bin"}
    assert found["Game (USA).nes"].nh_sha1 == sha1(body)
    assert found["sub/Other.smc"].nh_sha1 == sha1(snes[512:])
    assert found["empty.bin"].sha1 == sha1(b"")


def test_7z_can_be_stopped_midway(tmp_path: Path) -> None:
    path = make_7z(tmp_path / "a.7z", {"a.bin": bytes(3_000_000)})

    def stop(_: int) -> None:
        raise StopRequested

    with pytest.raises(StopRequested):
        archives.hash_members(path, "7z", stop)


@pytest.mark.parametrize("damage", ["truncate", "flip"])
def test_damaged_7z_is_reported_not_crashed(tmp_path: Path, damage: str) -> None:
    import random

    path = make_7z(tmp_path / "a.7z", {"a.bin": random.Random(1).randbytes(200_000)})
    data = bytearray(path.read_bytes())
    if damage == "truncate":
        data = data[: len(data) // 2]
    else:
        data[len(data) // 2] ^= 0xFF
    path.write_bytes(data)
    with pytest.raises(UnreadableFile):
        archives.hash_members(path, "7z", no_stop)


def test_damaged_zip_is_reported(farm) -> None:
    import random

    path = farm.zip("a.zip", {"a.bin": random.Random(1).randbytes(100_000)})
    data = bytearray(path.read_bytes())
    data[50_000] ^= 0xFF
    path.write_bytes(data)
    with pytest.raises(UnreadableFile, match="damaged"):
        archives.hash_members(path, "zip", no_stop)


@pytest.mark.skipif(not (shutil.which("unar") or shutil.which("unrar")), reason="needs unar")
@pytest.mark.parametrize("name", ["rar5-crc.rar", "rar3-comment-plain.rar"])
def test_rar(name: str) -> None:
    import rarfile

    results = archives.hash_members(FIXTURES / name, "rar", no_stop)
    listed = {i.filename: i for i in rarfile.RarFile(FIXTURES / name).infolist()}
    assert results
    for result in results:
        assert result.crc32 == f"{listed[result.member].CRC:08x}"


def test_password_protected_rar_is_reported() -> None:
    with pytest.raises(UnreadableFile, match="password"):
        archives.hash_members(FIXTURES / "rar5-psw.rar", "rar", no_stop)


def test_damaged_rar_is_reported(tmp_path: Path) -> None:
    (tmp_path / "a.rar").write_bytes(b"Rar!\x1a\x07\x01\x00garbage")
    with pytest.raises(UnreadableFile):
        archives.hash_members(tmp_path / "a.rar", "rar", no_stop)
