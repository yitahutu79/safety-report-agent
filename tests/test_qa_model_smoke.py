import json

import pytest

from safety_report import provider
from tools import qa_model_smoke as smoke


@pytest.mark.parametrize("port", [0, -2, 65536, True, "1000"])
def test_only_valid_local_port(port):
    with pytest.raises(ValueError):
        smoke.endpoint(port)


def test_model_list(monkeypatch):
    def api(config, suffix, **kwargs):
        assert config["base_url"] == "http://127.0.0.1:15553/v1"
        assert not kwargs["trust_environment"] and suffix == "/models"
        return {"data": [{"id": "demo"}, {}]}

    monkeypatch.setattr(smoke, "request_json", api)
    assert smoke.models(15553) == ["demo"]


@pytest.mark.parametrize(("ref", "valid"), [("E2", True), ("E1", False)])
def test_qa_smoke_through_real_alias_mapping(monkeypatch, ref, valid):
    def api(config, suffix, body, **kwargs):
        assert config["base_url"] == smoke.endpoint(15553)
        assert not kwargs["trust_environment"]
        payload = json.loads(body["messages"][1]["content"])
        assert [e["id"] for e in payload["evidence"]] == ["E1", "E2"]
        reply = {
            "paragraphs": [{"text": "乙区有37台仪器。", "evidence_ids": [ref]}],
            "missing": [],
        }
        return {"choices": [{"message": {"content": json.dumps(reply)}}]}

    monkeypatch.setattr(provider, "request_json", api)
    assert smoke.smoke(15553, "private")["grounded"] == valid


def test_no_cloud_tag():
    with pytest.raises(ValueError):
        smoke.smoke(15553, "example:cloud")
