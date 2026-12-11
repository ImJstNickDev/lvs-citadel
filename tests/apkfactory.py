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


def manifest(package: str, version_code: int, version_name: str) -> bytes:
    # resource-map entries align with the first string indexes
    strings = ["versionCode", "versionName", "package", "manifest", package, version_name]
    pool = _string_pool(strings)
    resmap = struct.pack("<HHI", 0x0180, 8, 16) + struct.pack("<II", 0x0101021B, 0x0101021C)
    attrs = [
        (2, 4, 0x03, 4),                       # package="..." (string)
        (0, 0xFFFFFFFF, 0x10, version_code),   # versionCode (int)
        (1, 5, 0x03, 5),                       # versionName (string)
    ]
    body = struct.pack("<IIHHHHHH", 0xFFFFFFFF, 3, 20, 20, len(attrs), 0, 0, 0)
    for name, raw, dtype, data in attrs:
        body += struct.pack("<IIIHBBI", 0xFFFFFFFF, name, raw, 8, 0, dtype, data)
    elem = struct.pack("<HHIII", 0x0102, 16, 16 + len(body), 1, 0xFFFFFFFF) + body
    content = pool + resmap + elem
    return struct.pack("<HHI", 0x0003, 8, 8 + len(content)) + content


def apk(package: str, version_code: int, version_name: str = "1.0", extra: bytes = b"",
        files: dict[str, bytes] | None = None) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("AndroidManifest.xml", manifest(package, version_code, version_name))
        z.writestr("classes.dex", b"dex\n035\0" + extra)
        for name, data in (files or {}).items():
            z.writestr(name, data)
    return out.getvalue()
