"""Known file extensions and how each kind of file is read."""

from __future__ import annotations

CARTRIDGE = """
a26 a52 a78 bin bs col cv d64 fds fig g64 gb gba gbc gen gg i64 int itv j64 jag lnx lyx md mgw min
msa mx1 mx2 n64 nds ndd nes ngc ngp npc o2em pce pco pc2 rom sc sfc sg sgx smc smd sms st stx swc
swc t64 tap tzx unf unif v64 vb vboy vec ws wsc z64 z80 32x 68k 3ds cci cxi nsp xci dsi adf ipf
tic p8 vms wasm
""".split()

DISC = """
bin cue chd iso img mdf mds ccd sub pbp cso zso gcm gcz rvz wia wbfs wad gdi cdi m3u ciso nrg xiso
""".split()

ARCHIVES = ["zip", "7z", "rar"]

DEFAULT_EXTENSIONS = frozenset(CARTRIDGE + DISC + ARCHIVES)

DESCRIPTORS = frozenset({"cue", "gdi", "m3u"})
"""Small text files that list the other files in a set."""


def extension(name: str) -> str:
    """Return the lowercase extension without its dot, or ``''``."""
    stem, dot, ext = name.rpartition(".")
    return ext.lower() if dot and stem else ""


def container_for(ext: str) -> str:
    """Return the ``files.container`` value for an extension."""
    if ext in ("zip", "7z", "rar", "chd"):
        return ext
    return "descriptor" if ext in DESCRIPTORS else "raw"
