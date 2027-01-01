"""Multimodal visual inspection for engineering drawings, PDFs, and images.

Closes the #1 gap between text-only harnesses and top PLE competitors:
- Safely inspects PNG/JPEG/WEBP/GIF images or renders a PDF page inside the
  task container (using pdftoppm, pypdfium2, or gs — whichever is installed).
- Transports image bytes over ``session.read_file`` (the protocol's 10 MB
  path), never over exec stdout: the evaluator head/tail-clips exec output
  at ~100 KB, which would silently destroy the base64 of any real drawing.
  ``session.exec`` is used only for the small render-metadata JSON and to
  render a PDF page into a container-side temp file, and the ``truncated``
  flag is checked before parsing.
- Validates file paths against flag injection, enforces magic-byte checks,
  caps decoded image size to protect token budgets, and caches results.
- Produces OpenAI-compatible ``image_url`` data-URI blocks that ``spark.llm``
  automatically falls back from if an endpoint rejects multimodal input.
"""

import asyncio
import base64
import json
import os
import re
import shlex

import taskbridge

from .pngcrop import crop_png

IMAGE_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".webp": "image/webp", ".gif": "image/gif"}
MAX_IMAGE_BYTES = 2 * 1024 * 1024  # 2 MiB raw image cap per inspection
MAX_CACHE_ITEMS = 24
# Gateways downscale larger images anyway, and reject them in bulk requests.
MAX_IMAGE_SIDE = 2000
MAX_IMAGES_PER_TURN = 4
DEFAULT_DPI = 150
MIN_DPI = 72
MAX_DPI = 300

_CACHE = {}


def _safe_qpath(path):
    """Quotes a path safely for POSIX shells, blocking leading-dash options."""
    p = str(path or "").strip()
    if not p or "\x00" in p:
        raise ValueError("invalid empty or null-containing path")
    if p.startswith("-"):
        p = "./" + p
    return shlex.quote(p)


def _check_magic(data, mime):
    """Validates leading magic bytes match the claimed image MIME type."""
    if mime == "image/png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if mime == "image/jpeg":
        return data.startswith(b"\xff\xd8\xff")
    if mime == "image/gif":
        return data.startswith((b"GIF87a", b"GIF89a"))
    if mime == "image/webp":
        return len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    return False


def _image_dimensions(data, mime):
    """Best-effort stdlib header parse for PNG/GIF dimensions (no PIL required)."""
    if mime == "image/png" and len(data) >= 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
        w = int.from_bytes(data[16:20], "big")
        h = int.from_bytes(data[20:24], "big")
        return w, h
    if mime == "image/gif" and len(data) >= 10:
        w = int.from_bytes(data[6:8], "little")
        h = int.from_bytes(data[8:10], "little")
        return w, h
    return None, None


def _clamp_int(val, lo, hi, default):
    try:
        n = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def make_image_block(b64_data, mime="image/png"):
    """Builds an OpenAI-compatible multimodal content block."""
    return {
        "type": "image_url",
        "image_url": {
            "url": f"data:{mime};base64,{b64_data}",
            "detail": "high",
        },
    }


def clear_cache():
    """Clears the module-level visual inspection cache."""
    _CACHE.clear()


def _normalize_crop(crop):
    """Validates a normalized crop box ``[x0, y0, x1, y1]`` in ``[0, 1]``.

    Returns a 4-tuple of rounded floats ``(x0, y0, x1, y1)`` when valid,
    ``None`` when ``crop`` is omitted/empty, or raises ``ValueError`` for
    malformed boxes (out of bounds, inverted, or degenerate < 2% span).
    """
    if crop is None or crop == "" or crop == []:
        return None
    if isinstance(crop, str):
        try:
            crop = json.loads(crop)
        except ValueError as exc:
            raise ValueError(f"crop must be a 4-number list: {exc}") from exc
    if not isinstance(crop, (list, tuple)) or len(crop) != 4:
        raise ValueError("crop must be [x0, y0, x1, y1] in 0..1")
    vals = [float(v) for v in crop]
    if any(not (0.0 <= v <= 1.0) for v in vals):
        raise ValueError("crop coordinates must lie within [0, 1]")
    x0, y0, x1, y1 = vals
    if x1 - x0 < 0.02 or y1 - y0 < 0.02:
        raise ValueError("crop box width and height must each be >= 0.02")
    return tuple(round(v, 4) for v in (x0, y0, x1, y1))


