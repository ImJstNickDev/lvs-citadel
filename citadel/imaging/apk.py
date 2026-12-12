"""Minimal APK reader: package name and version from the binary AndroidManifest.xml, native libraries."""
import struct
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

RES_STRING_POOL = 0x0001
RES_XML = 0x0003
RES_XML_START_ELEMENT = 0x0102
RES_XML_RESOURCE_MAP = 0x0180
UTF8_FLAG = 0x100
ATTR_VERSION_CODE = 0x0101021B
ATTR_VERSION_NAME = 0x0101021C
ATTR_EXTRACT_NATIVE_LIBS = 0x010104EA
TYPE_INT_BOOLEAN = 0x12
TYPE_STRING = 0x03
TYPE_INT_DEC = 0x10
TYPE_INT_HEX = 0x11


class ApkError(ValueError):
    pass


@dataclass(frozen=True)
class ApkInfo:
    package: str
    version_code: int
    version_name: str


def _strings(buf: bytes, off: int) -> list[str]:
    _, header_size, _, count, _, flags, strings_start, _ = struct.unpack_from("<HHIIIIII", buf, off)
    utf8 = bool(flags & UTF8_FLAG)
    out = []
    for i in range(count):
        (rel,) = struct.unpack_from("<I", buf, off + header_size + 4 * i)
        p = off + strings_start + rel
        if utf8:
            p += 2 if buf[p] & 0x80 else 1                     # UTF-16 length, unused
            n = buf[p]
            if n & 0x80:
                n = ((n & 0x7F) << 8) | buf[p + 1]
                p += 2
            else:
                p += 1
            out.append(buf[p:p + n].decode("utf-8", "replace"))
        else:
            (n,) = struct.unpack_from("<H", buf, p)
            p += 2
            if n & 0x8000:
                (lo,) = struct.unpack_from("<H", buf, p)
                n = ((n & 0x7FFF) << 16) | lo
                p += 2
            out.append(buf[p:p + 2 * n].decode("utf-16-le", "replace"))
    return out


def parse_manifest(buf: bytes) -> ApkInfo:
    try:
        typ, header_size, size = struct.unpack_from("<HHI", buf, 0)
    except struct.error as e:
        raise ApkError("not a binary manifest") from e
    if typ != RES_XML:
        raise ApkError("not a binary manifest")
    strings: list[str] = []
    resmap: list[int] = []
    off = header_size
    while off + 8 <= min(size, len(buf)):
        ctype, chs, csize = struct.unpack_from("<HHI", buf, off)
        if csize < 8:
            raise ApkError("corrupt manifest")
        if ctype == RES_STRING_POOL:
            strings = _strings(buf, off)
        elif ctype == RES_XML_RESOURCE_MAP:
            resmap = list(struct.unpack_from(f"<{(csize - chs) // 4}I", buf, off + chs))
        elif ctype == RES_XML_START_ELEMENT:
            _, name, attr_start, attr_size, attr_count = struct.unpack_from("<IIHHH", buf, off + chs)
            if strings[name] != "manifest":
                raise ApkError("first element is not <manifest>")
            attrs: dict = {}
            for i in range(attr_count):
                a = off + chs + attr_start + i * attr_size
                _, aname, raw, _, _, dtype, data = struct.unpack_from("<IIIHBBI", buf, a)
                key = resmap[aname] if aname < len(resmap) else strings[aname]
                if dtype == TYPE_STRING:
                    attrs[key] = strings[data]
                elif dtype in (TYPE_INT_DEC, TYPE_INT_HEX):
                    attrs[key] = data
                elif raw != 0xFFFFFFFF:
                    attrs[key] = strings[raw]
            package = attrs.get("package")
            code = attrs.get(ATTR_VERSION_CODE, attrs.get("versionCode"))
            if not isinstance(package, str) or not isinstance(code, int):
                raise ApkError("manifest without package or versionCode")
            name = attrs.get(ATTR_VERSION_NAME, attrs.get("versionName", ""))
            return ApkInfo(package, code, name if isinstance(name, str) else "")
        off += csize
    raise ApkError("no <manifest> element")


