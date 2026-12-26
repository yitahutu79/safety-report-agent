"""Bounded-memory media I/O must interoperate with previously stored revisions."""
import hashlib
import io
import secrets

import pytest
from cryptography.exceptions import InvalidTag

from safety_report.enterprise_store import EnterpriseStore


@pytest.fixture
def library(tmp_path):
    store = EnterpriseStore(tmp_path / 'internal', 'internal', secrets.token_bytes(32))
    return store, store.auth(store.bootstrap()['token'])


def test_stream_staged_original_and_previous_file_format(library, tmp_path, monkeypatch):
    store, user = library
    original = (b'check-video-data' * 300_000) + b'end'
    staged = tmp_path / 'clip.mov'
    staged.write_bytes(original)
    # A queued upload must not read the whole original into a second bytes object.
    with monkeypatch.context() as m:
        def reject(*args):
            pytest.fail('whole file read during ingest')
        m.setattr(type(staged), 'read_bytes', reject)
        item = store.ingest(user, staged.name, staged, [])
    did = item['id']
    assert store.history(user, did)[0]['sha256'] == hashlib.sha256(original).hexdigest()
    blob = next(store.blobs.iterdir())
    aad = f'internal:{did}:1'
    assert store.open(blob.read_bytes(), aad) == original
    assert store.revision(user, did, download=True) == original
    # Read a pre-existing single-shot file without changing the stored bytes.
    blob.write_bytes(store.seal(original, aad))
    assert store.original_bytes(blob.name, aad) == original
    assert store.rollback(user, did, 1)['revision'] == 2
    assert store.revision(user, did, download=True) == original


def test_streamed_video_authentication_before_use(library):
    store, _ = library
    blob = store.blobs / 'test.aesgcm'
    blob.write_bytes(store.seal(b'original', 'original:1'))
    with pytest.raises(InvalidTag):
        store._decrypt_original(blob.name, 'original:2', io.BytesIO())
    blob.write_bytes(b'incomplete')
    with pytest.raises(ValueError, match='原件不完整'):
        store._decrypt_original(blob.name, 'original:1', io.BytesIO())