def _container_render_script(path, page, dpi, crop=None):
    """Python script run inside the task container to render one PDF page.

    Prints a *small* JSON line only (render path, size, page count, text
    hint, or an error) — never image bytes: exec output is clipped by the
    evaluator, so the rendered PNG is fetched separately via
    ``session.read_file``.
    """
    payload = json.dumps({
        "path": path,
        "page": page,
        "dpi": dpi,
        "crop": list(crop) if crop else None,
    })
    return (
        "python3 - <<'PY'\n"
        "import json, os, shutil, subprocess, tempfile\n"
        f"cfg = json.loads({payload!r})\n"
        "p = os.path.abspath(cfg['path'])\n"
        "out = {'ok': False, 'path': p}\n"
        "pg, dpi = cfg['page'], cfg['dpi']\n"
        "tmp = tempfile.mkdtemp(prefix='spark_vis_')\n"
        "out['tmp_dir'] = tmp\n"
        "try:\n"
        "    if not os.path.isfile(p):\n"
        "        out['error'] = 'file not found'\n"
        "    else:\n"
        "        prefix = os.path.join(tmp, 'page')\n"
        "        png_path = None\n"
        "        page_pts = None\n"
        "        page_rot = 0\n"
        "        if shutil.which('pdfinfo'):\n"
        "            ir = subprocess.run(['pdfinfo', '--', p], capture_output=True, text=True, timeout=15)\n"
        "            for iln in (ir.stdout or '').splitlines():\n"
        "                low = iln.lower()\n"
        "                if low.startswith('pages:'):\n"
        "                    try: out['page_count'] = int(iln.split(':', 1)[1].strip())\n"
        "                    except ValueError: pass\n"
        "                elif low.startswith('page size:'):\n"
        "                    parts = iln.split(':', 1)[1].split()\n"
        "                    if len(parts) >= 3 and parts[1] == 'x':\n"
        "                        try: page_pts = (float(parts[0]), float(parts[2]))\n"
        "                        except ValueError: pass\n"
        "                elif low.startswith('page rot:'):\n"
        "                    try: page_rot = int(iln.split(':', 1)[1].strip()) % 360\n"
        "                    except ValueError: pass\n"
        "        native_cropped = False\n"
        "        if shutil.which('pdftoppm'):\n"
        "            cmd = ['pdftoppm', '-png', '-r', str(dpi), '-f', str(pg), '-l', str(pg), '-singlefile']\n"
        "            if cfg.get('crop') and page_pts and page_rot == 0:\n"
        "                cx0, cy0, cx1, cy1 = cfg['crop']\n"
        "                pw = page_pts[0] * dpi / 72.0\n"
        "                ph = page_pts[1] * dpi / 72.0\n"
        "                px = max(0, int(cx0 * pw))\n"
        "                py = max(0, int(cy0 * ph))\n"
        "                cw = max(1, int((cx1 - cx0) * pw))\n"
        "                ch = max(1, int((cy1 - cy0) * ph))\n"
        "                cmd += ['-x', str(px), '-y', str(py), '-W', str(cw), '-H', str(ch)]\n"
        "                native_cropped = True\n"
        "            cmd += ['--', p, prefix]\n"
        "            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)\n"
        "            cand = prefix + '.png'\n"
        "            if os.path.isfile(cand):\n"
        "                png_path = cand\n"
        "                if native_cropped: out['crop_applied'] = True\n"
        "        if png_path is None:\n"
        "            try:\n"
        "                import pypdfium2 as pdfium\n"
        "                doc = pdfium.PdfDocument(p)\n"
        "                out['page_count'] = len(doc)\n"
        "                if 1 <= pg <= len(doc):\n"
        "                    bmp = doc[pg - 1].render(scale=dpi / 72.0)\n"
        "                    cand = prefix + '.png'\n"
        "                    bmp.to_pil().save(cand)\n"
        "                    png_path = cand\n"
        "            except Exception:\n"
        "                pass\n"
        "        if png_path is None and shutil.which('gs'):\n"
        "            cand = prefix + '.png'\n"
        "            subprocess.run(['gs', '-q', '-dNOPAUSE', '-dBATCH', '-sDEVICE=png16m', f'-r{dpi}', f'-dFirstPage={pg}', f'-dLastPage={pg}', f'-sOutputFile={cand}', p], check=True, timeout=45)\n"
        "            if os.path.isfile(cand): png_path = cand\n"
        "        text_hint = ''\n"
        "        if shutil.which('pdftotext'):\n"
        "            r = subprocess.run(['pdftotext', '-f', str(pg), '-l', str(pg), '-layout', '--', p, '-'], capture_output=True, text=True, timeout=20)\n"
        "            text_hint = (r.stdout or '')[:1200]\n"
        "        if png_path and os.path.isfile(png_path) and cfg.get('crop') and not native_cropped:\n"
        "            x0, y0, x1, y1 = cfg['crop']\n"
        "            try:\n"
        "                from PIL import Image\n"
        "                with Image.open(png_path) as im:\n"
        "                    w, h = im.size\n"
        "                    box = (int(x0 * w), int(y0 * h), max(int(x0 * w) + 1, int(x1 * w)), max(int(y0 * h) + 1, int(y1 * h)))\n"
        "                    cropped = im.crop(box)\n"
        "                    crop_path = os.path.join(tmp, 'crop.png')\n"
        "                    cropped.save(crop_path)\n"
        "                    png_path = crop_path\n"
        "                    out['crop_applied'] = True\n"
        "            except Exception as cexc:\n"
        "                out['crop_applied'] = False\n"
        "                out['crop_warning'] = f'{type(cexc).__name__}: {cexc}'\n"
        "        if png_path and os.path.isfile(png_path):\n"
        "            out.update({'ok': True, 'render_path': png_path, 'size': os.path.getsize(png_path), 'text_hint': text_hint})\n"
        "        else:\n"
        "            out['error'] = 'no PDF renderer available (install pdftoppm/pypdfium2/gs)'\n"
        "            out['text_hint'] = text_hint\n"
        "except Exception as exc:\n"
        "    out['error'] = f'{type(exc).__name__}: {exc}'\n"
        "print(json.dumps(out))\n"
        "PY"
    )


