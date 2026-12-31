"""Multimodal visual inspection for engineering drawings, PDFs, and images.

Closes the #1 gap between text-only harnesses and top PLE competitors:
- Safely inspects PNG/JPEG/WEBP/GIF images or renders a PDF page inside the
  task container (using pdftoppm, pypdfium2, or gs — whichever is installed).
- Validates file paths against flag injection, enforces magic-byte checks,
  caps decoded image size to protect token budgets, and caches results.
- Produces OpenAI-compatible ``image_url`` data-URI blocks that ``spark.llm``
  automatically falls back from if an endpoint rejects multimodal input.
"""

import base64
import json
import os
import re
import shlex

IMAGE_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
             ".webp": "image/webp", ".gif": "image/gif"}
MAX_IMAGE_BYTES = 2 * 1024 * 1024  # 2 MiB raw image cap per inspection
MAX_CACHE_ITEMS = 24
DEFAULT_DPI = 150
MIN_DPI = 72
MAX_DPI = 220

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


def _container_read_script(path, ext, page, dpi):
  """Python script run inside the task container to extract base64 image + text hint."""
  payload = json.dumps({
      "path": path,
      "ext": ext,
      "page": page,
      "dpi": dpi,
      "max_bytes": MAX_IMAGE_BYTES,
  })
  return (
      "python3 - <<'PY'\n"
      "import base64, json, os, shutil, subprocess, tempfile\n"
      f"cfg = json.loads({payload!r})\n"
      "p = os.path.abspath(cfg['path'])\n"
      "if not os.path.isfile(p):\n"
      "    print(json.dumps({'ok': False, 'error': 'file not found'})); raise SystemExit(0)\n"
      "ext = cfg['ext']\n"
      "out = {'ok': False, 'path': p, 'ext': ext}\n"
      "if ext != '.pdf':\n"
      "    sz = os.path.getsize(p)\n"
      "    if sz == 0 or sz > cfg['max_bytes']:\n"
      "        out['error'] = f'image size {sz} out of allowed bounds (1..{cfg[\"max_bytes\"]})'\n"
      "    else:\n"
      "        data = open(p, 'rb').read()\n"
      "        out.update({'ok': True, 'b64': base64.b64encode(data).decode(), 'size': sz})\n"
      "else:\n"
      "    pg, dpi = cfg['page'], cfg['dpi']\n"
      "    tmp = tempfile.mkdtemp(prefix='spark_vis_')\n"
      "    try:\n"
      "        prefix = os.path.join(tmp, 'page')\n"
      "        png_path = None\n"
      "        if shutil.which('pdfinfo'):\n"
      "            ir = subprocess.run(['pdfinfo', '--', p], capture_output=True, text=True, timeout=15)\n"
      "            for iln in (ir.stdout or '').splitlines():\n"
      "                if iln.lower().startswith('pages:'):\n"
      "                    try: out['page_count'] = int(iln.split(':', 1)[1].strip())\n"
      "                    except ValueError: pass\n"
      "                    break\n"
      "        if shutil.which('pdftoppm'):\n"
      "            subprocess.run(['pdftoppm', '-png', '-r', str(dpi), '-f', str(pg), '-l', str(pg), '-singlefile', '--', p, prefix], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)\n"
      "            cand = prefix + '.png'\n"
      "            if os.path.isfile(cand): png_path = cand\n"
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
      "        if png_path and os.path.isfile(png_path):\n"
      "            sz = os.path.getsize(png_path)\n"
      "            if sz > cfg['max_bytes']:\n"
      "                out['error'] = f'rendered page too large ({sz} bytes); try lower dpi'\n"
      "            else:\n"
      "                data = open(png_path, 'rb').read()\n"
      "                out.update({'ok': True, 'b64': base64.b64encode(data).decode(), 'size': sz, 'mime': 'image/png', 'text_hint': text_hint})\n"
      "        else:\n"
      "            out['error'] = 'no PDF renderer available (install pdftoppm/pypdfium2/gs)'\n"
      "            out['text_hint'] = text_hint\n"
      "    except Exception as exc:\n"
      "        out['error'] = f'{type(exc).__name__}: {exc}'\n"
      "    finally:\n"
      "        shutil.rmtree(tmp, ignore_errors=True)\n"
      "print(json.dumps(out))\n"
      "PY"
  )


async def inspect_visual(session, path, page=1, dpi=DEFAULT_DPI, force_refresh=False):
  """Inspects an image or PDF page inside the task container.

  Args:
    session: Active ``taskbridge.Session``.
    path: Path to a PNG/JPEG/WEBP/GIF image or PDF file inside the container.
    page: 1-based page number for PDF files.
    dpi: Render DPI for PDF pages (clamped to 72..220).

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
  pg = _clamp_int(page, 1, 500, 1)
  r_dpi = _clamp_int(dpi, MIN_DPI, MAX_DPI, DEFAULT_DPI)
  _safe_qpath(raw_path)  # early path sanity & dash guard
  sid = getattr(session, "task_id", None) or id(session)
  cache_key = (sid, raw_path, pg, r_dpi)
  if not force_refresh and cache_key in _CACHE:
    return _CACHE[cache_key]

  script = _container_read_script(raw_path, ext, pg, r_dpi)
  res = await session.exec(script)
  raw_out = (res.get("output") or "").strip()
  try:
    payload = json.loads(raw_out.splitlines()[-1]) if raw_out else {}
  except (ValueError, IndexError):
    return {"ok": False, "summary": f"inspect_visual parse error: {raw_out[:200]}"}

  if not payload.get("ok"):
    msg = payload.get("error") or "unknown error"
    hint = payload.get("text_hint") or ""
    extra = f"\nText excerpt (page {pg}):\n{hint}" if hint else ""
    return {"ok": False, "summary": f"inspect_visual failed for {raw_path}: {msg}{extra}"}

  mime = payload.get("mime") or IMAGE_EXT.get(ext, "image/png")
  b64 = payload.get("b64") or ""
  try:
    raw_bytes = base64.b64decode(b64, validate=True)
  except Exception:  # pylint: disable=broad-exception-caught
    return {"ok": False, "summary": "inspect_visual error: corrupt base64 payload"}

  if not _check_magic(raw_bytes, mime):
    return {
        "ok": False,
        "summary": f"inspect_visual error: magic bytes do not match {mime}",
    }

  w, h = _image_dimensions(raw_bytes, mime)
  dim_note = f" {w}x{h}px" if w and h else ""
  hint = (payload.get("text_hint") or "").strip()
  pc = payload.get("page_count")
  page_note = f" page {pg}/{pc} ({r_dpi} DPI)" if (ext == ".pdf" and pc) else (f" page {pg} ({r_dpi} DPI)" if ext == ".pdf" else "")
  summary = (
      f"Visual loaded: {raw_path}{page_note} [{mime},{dim_note} "
      f"{len(raw_bytes):,} bytes]. Attached as image block for next turn."
  )
  if hint:
    summary += f"\n\nExtracted text preview:\n{hint[:1000]}"

  result = {
      "ok": True,
      "path": raw_path,
      "page": pg,
      "mime": mime,
      "width": w,
      "height": h,
      "size": len(raw_bytes),
      "summary": summary,
      "image_block": make_image_block(b64, mime),
      "text_hint": hint,
  }
  if len(_CACHE) >= MAX_CACHE_ITEMS:
    oldest = next(iter(_CACHE))
    del _CACHE[oldest]
  _CACHE[cache_key] = result
  return result
