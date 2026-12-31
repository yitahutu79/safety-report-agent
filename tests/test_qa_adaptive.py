"""Project-scoped selection, verification, and repair in the enterprise path."""

import os
import pickle
from threading import Event
from unittest.mock import Mock

import pytest

from safety_report import provider, qa_openrag, qa_refine
from safety_report.enterprise_qa import answer_question
from safety_report.enterprise_security import Forbidden
from safety_report.enterprise_store import EnterpriseStore
from safety_report.qa_adaptive import ProjectEvidence, read_project, select_project

Q = "蓝队交付后还剩多少件？"


def block(doc, i, text, **kw):
    return {
        "source": doc + ".docx",
        "sha256": "sha" + doc,
        "document_id": doc,
        "document_revision": 1,
        "id": f"{doc}:1:{i}",
        "kind": "paragraph",
        "locator": f"body[{i}]",
        "text": text,
        "library": "internal",
        "corpus": "project",
        **kw,
    }


@pytest.fixture
def pool(monkeypatch):
    monkeypatch.setenv("ANSHE_QA_ENGINE", "open")
    monkeypatch.setenv("ANSHE_QA_STRUCTURED_REVIEW", "1")
    monkeypatch.setenv("ANSHE_QA_PLANNER", "1")
    monkeypatch.setenv("ANSHE_QA_ADAPTIVE", "1")
    return [
        block("领料单", 0, "蓝队领取物料12件。"),
        block("交付单", 0, "蓝队交付物料4件。"),
    ]


def choose(pool, query=Q, selected=("领料单", "交付单")):
    return select_project(query, pool, pool[:1], selected, {})


def ask(project, reader, store=None, **kwargs):
    return answer_question(
        Q,
        project,
        {},
        store=store or Mock(),
        user={"id": "u"},
        complete=reader,
        **kwargs,
    )


def output(pool, text):
    return {
        "paragraphs": [{"text": text, "evidence_ids": [r["id"] for r in pool]}],
        "missing": [],
    }


@pytest.mark.parametrize(
    "key", ["ANSHE_QA_ADAPTIVE", "ANSHE_QA_PLANNER", "ANSHE_QA_STRUCTURED_REVIEW"]
)
def test_opt_in_and_binding(pool, monkeypatch, key):
    project = choose(pool)
    monkeypatch.delenv(key)
    assert choose(pool) is None
    with pytest.raises(ValueError):
        ask(project, Mock())


@pytest.mark.parametrize(
    "query",
    [
        "只看交付文件即可",
        "《领料单》的件数",
        "《未知》的数量",
        "归纳以下内容",
        "根据《记录》",
        "只凭所问的一张表",
        "在 xxx.docx 里查",
        "《蓝队",
    ],
)
def test_no_expansion_on_source_constraint(pool, query):
    assert choose(pool, query) is None


def test_entity_is_data_only_when_grounded(pool):
    query = "《蓝队》的数量"
    data = [
        *pool,
        block(
            "领料单",
            1,
            "名称 | 件数\n蓝队 | 3",
            kind="table",
            table_rows=[["名称", "件数"], ["蓝队", "3"]],
        ),
    ]
    assert choose(pool, query) is None
    assert choose(data, query).window.full
    assert choose(data, "只看《蓝队》") is None


@pytest.mark.parametrize(
    "change",
    [
        {"library": "public"},
        {"corpus": "approved_knowledge"},
        {"article_label": "第一条"},
        {"qa_datasheet": True},
        {"source": "a.pdf"},
        {"id": ""},
        {"locator": "page[2]"},
    ],
)
def test_mixed_project_or_unsupported_documents_fall_back(pool, change):
    pool[-1].update(change)
    assert choose(pool) is None


def test_requires_complete_explicit_scope(pool):
    assert choose(pool, selected=()) is None
    assert choose(pool, selected=("领料单",)) is None
    assert choose(pool, selected=("领料单", "交付单", "其他")) is None
    assert choose([*pool, block("领料单", 2, "原始", document_revision=3)]) is None
    assert choose([*pool, pool[0]]) is None


def test_full_original_table_and_out_of_rank_citation(pool):
    pool.append(
        block("领料单", 1, "投影", kind="table", raw_text="名称 | 件数\n蓝队 | 12")
    )
    project = pickle.loads(pickle.dumps(choose(pool)))
    assert list(project) == pool[:1]
    assert len(project.window) == 3 and project.window.full
    reader = Mock(return_value=output(pool[:2], "蓝队剩余物料，12-4=8件。"))
    result = ask(project, reader)
    assert result["paragraphs"] == reader.return_value["paragraphs"]
    assert len(result["sources"]) == 2 and all(
        "text" not in r for r in result["sources"]
    )
    assert len(result["source_access"]) == 2
    request = reader.call_args.args[1]["evidence"]
    assert len(request) == 3 and "投影" not in str(request)
    assert pool[2]["raw_text"] in [x["text"] for x in request]


def test_verified_retry_only_once(pool):
    project = choose(pool)
    reader = Mock(return_value=output(pool, "蓝队剩余物料，12-4=7件。"))
    result = ask(project, reader)
    assert not result["paragraphs"] and result["missing"]
    assert reader.call_count == 2 and project.trace["retry"] == "verification"


def test_format_error_once_and_bounded_timeout(pool):
    project = choose(pool)
    reader = Mock(
        side_effect=[
            provider.ModelOutputFormatError(),
            output(pool, "蓝队交付物料4件。"),
        ]
    )
    assert ask(project, reader)["paragraphs"] and reader.call_count == 2
    assert reader.call_args.args[2]["qa_repair"]
    with pytest.raises(provider.ModelRequestTimeout):
        ask(project, Mock(side_effect=provider.ModelRequestTimeout()))


