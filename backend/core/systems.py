"""Work out which console a file belongs to from its folder, then its extension.

DAT matching (milestone 2) overrides both, because it looks at the contents.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import NamedTuple


class System(NamedTuple):
    key: str
    name: str
    folders: tuple[str, ...]
    exts: tuple[str, ...]
    """Only extensions that belong to this system and no other."""


def _s(key: str, name: str, folders: str, exts: str = "") -> System:
    return System(key, name, tuple(f.strip() for f in folders.split(",")), tuple(exts.split()))


SYSTEMS: tuple[System, ...] = (
    _s("nes", "Nintendo Entertainment System", "nes,famicom,fc", "nes unf unif"),
    _s("fds", "Famicom Disk System", "fds,famicom disk system,family computer disk system", "fds"),
    _s("snes", "Super Nintendo", "snes,sfc,super nintendo,superfamicom,super famicom,snesna,"
       "super nintendo entertainment system", "sfc smc swc fig"),
    _s("satellaview", "Satellaview", "satellaview,bsx", "bs"),
    _s("n64", "Nintendo 64", "n64,nintendo 64", "n64 z64 v64"),
    _s("n64dd", "Nintendo 64DD", "n64dd,64dd,nintendo 64dd", "ndd"),
    _s("gc", "GameCube", "gc,gamecube,ngc,nintendo gamecube", "gcm gcz"),
    _s("wii", "Wii", "wii,nintendo wii", "wbfs"),
    _s("wiiu", "Wii U", "wiiu,nintendo wii u"),
    _s("switch", "Switch", "switch,nintendo switch", "nsp xci"),
    _s("gb", "Game Boy", "gb,gameboy,game boy,nintendo game boy", "gb"),
    _s("gbc", "Game Boy Color", "gbc,gameboycolor,gameboy color,game boy color", "gbc"),
    _s("gba", "Game Boy Advance", "gba,gameboyadvance,gameboy advance,game boy advance", "gba"),
    _s("nds", "Nintendo DS", "nds,ds,nintendo ds", "nds"),
    _s("dsi", "Nintendo DSi", "dsi,dsiware,nintendo dsi", "dsi"),
    _s("3ds", "Nintendo 3DS", "3ds,n3ds,nintendo 3ds", "3ds cci cxi"),
    _s("virtualboy", "Virtual Boy", "virtualboy,vb,virtual boy", "vb vboy"),
    _s("pokemini", "Pokemon Mini", "pokemini,pokemon mini,poke", "min"),
    _s("gameandwatch", "Game & Watch", "gameandwatch,gw,game and watch", "mgw"),
    _s("sg1000", "SG-1000", "sg1000,sg-1000", "sg"),
    _s("mastersystem", "Master System", "mastersystem,sms,ms,master system - mark iii", "sms"),
    _s("megadrive", "Mega Drive / Genesis", "megadrive,genesis,md,mega drive,mega drive - genesis,"
       "sega genesis,sega mega drive", "md gen smd 68k sgd"),
    _s("segacd", "Mega CD / Sega CD", "segacd,megacd,mcd,scd,mega cd,sega cd,mega cd & sega cd"),
    _s("sega32x", "32X", "sega32x,32x,s32x,sega 32x", "32x"),
    _s("saturn", "Saturn", "saturn,sega saturn,ss"),
    _s("dreamcast", "Dreamcast", "dreamcast,dc,sega dreamcast", "gdi cdi"),
    _s("gamegear", "Game Gear", "gamegear,gg,game gear", "gg"),
    _s("pico", "Sega Pico", "pico,segapico,sega pico"),
    _s("naomi", "Naomi", "naomi,naomi2,atomiswave"),
    _s("psx", "PlayStation", "psx,ps1,ps,playstation,playstation 1,sony playstation", "pbp"),
    _s("ps2", "PlayStation 2", "ps2,playstation 2,sony playstation 2"),
    _s("ps3", "PlayStation 3", "ps3,playstation 3"),
    _s("psp", "PSP", "psp,playstation portable,sony playstation portable,pspminis", "cso zso"),
    _s("psvita", "PS Vita", "psvita,vita,playstation vita"),
    _s("xbox", "Xbox", "xbox,microsoft xbox", "xiso"),
    _s("xbox360", "Xbox 360", "xbox360,xbox 360"),
    _s("atari2600", "Atari 2600", "atari2600,a2600,2600", "a26"),
    _s("atari5200", "Atari 5200", "atari5200,a5200,5200", "a52"),
    _s("atari7800", "Atari 7800", "atari7800,a7800,7800", "a78"),
    _s("lynx", "Atari Lynx", "lynx,atarilynx,atari lynx", "lnx lyx"),
    _s("jaguar", "Atari Jaguar", "jaguar,atarijaguar,atari jaguar", "j64 jag"),
    _s("jaguarcd", "Atari Jaguar CD", "jaguarcd,atarijaguarcd"),
    _s("atarist", "Atari ST", "atarist,atari st", "stx msa"),
    _s("pcengine", "PC Engine / TurboGrafx-16", "pcengine,pce,tg16,turbografx16,turbografx-16,"
       "pc engine,pc engine - turbografx-16", "pce"),
    _s("pcenginecd", "PC Engine CD", "pcenginecd,pcecd,tg-cd,tgcd,turbografxcd,pc engine cd"),
    _s("supergrafx", "SuperGrafx", "supergrafx,sgfx,pc engine supergrafx", "sgx"),
    _s("pcfx", "PC-FX", "pcfx,pc-fx"),
    _s("neogeo", "Neo Geo", "neogeo,neo geo"),
    _s("neogeocd", "Neo Geo CD", "neogeocd,ngcd,neo geo cd"),
    _s("ngp", "Neo Geo Pocket", "ngp,neo geo pocket", "ngp"),
    _s("ngpc", "Neo Geo Pocket Color", "ngpc,neo geo pocket color", "ngc npc"),
    _s("wonderswan", "WonderSwan", "wonderswan,ws,wswan", "ws"),
    _s("wonderswancolor", "WonderSwan Color", "wonderswancolor,wsc,wswanc,wonderswan color", "wsc"),
    _s("3do", "3DO", "3do"),
    _s("cdi", "CD-i", "cdi,cdimono1,cd-i,philips cd-i"),
    _s("amiga", "Amiga", "amiga,amiga500,amiga1200", "adf ipf"),
    _s("amigacd32", "Amiga CD32", "amigacd32,cd32"),
    _s("c64", "Commodore 64", "c64,commodore 64", "d64 g64 t64"),
    _s("zxspectrum", "ZX Spectrum", "zxspectrum,zx spectrum,spectrum", "tzx z80"),
    _s("amstradcpc", "Amstrad CPC", "amstradcpc,cpc"),
    _s("msx", "MSX", "msx,msx1", "mx1"),
    _s("msx2", "MSX2", "msx2", "mx2"),
    _s("x68000", "Sharp X68000", "x68000"),
    _s("pc98", "PC-98", "pc98,pc-98"),
    _s("dos", "DOS", "dos,pc,ibm pc"),
    _s("colecovision", "ColecoVision", "colecovision,coleco", "col cv"),
    _s("intellivision", "Intellivision", "intellivision,intv", "int itv"),
    _s("vectrex", "Vectrex", "vectrex", "vec"),
    _s("odyssey2", "Odyssey 2 / Videopac", "odyssey2,o2em,videopac"),
    _s("channelf", "Channel F", "channelf,channel f"),
    _s("supervision", "Supervision", "supervision", "sv"),
    _s("arduboy", "Arduboy", "arduboy"),
    _s("pico8", "PICO-8", "pico8,pico-8", "p8"),
    _s("tic80", "TIC-80", "tic80,tic-80", "tic"),
    _s("scummvm", "ScummVM", "scummvm"),
    _s("mame", "MAME", "mame,arcade,mame-advmame,mame2003,mame2003-plus,mame2010,mame-libretro"),
    _s("fbneo", "FinalBurn Neo", "fbneo,fba,fbalpha,finalburn neo,finalburnn"),
    _s("cps1", "Capcom CPS-1", "cps1,cps"),
    _s("cps2", "Capcom CPS-2", "cps2"),
    _s("cps3", "Capcom CPS-3", "cps3"),
)  # fmt: skip

BY_KEY = {s.key: s for s in SYSTEMS}

_MAKERS = (
    r"^(?:nintendo|sega|sony|atari|nec|snk|bandai|microsoft|commodore|coleco|mattel|gce)\s*-\s*"
)


def _fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().casefold()
    return re.sub(r"[\s_]+", " ", text).strip()


_BY_FOLDER = {_fold(f): s.key for s in SYSTEMS for f in (s.key, s.name, *s.folders)}
_BY_EXT: dict[str, str] = {}
for _system in SYSTEMS:
    for _ext in _system.exts:
        if _ext in _BY_EXT:
            raise RuntimeError(f"Extension {_ext} is claimed by two systems")
        _BY_EXT[_ext] = _system.key


@lru_cache(maxsize=4096)
def from_folder(name: str) -> str | None:
    """Match one folder name, including No-Intro and Redump style names."""
    plain = _fold(name)
    for candidate in (plain, _fold(re.sub(r"\s*[\(\[].*$", "", plain))):
        if candidate in _BY_FOLDER:
            return _BY_FOLDER[candidate]
        short = re.sub(_MAKERS, "", candidate)
        if short in _BY_FOLDER:
            return _BY_FOLDER[short]
    return None


def detect(rel_path: str, ext: str, library_name: str = "") -> str | None:
    """Best guess for one file: nearest matching folder, then extension, then library name."""
    for folder in reversed(rel_path.split("/")[:-1]):
        if found := from_folder(folder):
            return found
    return _BY_EXT.get(ext) or (from_folder(library_name) if library_name else None)
