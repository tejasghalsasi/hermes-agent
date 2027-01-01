"""A stale st_size attribute does not fail native media restore when the bytes are intact.

gocryptfs (FUSE) can serve the backing ciphertext file's size for a moment after os.link()
while reads already return the committed plaintext bytes. restore_native_media compared
os.fstat().st_size to the reference size before hashing the full content, so that stale
attribute turned the restore into AuthorityRefusal('storage_unavailable'). The full-content
SHA-256 digest is the content truth: a matching digest proves the committed bytes, and a
same-size byte change is still refused.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from gateway import session_ingress_media as media
from persistence.core.errors import AuthorityRefusal


def _captured(tmp_path):
    # The global conftest sandboxes HERMES_HOME before any test module is imported.
    source = tmp_path / 'attachment.bin'
    source.write_bytes(bytes(range(256)) * 8)
    return media.capture_native_media([source])


def test_stale_st_size_still_restores_from_the_committed_bytes(tmp_path, monkeypatch):
    references = _captured(tmp_path)
    reference = references[0]
    path = Path(reference['path'])
    assert path.stat().st_size == reference['size']
    target = os.stat(path)
    real_fstat = os.fstat

    def stale_fstat(fd):
        st = real_fstat(fd)
        if (st.st_dev, st.st_ino) == (target.st_dev, target.st_ino):
            # FUSE attribute cache serving the ciphertext length for the media inode.
            return SimpleNamespace(st_mode=st.st_mode, st_dev=st.st_dev, st_ino=st.st_ino,
                                    st_size=st.st_size + 378)
        return st

    monkeypatch.setattr(media.os, 'fstat', stale_fstat)
    assert media.restore_native_media(references) == [str(path)]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == reference['sha256']


def test_same_size_tampered_bytes_are_still_refused_by_the_digest(tmp_path):
    references = _captured(tmp_path)
    reference = references[0]
    path = Path(reference['path'])
    path.write_bytes(b'tampered' + path.read_bytes()[8:])  # same length, different bytes
    with pytest.raises(AuthorityRefusal) as caught:
        media.restore_native_media(references)
    assert caught.value.reason == 'storage_unavailable'
    assert isinstance(caught.value.__cause__, ValueError)
    assert str(caught.value.__cause__) == 'changed media bytes'
