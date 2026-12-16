"""Crash-safe file writes.

Writing directly to the final path means a kill -9 / crash mid-write leaves a
truncated file that looks "complete" to a naive os.path.exists() check on the
next run. We write to a sibling temp file and rename it (atomic on the same
filesystem), so a file at its final path is *always* either fully-old or fully-new.
"""
import os
import uuid

import aiofiles

TMP_MARKER = ".tmp-"   # leftovers containing this are deleted before packaging


def _tmp_path(path):
    return f"{path}{TMP_MARKER}{os.getpid()}-{uuid.uuid4().hex[:8]}"


async def atomic_write(path, content, binary=False):
    tmp_path = _tmp_path(path)
    if binary:
        async with aiofiles.open(tmp_path, "wb") as f:
            await f.write(content)
    else:
        async with aiofiles.open(tmp_path, "w", encoding="utf-8") as f:
            await f.write(content)
    os.replace(tmp_path, path)  # atomic rename, POSIX + Windows (same volume)


def atomic_write_sync(path, text):
    tmp_path = _tmp_path(path)
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp_path, path)


def remove_partial_writes(folder):
    """Deletes temp files left behind by a crash mid-write. Returns how many."""
    removed = 0
    for root, _dirs, files in os.walk(folder):
        for name in files:
            if TMP_MARKER in name:
                os.remove(os.path.join(root, name))
                removed += 1
    return removed