def read(path) -> ApkInfo:
    try:
        with zipfile.ZipFile(path) as z:
            return parse_manifest(z.read("AndroidManifest.xml"))
    except (zipfile.BadZipFile, KeyError) as e:
        raise ApkError("not an APK") from e


# APK ABI folder -> instruction-set folder of a system app (<app dir>/lib/<isa>/), best first.
# The TB-8505F runs arm64 with 32-bit support.
ABIS = (("arm64-v8a", "arm64"), ("armeabi-v7a", "arm"), ("armeabi", "arm"))


def extract_native_libs(path, dest) -> str | None:
    """Writes the APK's native libraries for the best ABI into `dest`; returns the ISA or None.

    A preinstalled (system) app is not extracted by the package manager: Android derives its ABI
    from <app dir>/lib/<isa>/ and loads the libraries from there.
    """
    dest = Path(dest)
    with zipfile.ZipFile(path) as z:
        names = [n for n in z.namelist() if n.startswith("lib/") and n.endswith(".so")]
        for abi, isa in ABIS:
            libs = [n for n in names if PurePosixPath(n).parent == PurePosixPath("lib", abi)]
            if not libs:
                continue
            dest.mkdir(parents=True, exist_ok=True)
            for n in libs:
                (dest / PurePosixPath(n).name).write_bytes(z.read(n))
            return isa
    return None


def _attrs_of(buf: bytes, tag: str) -> dict | None:
    """The attributes of the first <tag> element of a binary manifest (resource ids as keys
    where the resource map has them), None if there is none."""
    _, header_size, size = struct.unpack_from("<HHI", buf, 0)
    strings: list[str] = []
    resmap: list[int] = []
    off = header_size
    while off + 8 <= min(size, len(buf)):
        ctype, chs, csize = struct.unpack_from("<HHI", buf, off)
        if csize < 8:
            raise ApkError("corrupt manifest")
        if ctype == RES_STRING_POOL:
            strings = _strings(buf, off)
        elif ctype == RES_XML_RESOURCE_MAP:
            resmap = list(struct.unpack_from(f"<{(csize - chs) // 4}I", buf, off + chs))
        elif ctype == RES_XML_START_ELEMENT:
            _, name, attr_start, attr_size, attr_count = struct.unpack_from("<IIHHH", buf, off + chs)
            if strings[name] == tag:
                attrs: dict = {}
                for i in range(attr_count):
                    a = off + chs + attr_start + i * attr_size
                    _, aname, raw, _, _, dtype, data = struct.unpack_from("<IIIHBBI", buf, a)
                    key = resmap[aname] if aname < len(resmap) else strings[aname]
                    attrs[key] = (dtype, data, strings[raw] if raw != 0xFFFFFFFF else None)
                return attrs
        off += csize
    return None


def libs_in_place(path) -> str | None:
    """The ISA whose libraries Android can load straight from this APK, else None: the app asks
    not to extract them (extractNativeLibs="false") and every library of its best ABI is stored
    uncompressed at a 4096-byte boundary (zipalign -p), as the loader maps them from the APK."""
    with zipfile.ZipFile(path) as z, open(path, "rb") as f:
        try:
            app = _attrs_of(z.read("AndroidManifest.xml"), "application") or {}
        except (KeyError, struct.error, IndexError):
            return None
        flag = app.get(ATTR_EXTRACT_NATIVE_LIBS)
        if not flag or flag[0] != TYPE_INT_BOOLEAN or flag[1] != 0:
            return None
        infos = [i for i in z.infolist() if i.filename.startswith("lib/") and i.filename.endswith(".so")]
        for abi, isa in ABIS:
            libs = [i for i in infos if PurePosixPath(i.filename).parent == PurePosixPath("lib", abi)]
            if not libs:
                continue
            for i in libs:
                if i.compress_type != zipfile.ZIP_STORED:
                    return None
                f.seek(i.header_offset + 26)
                name_len, extra_len = struct.unpack("<HH", f.read(4))
                if (i.header_offset + 30 + name_len + extra_len) % 4096:
                    return None
            return isa
    return None
