import pytest
from safety_report import pipeline


def test_generation_releases_project_index_when_progress_callback_fails(monkeypatch):
    class Index:
        client = None
        semantic_error = 'offline'
        closed = False
        def close(self):
            self.closed = True
    index = Index()
    monkeypatch.setattr(pipeline, 'HybridEvidenceIndex', lambda *args: index)
    def progress(message):
        if '关键词检索' in message:
            raise RuntimeError('interrupted')
    with pytest.raises(RuntimeError, match='interrupted'):
        pipeline.generate({'headings': [{'text': '1 设计依据', 'level': 1}]},
                          {'chunks': []}, [], False, on_progress=progress)
    assert index.closed