def _parse_exec_json(res):
    """Parses the small JSON line printed by a container script.

    Args:
        res: The ``session.exec`` result dict.

    Returns:
        The parsed payload dict, or ``None`` when the output was clipped or
        unparsable (never guess from a truncated payload).
    """
    if res.get("timed_out"):
        return None
    if res.get("truncated"):
        return None  # exec output was clipped: the payload cannot be trusted
    raw_out = (res.get("output") or "").strip()
    try:
        return json.loads(raw_out.splitlines()[-1]) if raw_out else {}
    except (ValueError, IndexError):
        return None


def _build_result(raw_path, page, dpi, mime, raw_bytes, text_hint, page_count):
    """Assembles the common result contract from validated raw image bytes."""
    w, h = _image_dimensions(raw_bytes, mime)
    dim_note = f" {w}x{h}px" if w and h else ""
    hint = (text_hint or "").strip()
    pc = page_count
    if page is None:
        page_note = ""
    elif pc:
        page_note = f" page {page}/{pc} ({dpi} DPI)"
    else:
        page_note = f" page {page} ({dpi} DPI)"
    summary = (
        f"Visual loaded: {raw_path}{page_note} [{mime},{dim_note} "
        f"{len(raw_bytes):,} bytes]. Attached as image block for next turn."
    )
    if hint:
        summary += f"\n\nExtracted text preview:\n{hint[:1000]}"
    return {
        "ok": True,
        "path": raw_path,
        "page": page,
        "mime": mime,
        "width": w,
        "height": h,
        "size": len(raw_bytes),
        "summary": summary,
        "image_block": make_image_block(
            base64.b64encode(raw_bytes).decode("ascii"), mime
        ),
        "text_hint": hint,
    }


