"""Review and report titles may share a genre but serve different purposes."""

from safety_report.qa_packing import compact_evidence
from safety_report.qa_ranking import rerank


def passage(source, pos, text, revision=1):
    return {
        "source": source, "id": f"{source}:{pos}", "text": text, "document_id": source,
        "document_revision": revision, "locator": f"body[{pos}]", "kind": "paragraph",
    }


def test_report_body_and_review_have_independent_evidence():
    review = passage("安全设施设计审查意见.docx", 6, "车间扩建后用水规模预计为100吨。")
    body = passage("项目正文.docx", 7, "车间扩建后用水规模预计为120吨。")
    pool = [review, body]
    q = "对照安全设施设计正文和专家审查意见，车间扩建后用水规模是否一致？"
    assert {r["id"] for r in rerank(q, pool, [review])} == {body["id"], review["id"]}
    assert rerank("按设计文件，车间扩建后用水规模多少？", pool, [review]) == [body]
    assert rerank("专家审查意见的车间扩建后用水规模是多少？", pool, [body]) == [review]
    assert rerank("只看《项目正文.docx》，专家审查意见中所说的用水规模？", pool, [review]) == [body]


def test_sign_off_date_must_follow_heading_in_same_revision():
    title = passage("复核意见.docx", 10, "项目验收复核意见")
    detail = passage("复核意见.docx", 11, "去年12月15日开会决定对项目进行复核。")
    date = passage("复核意见.docx", 12, "2025年1月10日")
    q = "项目验收复核意见的落款是哪天？"
    rows = [title, detail, date]
    assert date["id"] in [h["id"] for h in compact_evidence(q, rerank(q, rows, [title]))]
    date["document_revision"] = 2
    assert date not in rerank(q, rows, [title])


def test_parallel_question_keeps_neighboring_measurement():
    total = passage("厂区正文.docx", 6, "本项目供热最大用量为30吨。")
    capacity = passage("厂区正文.docx", 7, "生活热水储罐有效容积为100立方米。")
    opinion = passage("设计评审意见.docx", 8, "专家要求核算热水用量并确认储罐容积。")
    q = "设计评审意见要求核算什么用量？安全设施设计正文的最大供热用量和生活热水储罐有效容积各是多少？"
    rows = [total, capacity, opinion]
    packed = compact_evidence(q, rerank(q, rows, [opinion, capacity]))
    assert {h["id"] for h in packed} == {r["id"] for r in rows}


def test_review_log_is_the_source_of_a_pointer_into_the_report():
    body = passage("厂房设计正文.docx", 2, "设备设置调整请参考设计文件中的设备清单。")
    review = passage("厂房设计评审意见.docx", 4, "设备设置调整已按要求补充在第39页。")
    q = "根据评审文件所附的修改说明，设计文件第几页补充了设备设置调整？"
    assert rerank(q, [body, review], [body]) == [review]
    assert rerank("只查《厂房设计正文.docx》，评审文件修改说明提及的设备设置调整有何要求？",
                  [body, review], [review]) == [body]


def test_separate_revision_note_can_be_requested_or_compared():
    body = passage("设计正文.docx", 3, "仓库面积为40平方米。")
    review = passage("设计审查意见.docx", 5, "仓库面积须补充。")
    revision = passage("设计修改说明.docx", 8, "仓库面积于正文第23页补充为40平方米。")
    pool = [body, review, revision]
    q = "按修改说明，设计文件哪一页补充了仓库面积？"
    assert rerank(q, pool, [body, review]) == [revision]
    comparison = "对照修改说明和设计正文，仓库面积是否一致？"
    assert {r["id"] for r in rerank(comparison, pool, [review])} == {body["id"], revision["id"]}
