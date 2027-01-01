"""Raster drawings can be cropped, downscaled, and bounded in context."""

import asyncio
import base64
import struct
import zlib

from conftest import FakeSession

from spark import context, pngcrop, vision


def _png(w, h, filt=0):
    rows, prev = b"", bytes(w * 3)
    for y in range(h):
        row = bytes((x * 7 + y * 13 + c * 50) & 255 for x in range(w) for c in range(3))
        enc = bytearray()
        for i, v in enumerate(row):
            a = row[i - 3] if i >= 3 else 0
            b = prev[i]
            c = prev[i - 3] if i >= 3 else 0
            p = a + b - c
            paeth = min((abs(p - a), 0, a), (abs(p - b), 1, b), (abs(p - c), 2, c))[2]
            enc.append((v - (0, a, b, (a + b) // 2, paeth)[filt]) & 255)
        rows += bytes([filt]) + enc
        prev = row
    return (pngcrop.SIGNATURE + pngcrop._chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + pngcrop._chunk(b"IDAT", zlib.compress(rows)) + pngcrop._chunk(b"IEND", b""))


def _pixels(data):
    return zlib.decompress(dict(pngcrop._chunks(data))[b"IDAT"])


def _no_pillow(tmp_path):
    class NoPillow(FakeSession):
        async def exec(self, command, timeout_sec=120):
            return {"exit_code": 0, "output": '{"ok": false}', "truncated": False, "timed_out": False}
    return NoPillow(workdir=tmp_path)


def test_crop_decodes_every_filter():
    expected = _pixels(pngcrop.crop_png(_png(20, 10), (0.5, 0.5, 1.0, 1.0)))
    assert expected[1:4] == bytes((10 * 7 + 5 * 13 + c * 50) & 255 for c in range(3))
    for filt in range(1, 5):
        assert _pixels(pngcrop.crop_png(_png(20, 10, filt), (0.5, 0.5, 1.0, 1.0))) == expected


def test_inspect_image_applies_crop(tmp_path):
    vision.clear_cache()
    (tmp_path / "sheet.png").write_bytes(_png(40, 20, 4))
    for sess in (_no_pillow(tmp_path), FakeSession(workdir=tmp_path)):
        res = asyncio.run(vision.inspect_visual(sess, "sheet.png", crop="[0,0,0.5,0.5]", force_refresh=True))
        assert res["ok"] and (res["width"], res["height"]) == (20, 10)
        assert res["crop"] == [0.0, 0.0, 0.5, 0.5]
        raw = base64.b64decode(res["image_block"]["image_url"]["url"].split(",", 1)[1])
        assert vision._image_dimensions(raw, "image/png") == (20, 10)


def test_oversized_png_is_downscaled(tmp_path, monkeypatch):
    vision.clear_cache()
    data = _png(120, 120)
    (tmp_path / "big.png").write_bytes(data)
    monkeypatch.setattr(vision, "MAX_IMAGE_BYTES", len(data) - 1)
    monkeypatch.setattr(vision, "crop_png", lambda d, c, s: pngcrop.crop_png(d, c, 60))
    res = asyncio.run(vision.inspect_visual(_no_pillow(tmp_path), "big.png", force_refresh=True))
    assert res["ok"] and res["width"] == 60 and "downscaled from 120x120px" in res["summary"]


def test_context_bounds_images():
    ctx = context.Context("s", "u")
    for _ in range(17):
        ctx.add({"role": "user", "content": [{"type": "text", "text": "x"}, vision.make_image_block("AA==")]})
    assert ctx.limit_images() == 9
    kept = [m for m in ctx.messages[2:] if m["content"][1]["type"] == "image_url"]
    assert len(kept) == 8 and kept[-1] is ctx.messages[-1]
    assert ctx.limit_images() == 0