def _fail(raw_path, message, text_hint=""):
    """Builds the failure result dict."""
    extra = f"\nText excerpt:\n{text_hint}" if text_hint else ""
    return {"ok": False, "summary": f"inspect_visual failed for {raw_path}: {message}{extra}"}


async def inspect_visual(session, path, page=1, dpi=DEFAULT_DPI, force_refresh=False, crop=None):
    """Inspects an image or PDF page inside the task container.

    Image bytes travel over ``session.read_file`` (10 MB protocol path);
    ``session.exec`` only runs the small PDF-render script whose JSON
    metadata fits well inside the evaluator's exec-output clip.

    Args:
        session: Active ``taskbridge.Session``.
        path: Path to a PNG/JPEG/WEBP/GIF image or PDF file inside the container.
        page: 1-based page number for PDF files.
        dpi: Render DPI for PDF pages (clamped to 72..300).
        crop: Optional normalized box ``[x0, y0, x1, y1]`` in ``0..1`` to
            zoom into a drawing region, title block, or schedule table.
        force_refresh: Bypass the cache and re-read the file.

    Returns:
        A dict with ``ok``, ``summary``, ``mime``, ``width``, ``height``,
        ``image_block`` (OpenAI multimodal dict when valid), and ``text_hint``.
    """
    raw_path = str(path or "").strip()
    if not raw_path or "\x00" in raw_path:
        return {"ok": False, "summary": "inspect_visual error: invalid path"}
    ext = os.path.splitext(raw_path)[1].lower()
    if ext != ".pdf" and ext not in IMAGE_EXT:
        return {
            "ok": False,
            "summary": f"inspect_visual error: unsupported extension {ext!r}",
        }
    pg = _clamp_int(page, 1, 100000, 1)
    r_dpi = _clamp_int(dpi, MIN_DPI, MAX_DPI, DEFAULT_DPI)
    _safe_qpath(raw_path)  # early path sanity & dash guard
    try:
        norm_crop = _normalize_crop(crop)
    except ValueError as exc:
        return {"ok": False, "summary": f"inspect_visual error: {exc}"}
    sid = getattr(session, "task_id", None) or id(session)
    cache_key = (sid, raw_path, pg, r_dpi, norm_crop)
    if not force_refresh and cache_key in _CACHE:
        return _CACHE[cache_key]

    if ext != ".pdf":
        result = await _inspect_image(session, raw_path, ext, crop=norm_crop)
    else:
        result = await _inspect_pdf(session, raw_path, pg, r_dpi, crop=norm_crop)

    if not result.get("ok"):
        return result  # the file may exist, or the render work, next time
    if len(_CACHE) >= MAX_CACHE_ITEMS:
        oldest = next(iter(_CACHE))
        del _CACHE[oldest]
    _CACHE[cache_key] = result
    return result


