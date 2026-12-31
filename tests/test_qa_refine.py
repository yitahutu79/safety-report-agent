from safety_report import qa_refine
from safety_report.qa_ranking import rerank


def test_recover_requires_combined_support():
    topics = [set("abc"), set("defg")]
    scores = {0: (90, set("abcde"), "a"), 1: (80, set("fg"), "a"),
              2: (5, set("defg"), "b")}
    assert qa_refine.recover(topics, scores, [0, 1], len, 8) == [2]
    assert not qa_refine.recover(topics, scores, [0, 2], len, 8)
    assert not qa_refine.recover(topics, scores, [0, 1], len, 2)


def test_cover_routes_comparison_without_overriding_explicit_filename():
    cover = dict(id="a", source="正文.docx", text="新建厂区安全预评价报告", kind="paragraph")
    row = dict(id="b", source="正文.docx", text="年用水量为300吨")
    other = dict(id="c", source="环评报告.docx", text="年用水量为350吨")
    pool = [cover, row, other]
    assert {h["id"] for h in rerank("预评价和环评的年用水量分别多少？", pool, [other], 2)} == {"b", "c"}
    assert rerank("只看《环评报告.docx》，预评价提到的年用水量多少？", pool, [row]) == [other]


def test_local_pair_scoring_preserves_source_slots(monkeypatch):
    monkeypatch.setenv("ANSHE_QA_RERANK_DIR", "test")
    candidates = [{"text": str(i)} for i in range(4)]
    scores = {i: (4-i, set(), "") for i in range(4)}
    monkeypatch.setattr(qa_refine, "_predict", lambda *args: [-3, -2, 1, 9])
    order, warning = qa_refine.semantic_order("test", candidates, scores, [0, 1, 2], {0})
    assert order == [0, 3, 2] and not warning


def test_invalid_model_cannot_change_ranking_or_leak_error(monkeypatch):
    monkeypatch.setenv("ANSHE_QA_RERANK_DIR", "test")
    def fail(*args):
        raise ValueError("private data")
    monkeypatch.setattr(qa_refine, "_predict", fail)
    pool = [dict(id=i, text="用水量为%d吨" % i, source="项目") for i in range(2)]
    warnings = []
    result = rerank("用水量多少", pool, pool, warnings=warnings)
    assert result == pool and warnings and "private" not in warnings[0]


def test_tonne_header_must_belong_to_this_value():
    from safety_report.knowledge_qa import _supported_facts
    for label in ("储量（t）", "储量 Qn/t"):
        assert _supported_facts("储量为18.3吨", [{"text": label + "=18.3 | 数量=6"}])
    for label in ("储量(t/h)", "储量/万t", "储量(T)", "重量(t)=3 | 储量"):
        assert not _supported_facts("储量为18.3吨", [{"text": label + "=18.3"}])


def test_table_comparison_keeps_both_sources_for_same_item_and_location():
    from safety_report.qa_packing import focused_hits
    hits = [dict(document_id=d, text="台账", table_rows=[["循环水泵", "3＃辅助车间", "7"]])
            for d in [1, 1, 1, 1, 2]]
    assert focused_hits("两表中3号辅助车间的循环水泵数量是否一致？", hits) == [hits[0], hits[4]]


def test_procedure_recovers_later_action_in_same_revision():
    from safety_report.qa_packing import focused_hits
    hits = [dict(document_id=1, document_revision=1, text=t) for t in
            ["检修泵站", "文件编制", "其他说明", "检修工作应通知班长，由经理签字，记录归档"]]
    q = "检修泵站前，通知哪个班长，由谁签字，记录如何归档？"
    assert hits[3] in focused_hits(q, hits)
    hits[3]["document_revision"] = 2
    assert hits[3] not in focused_hits(q, hits)
