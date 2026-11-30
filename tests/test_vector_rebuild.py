from qdrant_client import QdrantClient
from safety_report.documents import HybridEvidenceIndex


def test_rebuild_clears_points_without_dropping_open_sqlite_collection(tmp_path, monkeypatch):
    original_upload = QdrantClient.upload_collection
    monkeypatch.setattr(QdrantClient, 'get_embedding_size', lambda *args: 2)
    def upload(self, collection, vectors, ids, payload):
        return original_upload(self, collection, vectors=[[1.0, 0.0] for _ in vectors], ids=ids, payload=payload)
    monkeypatch.setattr(QdrantClient, 'upload_collection', upload)
    def no_drop(*args, **kwargs):
        raise AssertionError('rebuild must not drop the SQLite collection')
    monkeypatch.setattr(QdrantClient, 'delete_collection', no_drop)
    index_path = tmp_path / 'index'
    for count in (2, 1):
        chunks = [{'id': str(i), 'text': f'建设单位{i}'} for i in range(count)]
        index = HybridEvidenceIndex(chunks, index_path, rebuild=True)
        try:
            assert index.client is not None, index.semantic_error
            assert index.client.get_collection(index.collection).points_count == count
        finally:
            index.close()
    index_path.rename(tmp_path / 'closed-index')
