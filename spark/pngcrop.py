"""Standard-library PNG cropping and downscaling.

Some task containers ship neither Pillow nor any other image library, so
the harness crops PNG drawings itself. Supports 8-bit non-interlaced
greyscale, RGB, palette, and alpha images.
"""

import struct
import zlib

SIGNATURE = b"\x89PNG\r\n\x1a\n"
CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
MAX_PIXELS = 40_000_000


def _chunks(data):
    pos = 8
    while pos + 8 <= len(data):
        size, kind = struct.unpack(">I4s", data[pos:pos + 8])
        yield kind, data[pos + 8:pos + 8 + size]
        pos += size + 12


def _chunk(kind, body):
    return (struct.pack(">I", len(body)) + kind + body
            + struct.pack(">I", zlib.crc32(kind + body)))


def _unfilter(kind, row, prev, bpp):
    if kind == 0:
        return row
    if kind == 2:
        return bytearray((a + b) & 255 for a, b in zip(row, prev))
    if kind == 1:
        for i in range(bpp, len(row)):
            row[i] = (row[i] + row[i - bpp]) & 255
    elif kind == 3:
        for i in range(len(row)):
            left = row[i - bpp] if i >= bpp else 0
            row[i] = (row[i] + ((left + prev[i]) >> 1)) & 255
    elif kind == 4:
        for i in range(len(row)):
            a = row[i - bpp] if i >= bpp else 0
            b = prev[i]
            c = prev[i - bpp] if i >= bpp else 0
            pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - c - c)
            pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
            row[i] = (row[i] + pred) & 255
    else:
        raise ValueError(f"unknown PNG filter {kind}")
    return row


def crop_png(data, crop=None, max_side=2000):
    """Returns a PNG of the normalized ``crop`` box, at most ``max_side`` px.

    Raises ``ValueError`` for unsupported or malformed images.
    """
    if not data.startswith(SIGNATURE):
        raise ValueError("not a PNG")
    header, extra, idat = None, [], []
    for kind, body in _chunks(data):
        if kind == b"IHDR":
            header = body
        elif kind == b"IDAT":
            idat.append(body)
        elif kind in (b"PLTE", b"tRNS"):
            extra.append(_chunk(kind, body))
    if not header or len(header) != 13:
        raise ValueError("missing PNG header")
    w, h, depth, ctype, _, _, interlace = struct.unpack(">IIBBBBB", header)
    if depth != 8 or ctype not in CHANNELS or interlace:
        raise ValueError("unsupported PNG encoding")
    if not w or not h or w * h > MAX_PIXELS:
        raise ValueError("unsupported PNG dimensions")
    bpp = CHANNELS[ctype]
    stride = w * bpp
    x0, y0, x1, y1 = crop or (0.0, 0.0, 1.0, 1.0)
    left, top = min(w - 1, int(x0 * w)), min(h - 1, int(y0 * h))
    right = max(left + 1, min(w, int(x1 * w)))
    bottom = max(top + 1, min(h, int(y1 * h)))
    step = max(1, -(-max(right - left, bottom - top) // max_side))
    try:
        raw = zlib.decompressobj().decompress(b"".join(idat), (stride + 1) * bottom)
    except zlib.error as exc:
        raise ValueError(f"corrupt PNG data: {exc}") from exc
    if len(raw) < (stride + 1) * bottom:
        raise ValueError("truncated PNG data")
    # Filters only depend on pixels to the left, so stop at the crop edge.
    need = right * bpp
    prev = bytearray(need)
    out = bytearray()
    rows = 0
    for y in range(bottom):
        off = y * (stride + 1)
        prev = _unfilter(raw[off], bytearray(raw[off + 1:off + 1 + need]), prev, bpp)
        if y >= top and (y - top) % step == 0:
            line = prev[left * bpp:]
            if step > 1:
                sampled = bytearray(len(range(0, right - left, step)) * bpp)
                for ch in range(bpp):
                    sampled[ch::bpp] = line[ch::bpp * step]
                line = sampled
            out += b"\x00" + line
            rows += 1
    cols = len(range(left, right, step))
    ihdr = struct.pack(">IIBBBBB", cols, rows, 8, ctype, 0, 0, 0)
    return (SIGNATURE + _chunk(b"IHDR", ihdr) + b"".join(extra)
            + _chunk(b"IDAT", zlib.compress(bytes(out), 6)) + _chunk(b"IEND", b""))
