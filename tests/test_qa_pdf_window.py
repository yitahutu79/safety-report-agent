from safety_report.qa_pdf_window import report_views


def pdf(key, text, doc="a", **kw):
    return {
        "id": str(key),
        "text": text,
        "document_id": doc,
        "source": doc + ".pdf",
        "document_revision": 1,
        "locator": f"page[{key}]",
        **kw,
    }


def test_pair_repeated_proposal_with_matching_decision():
    q = "评价中对设备保养提出了什么措施？另一份文件中这项建议有落实吗？"
    proposal = "为减少故障应按时做好生产设备保养和维护"
    a = pdf(1, proposal)
    b = pdf(2, "办理开工手续。已落实。", "b")
    c = pdf(3, proposal + "\n运行期已落实。", "b")
    assert [h["id"] for h in report_views(q, [a, b, c])] == ["1", "3"]
    assert report_views(q, [a, b]) == []


def test_separate_project_decision_from_generic_criterion():
    q = "综合判定为几级？"
    a = pdf(1, "附录三\n通用分级从一级到四级\n本项目材料为固体\n综合判定为二级。")
    assert report_views(q, [a])[0]["text"] == "本项目材料为固体\n综合判定为二级。"
    assert not report_views(q, [a, pdf(2, "本项目经过综合判定为三级。")])
    assert not report_views(q, [{**a, "article_label": "第三条"}])


def test_comparison_requires_a_matching_row_in_each_report():
    q = "核对两份对照表里面粉尘的设备工种对应关系。"
    a = pdf(1, "危害对照表\n序号 项目 设备 工种\n1  粉尘  磨机  粉磨")
    b = pdf(2, "危害对照表\n1  粉尘  磨机  维护", "b")
    assert len(report_views(q, [a, b])) == 2
    assert not report_views(q, [a, {**b, "text": "对照表\n1 辐射 发生器 操作"}])


def test_two_dates_in_one_source_stay_together():
    q = "报告提到的项目开工与投产时间分别在哪年哪月？"
    a = pdf(1, "过程记录\n2023年7月开工，2025年4月投产。")
    b = pdf(2, "根据项目投产时间调整。")
    assert report_views(q, [b, a])[0]["id"] == "1"