_IMAGE_SCRIPT = """
import json, os, tempfile
cfg = json.loads(%r)
out = {'ok': False}
try:
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = 120000000
    with Image.open(cfg['path']) as src:
        src.load()
        im = src.convert('RGBA')
    w, h = im.size
    out['source'] = [w, h]
    if cfg['crop']:
        x0, y0, x1, y1 = cfg['crop']
        l, t = min(w - 1, int(x0 * w)), min(h - 1, int(y0 * h))
        im = im.crop((l, t, max(l + 1, int(x1 * w)), max(t + 1, int(y1 * h))))
    bg = Image.new('RGB', im.size, 'white')
    bg.paste(im, mask=im.getchannel('A'))
    im = bg
    side = cfg['max_side']
    tmp = tempfile.mkdtemp(prefix='spark_vis_')
    out['tmp_dir'] = tmp
    path = os.path.join(tmp, 'view.png')
    while True:
        view = im.copy()
        view.thumbnail((side, side), Image.LANCZOS)
        view.save(path)
        mime = 'image/png'
        if os.path.getsize(path) > cfg['max_bytes']:
            path = os.path.join(tmp, 'view.jpg')
            view.save(path, quality=85)
            mime = 'image/jpeg'
        if os.path.getsize(path) <= cfg['max_bytes'] or side <= 600:
            break
        side = int(side * 0.75)
    out.update({'ok': True, 'render_path': path, 'mime': mime})
except Exception as exc:
    out['error'] = f'{type(exc).__name__}: {exc}'
print(json.dumps(out))
"""


async def _transform_in_container(session, raw_path, crop):
    """Crops and downscales with the container's Pillow, if it has one."""
    cfg = json.dumps({"path": raw_path, "crop": list(crop) if crop else None,
                      "max_side": MAX_IMAGE_SIDE, "max_bytes": MAX_IMAGE_BYTES})
    payload = {}
    try:
        res = await session.exec("python3 - <<'PY'\n" + _IMAGE_SCRIPT % cfg + "PY")
        payload = _parse_exec_json(res) or {}
        if not payload.get("ok"):
            return None
        data = await session.read_file(payload["render_path"])
        mime = payload.get("mime", "image/png")
        if len(data) > MAX_IMAGE_BYTES or not _check_magic(data, mime):
            return None
        return data, mime
    except taskbridge.Cancelled:
        raise
    except Exception:  # pylint: disable=broad-exception-caught
        return None
    finally:
        tmp_dir = payload.get("tmp_dir") or ""
        if os.path.basename(tmp_dir).startswith("spark_vis_"):
            try:
                await session.exec(f"rm -rf {_safe_qpath(tmp_dir)}")
            except Exception:  # pylint: disable=broad-exception-caught  # nosec B110
                pass


