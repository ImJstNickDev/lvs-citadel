"""Builds minimal APKs (a zip with a binary AndroidManifest.xml) for the tests."""
import io
import struct
import zipfile


def _string_pool(strings: list[str]) -> bytes:
    data, offsets = b"", []
    for s in strings:
        offsets.append(len(data))
        enc = s.encode("utf-16-le")
        data += struct.pack("<H", len(s)) + enc + b"\x00\x00"
    data += b"\x00" * (-len(data) % 4)
    header_size = 28
    strings_start = header_size + 4 * len(strings)
    size = strings_start + len(data)
    return struct.pack("<HHIIIIII", 0x0001, header_size, size, len(strings), 0, 0, strings_start, 0) + \
        b"".join(struct.pack("<I", o) for o in offsets) + data


def manifest(package: str, version_code: int, version_name: str, extract_libs: bool | None = None) -> bytes:
    # resource-map entries align with the first string indexes
    strings = ["versionCode", "versionName", "extractNativeLibs", "package", "manifest", package, version_name,
               "application"]
    pool = _string_pool(strings)
    resmap = struct.pack("<HHI", 0x0180, 8, 20) + struct.pack("<III", 0x0101021B, 0x0101021C, 0x010104EA)
    attrs = [
        (3, 5, 0x03, 5),                       # package="..." (string)
        (0, 0xFFFFFFFF, 0x10, version_code),   # versionCode (int)
        (1, 6, 0x03, 6),                       # versionName (string)
    ]

    def element(name: int, attrs) -> bytes:
        body = struct.pack("<IIHHHHHH", 0xFFFFFFFF, name, 20, 20, len(attrs), 0, 0, 0)
        for aname, raw, dtype, data in attrs:
            body += struct.pack("<IIIHBBI", 0xFFFFFFFF, aname, raw, 8, 0, dtype, data)
        return struct.pack("<HHIII", 0x0102, 16, 16 + len(body), 1, 0xFFFFFFFF) + body

    content = pool + resmap + element(4, attrs)
    if extract_libs is not None:               # <application android:extractNativeLibs="...">
        content += element(7, [(2, 0xFFFFFFFF, 0x12, 0xFFFFFFFF if extract_libs else 0)])
    return struct.pack("<HHI", 0x0003, 8, 8 + len(content)) + content


def apk(package: str, version_code: int, version_name: str = "1.0", extra: bytes = b"",
        files: dict[str, bytes] | None = None, extract_libs: bool | None = None,
        stored: dict[str, bytes] | None = None, align: int = 4096) -> bytes:
    """stored: files kept uncompressed, their data at an `align` boundary (as zipalign -p)."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("AndroidManifest.xml", manifest(package, version_code, version_name, extract_libs))
        z.writestr("classes.dex", b"dex\n035\0" + extra)
        for name, data in (files or {}).items():
            z.writestr(name, data)
        for name, data in (stored or {}).items():
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_STORED
            base = out.tell() + 30 + len(name.encode()) + 4
            info.extra = struct.pack("<HH", 0xD935, -base % align) + b"\0" * (-base % align)
            z.writestr(info, data)
    return out.getvalue()