def test_uncited_gap_cannot_become_a_guess(pool):
    project = choose(pool)
    gap = {"paragraphs": [], "missing": ["缺少结算记录"]}
    reader = Mock(side_effect=[gap, output(pool, "蓝队交付物料4件。")])
    assert ask(project, reader)["missing"] == gap["missing"]
    assert reader.call_count == 2


def test_recheck_before_reader_after_reader_and_before_retry(pool):
    project = choose(pool)
    store, reader = Mock(), Mock()
    store.can_read_text.return_value = False
    with pytest.raises(Forbidden):
        ask(project, reader, store)
    reader.assert_not_called()
    for value in (4, 99):
        store.can_read_text.return_value = True

        def revoke(*args, value=value, **kw):
            store.can_read_text.return_value = False
            return output(pool, f"蓝队交付物料{value}件。")

        with pytest.raises(Forbidden):
            ask(project, revoke, store)
    event = Event()
    event.set()
    with pytest.raises(provider.GenerationCancelled):
        ask(project, reader, cancel_event=event)
    reader.assert_not_called()


def test_supplement_gets_real_new_blocks_never_invents_evidence(pool):
    pool.extend(block("交付单", 2 * i + 10, "没有其他内容" * 70) for i in range(12))
    pool.append(block("领料单", 90, "验货地点为西库。"))
    project = choose(pool)
    assert not project.window.full
    assert pool[-1] not in project.window

    def read(window, repair):
        if not repair:
            return {"paragraphs": [], "missing": ["验货地点"]}
        assert pool[-1] in window
        return output([pool[-1]], "验货地点为西库。")

    answer = read_project(project, read)
    assert answer["paragraphs"] and project.trace["supplemented"]


def test_store_limits_to_selected_approved_revisions(pool, tmp_path, monkeypatch):
    monkeypatch.setattr(
        qa_openrag, "join_candidates", lambda lex, sem, extra, limit: lex[:limit]
    )
    monkeypatch.setattr(qa_openrag, "model_dir", lambda: "local")
    monkeypatch.setattr(
        qa_refine, "_predict", lambda d, q, passages: [0] * len(passages)
    )
    monkeypatch.delenv("ANSHE_QA_RERANK_DIR", raising=False)
    store = EnterpriseStore(tmp_path / "kb", "internal", os.urandom(32))
    user = store.auth(store.bootstrap()["token"])
    ids = []
    for i, r in enumerate(
        [
            *pool,
            block("其他", 0, "蓝队领取200件。"),
            block("待审", 0, "蓝队领取300件。"),
        ]
    ):
        raw = r["text"].encode()
        doc = store.ingest(
            user, r["source"], raw, [{k: r[k] for k in ("kind", "locator", "text")}]
        )["id"]
        if i < 3:
            store.approve(user, doc)
        ids.append(doc)

    def search(selected):
        return store.search(
            user, Q, qa=True, semantic=False, filters={"ids": selected}, limit=1
        )["results"]

    assert not isinstance(search([]), ProjectEvidence)
    assert not isinstance(search(ids), ProjectEvidence)
    scoped = search(ids[:2])
    assert isinstance(scoped, ProjectEvidence)
    assert {r["document_id"] for r in scoped.window} == set(ids[:2])
    assert len(scoped) <= 1
    monkeypatch.setattr(store, "can_read_text", lambda user, doc: False)
    assert not isinstance(search(ids[:2]), ProjectEvidence)


@pytest.mark.parametrize(
    "bad",
    [
        {},
        None,
        {"paragraphs": [], "missing": []},
        {"paragraphs": [{"text": "蓝队交付物料4件。"}], "missing": []},
    ],
)
def test_retry_invalid_local_output_once(pool, bad):
    reader = Mock(side_effect=[bad, output(pool, "蓝队交付物料4件。")])
    assert ask(choose(pool), reader)["paragraphs"] and reader.call_count == 2


def test_conflicting_project_numbers_stop_expansion(pool):
    rows = pool + [
        block("领料单", 1, "项目编号 AA11"),
        block("交付单", 1, "项目编号 BB22"),
    ]
    assert choose(rows) is None


def test_no_selecting_unrelated_neighbour_when_only_hit_is_split(pool):
    rows = [
        block("领料单", 1, "物料 | 件数\n蓝队 | 12", kind="table"),
        block("领料单", 1, "红队 | 7", kind="table", offset=2200),
        block("交付单", 0, "红队交付物料4件。"),
    ]
    assert choose(rows) is None


def test_repair_must_not_drop_separate_missing_field(pool):
    gap = "负责人未登记。"
    first = {
        "paragraphs": [
            *output(pool, "蓝队交付物料4件。")["paragraphs"],
            *output(pool, "蓝队另送9件。")["paragraphs"],
        ],
        "missing": [gap],
    }
    reader = Mock(side_effect=[first, output(pool, "蓝队交付物料4件。")])
    answer = ask(choose(pool), reader)
    assert reader.call_count == 2 and answer["missing"] == [gap]


def test_quantity_operands_bind_explicit_source_units(pool):
    pool[0]["text"] = "蓝队到场12人。"
    pool[1]["text"] = "蓝队另到场8人。"
    project = choose(pool, "蓝队总到场人数是多少？")
    reader = Mock(return_value=output(pool, "蓝队到场（人）为12+8=20。"))
    answer = answer_question(
        project.query, project, {}, store=Mock(), user={"id": "u"}, complete=reader
    )
    assert answer["paragraphs"] == reader.return_value["paragraphs"]
    assert not answer["missing"] and reader.call_count == 1