async def _inspect_image(session, raw_path, ext, crop=None):
    """Reads a container image, cropping and downscaling it when needed."""
    mime = IMAGE_EXT[ext]
    try:
        raw_bytes = await session.read_file(raw_path)
    except taskbridge.Cancelled:
        raise
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # The file may exceed the 10 MB read cap but still shrink in place.
        shrunk = await _transform_in_container(session, raw_path, crop)
        if shrunk is None:
            return _fail(raw_path, f"{type(exc).__name__}: {exc}")
        return _image_result(raw_path, shrunk, crop, None)
    if not raw_bytes:
        return _fail(raw_path, "file is empty")
    too_big = len(raw_bytes) > MAX_IMAGE_BYTES
    if not _check_magic(raw_bytes, mime):
        if too_big:
            return _too_big(raw_path, raw_bytes)
        return _fail(raw_path, f"magic bytes do not match {mime}")
    w, h = _image_dimensions(raw_bytes, mime)
    large = bool(w and h and max(w, h) > MAX_IMAGE_SIDE)
    if not (crop or too_big or large):
        return _build_result(raw_path, None, 0, mime, raw_bytes, "", None)

    view = await _transform_in_container(session, raw_path, crop)
    if view is None and mime == "image/png" and (crop or too_big):
        side = min(MAX_IMAGE_SIDE, max(w or 0, h or 0) or MAX_IMAGE_SIDE)
        try:
            for _ in range(4):
                data = await asyncio.to_thread(crop_png, raw_bytes, crop, side)
                if len(data) <= MAX_IMAGE_BYTES:
                    view = (data, mime)
                    break
                side = max(1, side // 2)
        except ValueError:
            view = None
    if view is not None:
        return _image_result(raw_path, view, crop, (w, h) if w else None)
    if too_big:
        return _too_big(raw_path, raw_bytes)
    built = _build_result(raw_path, None, 0, mime, raw_bytes, "", None)
    if crop:
        built["summary"] += " [crop skipped: no image library; full image shown]"
    return built


def _too_big(raw_path, raw_bytes):
    return _fail(
        raw_path,
        f"image size {len(raw_bytes):,} exceeds the "
        f"{MAX_IMAGE_BYTES:,}-byte inspection cap",
    )


def _image_result(raw_path, view, crop, source):
    data, mime = view
    built = _build_result(raw_path, None, 0, mime, data, "", None)
    if crop:
        built["crop"] = list(crop)
        built["summary"] += f" [crop={list(crop)}]"
    elif source:
        built["summary"] += (
            f" [downscaled from {source[0]}x{source[1]}px; pass crop to read"
            " small text at full resolution]"
        )
    return built


async def _inspect_pdf(session, raw_path, page, dpi, crop=None):
    """Renders one PDF page in the container and reads the PNG back."""
    render_dpi = dpi
    payload = None
    for attempt_dpi in (render_dpi, max(MIN_DPI, int(render_dpi * 0.6))):
        dpi = attempt_dpi
        res = await session.exec(_container_render_script(raw_path, page, attempt_dpi, crop=crop))
        payload = _parse_exec_json(res)
        if payload is None:
            return _fail(
                raw_path,
                "the render script output was clipped or unparsable",
            )
        if payload.get("ok") and payload.get("size", 0) > MAX_IMAGE_BYTES:
            payload["error"] = (
                f"rendered page too large ({payload['size']:,} bytes at"
                f" {attempt_dpi} DPI)"
            )
            payload["ok"] = False
            if attempt_dpi == render_dpi and payload.get("tmp_dir"):
                try:
                    await session.exec(f"rm -rf {_safe_qpath(payload['tmp_dir'])}")
                except taskbridge.Cancelled:
                    raise
                except Exception:  # pylint: disable=broad-exception-caught  # nosec B110
                    pass
            continue  # one automatic retry at a lower DPI
        break

    tmp_dir = payload.get("tmp_dir") or ""
    try:
        if not payload.get("ok"):
            msg = payload.get("error") or "unknown error"
            hint = payload.get("text_hint") or ""
            return _fail(raw_path, msg, hint)
        render_path = payload.get("render_path")
        if not render_path:
            return _fail(raw_path, "the renderer produced no output file")
        try:
            raw_bytes = await session.read_file(render_path)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            return _fail(raw_path, f"reading the rendered page failed ({type(exc).__name__}: {exc})")
        if len(raw_bytes) > MAX_IMAGE_BYTES:
            return _fail(
                raw_path,
                f"rendered page is {len(raw_bytes):,} bytes, over the"
                f" {MAX_IMAGE_BYTES:,}-byte cap; try a lower dpi",
                payload.get("text_hint") or "",
            )
        if not _check_magic(raw_bytes, "image/png"):
            return _fail(raw_path, "the rendered page is not a valid PNG")
        built = _build_result(
            raw_path, page, dpi, "image/png", raw_bytes,
            payload.get("text_hint") or "", payload.get("page_count"),
        )
        if crop:
            if payload.get("crop_applied"):
                built["crop"] = list(crop)
                built["summary"] += f" [crop={list(crop)}]"
            elif payload.get("crop_warning"):
                built["summary"] += f" [crop skipped: {payload['crop_warning']}]"
        return built
    finally:
        if tmp_dir:
            try:  # best-effort cleanup; /tmp in the container is ephemeral
                await session.exec(f"rm -rf {_safe_qpath(tmp_dir)}")
            # A failed `rm -rf` carries no information; the inspection result
            # above must not be masked by it.
            except Exception:  # pylint: disable=broad-exception-caught  # nosec B110
                pass
