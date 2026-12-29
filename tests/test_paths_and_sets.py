from __future__ import annotations

import os
from pathlib import Path

import pytest

from backend.core import systems
from backend.core.paths import PathNotAllowed, PatternSet, path_key, resolve_inside, same_place
from backend.core.sets import parse_references, resolve_reference


def test_paths_stay_inside_roots(tmp_path: Path) -> None:
    root, outside = tmp_path / "roms", tmp_path / "secret"
    (root / "nes").mkdir(parents=True)
    outside.mkdir()
    (tmp_path / "roms2").mkdir()
    os.symlink(outside, root / "link")
    assert resolve_inside(str(root / "nes"), [root]) == (root / "nes").resolve()
    for bad in ("", "relative", str(root / ".." / "secret"), str(root / "link"), "/etc",
                str(tmp_path / "roms2"), str(root) + "\0"):  # fmt: skip
        with pytest.raises(PathNotAllowed):
            resolve_inside(bad, [root])


def test_one_folder_under_two_paths_is_noticed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A drive mounted twice has the same device and inode at both paths."""
    from backend.core import paths

    for folder in ("zima/ROMs/nes", "media/hd/ROMs/nes", "media/hd/ROMs/snes"):
        (tmp_path / folder).mkdir(parents=True)

    def identity(path: Path) -> tuple[int, int]:
        inner = str(path).removeprefix(str(tmp_path))
        return (1, hash(inner.replace("/media/hd", "/zima")))

    zima, media = tmp_path / "zima/ROMs", tmp_path / "media/hd/ROMs"
    assert not same_place(zima, media, [tmp_path])
    monkeypatch.setattr(paths, "_identity", identity)
    assert same_place(zima, media, [tmp_path])
    assert same_place(zima, media / "nes", [tmp_path])
    assert same_place(zima / "nes", media, [tmp_path])
    assert not same_place(zima / "nes", media / "snes", [tmp_path])


def test_patterns() -> None:
    p = PatternSet(exclude=["Hacks", "*.sav", "psx/demos"])
    assert p.excluded("nes/hacks/a.nes") and p.excluded("a.SAV") and p.excluded("PSX/demos/a.bin")
    assert not p.excluded("nes/hackshop.nes") and not p.excluded("psx/demos2/a.bin")
    only = PatternSet(include=["*(USA)*"])
    assert only.wants_file("nes/Game (USA).nes") and not only.wants_file("nes/Game (Japan).nes")


def test_path_key_ignores_case_and_unicode_form() -> None:
    assert path_key("Poke\u0301mon.GB") == path_key("pok\u00e9mon.gb")


@pytest.mark.parametrize(
    ("path", "ext", "expected"),
    [
        ("snes/a.zip", "zip", "snes"),
        ("Nintendo - Super Nintendo Entertainment System (20240101-000000)/a.zip", "zip", "snes"),
        ("Sega - Mega Drive - Genesis/a.bin", "bin", "megadrive"),
        ("psx/Final Game (Disc 1)/a.bin", "bin", "psx"),
        ("random/a.gba", "gba", "gba"),
        ("nes/hacks/a.nes", "nes", "nes"),
        ("random/a.bin", "bin", None),
    ],
)
def test_system_detection(path: str, ext: str, expected: str | None) -> None:
    assert systems.detect(path, ext) == expected


def test_library_name_is_the_last_resort() -> None:
    assert systems.detect("a.zip", "zip", "SNES") == "snes"


def test_references() -> None:
    cue = b'FILE "Game (Track 1).bin" BINARY\n  TRACK 01 MODE2/2352\nFILE track2.bin BINARY\n'
    assert parse_references("cue", cue) == ["Game (Track 1).bin", "track2.bin"]
    gdi = b'3\n1 0 4 2352 "track 01.bin" 0\n2 756 0 2352 track02.raw 0\n'
    assert parse_references("gdi", gdi) == ["track 01.bin", "track02.raw"]
    assert parse_references("m3u", b"\xef\xbb\xbf#EXTM3U\nD1.chd\r\nD2.chd\n") == [
        "D1.chd",
        "D2.chd",
    ]


def test_references_cannot_leave_the_library() -> None:
    assert resolve_reference("psx/a.cue", "..\\gc\\x.bin") == "gc/x.bin"
    for ref in ("../../etc/passwd", "/etc/passwd", "C:\\x.bin", "http://x/y.bin"):
        assert resolve_reference("psx/a.cue", ref) is None
