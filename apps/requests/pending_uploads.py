"""Files sent with a request form that failed validation, kept for the next try.

A browser never re-fills a file input, so when New request (or the citizen
portal's form) comes back with an error, the files already sent would be lost.
Valid uploads are therefore kept in storage under ``pending-uploads/`` and
remembered in the session; the form shows them as the current file
(``q_<key>__pending`` carries the token) and uses them unless another file is
chosen.

Tokens only work in the session that created them, for the same offering and
question. Entries expire after :data:`MAX_AGE`; files nobody claimed are removed
the next time something is kept (or by ``purge_pending_uploads``).
"""

from __future__ import annotations

import secrets
from datetime import timedelta
from pathlib import PurePath

from django.core.files.storage import default_storage
from django.utils import timezone
from django.utils.text import get_valid_filename

SESSION_KEY = "pending_uploads"
FOLDER = "pending-uploads"
MAX_AGE = timedelta(hours=24)


class PendingUploads:
    """The pending uploads of one session."""

    def __init__(self, session):
        self.session = session

    def _entries(self) -> dict:
        entries = dict(self.session.get(SESSION_KEY) or {})
        now = timezone.now().timestamp()
        fresh = {t: e for t, e in entries.items() if now - e.get("at", 0) < MAX_AGE.total_seconds()}
        if fresh != entries:
            self._save(fresh)
        return fresh

    def _save(self, entries):
        self.session[SESSION_KEY] = entries
        self.session.modified = True

    def get(self, token: str, *, offering_id: int, key: str) -> dict | None:
        """The pending file for a question, if ``token`` belongs to this session."""
        entry = self._entries().get(str(token or ""))
        if entry and entry["offering"] == offering_id and entry["key"] == key:
            if default_storage.exists(entry["path"]):
                return entry
        return None

    def keep(self, upload, *, offering_id: int, key: str) -> str:
        """Store a valid upload and return its token."""
        purge_stale()
        token = secrets.token_urlsafe(16)
        name = get_valid_filename(PurePath(upload.name).name) or "file"
        path = default_storage.save(f"{FOLDER}/{token}/{name}", upload)
        entries = self._entries()
        entries[token] = {
            "offering": offering_id,
            "key": key,
            "path": path,
            "name": upload.name[:255],
            "size": upload.size,
            "content_type": (getattr(upload, "content_type", "") or "")[:128],
            "at": timezone.now().timestamp(),
        }
        self._save(entries)
        return token

    def open(self, entry):
        """The stored file, ready to be saved on an attachment."""
        handle = default_storage.open(entry["path"], "rb")
        handle.name = entry["name"]
        handle.size = entry["size"]
        handle.content_type = entry["content_type"]
        return handle

    def discard(self, tokens):
        """Forget the given tokens and delete their files (once used)."""
        entries = self._entries()
        for token in tokens:
            entry = entries.pop(token, None)
            if entry:
                default_storage.delete(entry["path"])
        self._save(entries)


def purge_stale(max_age: timedelta = MAX_AGE) -> int:
    """Delete pending files older than ``max_age``; returns how many."""
    try:
        folders, _files = default_storage.listdir(FOLDER)
    except (FileNotFoundError, NotImplementedError):
        return 0
    limit = timezone.now() - max_age
    removed = 0
    for folder in folders:
        _dirs, files = default_storage.listdir(f"{FOLDER}/{folder}")
        for name in files:
            path = f"{FOLDER}/{folder}/{name}"
            if default_storage.get_modified_time(path) < limit:
                default_storage.delete(path)
                removed += 1
    return removed
