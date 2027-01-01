"""Keeps a valid copy of each deliverable across a fix round.

Before a fix round the harness copies the deliverables that pass the
structural checks. Afterwards, any of them that is gone, empty, or
structurally broken gets its earlier content back. A valid rewrite is
always kept.
"""

import os

import taskbridge

from . import verify

MAX_FILES = 20
MAX_TOTAL_BYTES = 40_000_000


async def _broken(session, path):
    """Whether `path` is missing, empty, or fails a hard format check."""
    status = (await verify._stat(session, [path]))[path][0]  # pylint: disable=protected-access
    if status in ("missing", "empty"):
        return True
    if status != "ok":
        return None
    gaps = await verify._check_format(session, path, recalc=False)  # pylint: disable=protected-access
    return any(g.startswith("format:") and not verify._soft_format(g)  # pylint: disable=protected-access
               for g in gaps)


async def take(session, paths):
    """Returns ``{path: bytes}`` for the deliverables that are valid now."""
    saved, total = {}, 0
    paths = list(dict.fromkeys(os.path.normpath(p) for p in paths))[:MAX_FILES]
    if not paths:
        return saved
    try:
        status = await verify._stat(session, paths)  # pylint: disable=protected-access
        for path in paths:
            state, size = status.get(path, ("unknown", 0))
            if state != "ok" or size > 10_000_000 or total + size > MAX_TOTAL_BYTES:
                continue
            if await _broken(session, path) is not False:
                continue
            data = await session.read_file(path)
            saved[path] = data
            total += len(data)
    except taskbridge.Cancelled:
        raise
    except Exception:  # pylint: disable=broad-exception-caught
        return saved
    return saved


async def restore(session, saved, may_delete=False):
    """Puts back saved files that broke since; returns their paths.

    With `may_delete`, a removed file stays removed: paths only the plan
    guessed may be dropped on purpose.
    """
    restored = []
    for path, data in (saved or {}).items():
        try:
            if may_delete and (await verify._stat(session, [path]))[path][0] == "missing":  # pylint: disable=protected-access
                continue
            if await _broken(session, path):
                await session.write_file(path, data)
                restored.append(path)
        except taskbridge.Cancelled:
            raise
        except Exception:  # pylint: disable=broad-exception-caught  # nosec B112
            continue
    return restored


async def inspect(session, paths, required=()):
    """Structural findings for `paths`; None when they could not be read.

    A missing file counts only when it is in `required`.
    """
    paths = list(dict.fromkeys(os.path.normpath(p) for p in paths))[:MAX_FILES]
    required = {os.path.normpath(p) for p in required}
    found = []
    try:
        status = await verify._stat(session, paths)  # pylint: disable=protected-access
        for path in paths:
            state = status.get(path, ("unknown", 0))[0]
            if state == "unknown":
                return None
            if state == "empty" or (state == "missing" and path in required):
                found.append(f"{state}: {path}")
            elif state == "ok":
                gaps = await verify._check_format(session, path, recalc=False)  # pylint: disable=protected-access
                found += [g for g in gaps if not verify._soft_format(g)]  # pylint: disable=protected-access
    except taskbridge.Cancelled:
        raise
    except Exception:  # pylint: disable=broad-exception-caught
        return None
    return found
