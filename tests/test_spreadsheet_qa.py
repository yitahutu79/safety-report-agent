from types import SimpleNamespace

from safety_report.enterprise_store import EnterpriseStore
from safety_report.knowledge_qa import answer_question, prepare_evidence
from safety_report.rag_workbench import search_project, spreadsheet_matches


def rows():
    return [
        dict(id="other", locator="xl/worksheets/sheet1.xml:row[10]", text="H10=另一个单元格"),
        dict(id="first", locator="xl/worksheets/sheet1.xml:row[1]", text="A1=序号 | H1=表头甲 | AH1=列尾"),
        dict(id="second", locator="xl/worksheets/sheet2.xml:row[1]", text="H1=表头乙"),
        dict(id="noncell", locator="body[2]", text="H1=正文中的说明"),
    ]


def test_project_coordinate_keeps_origin_and_distinguishes_sheets():
    data = rows()
    result, mode, _ = search_project(data, None, "Excel表单元格 $h$1 对应哪一字段？", 5)
    assert mode == "spreadsheet"
    assert [(r["id"], r["text"]) for r in result] == [("first", "H1=表头甲"), ("second", "H1=表头乙")]
    assert data[1]["text"].startswith("A1=")
    assert spreadsheet_matches("Sheet2 单元格 H1", data)[0]["id"] == "second"
    assert not spreadsheet_matches("工作表单元格 AH10", data)
    assert spreadsheet_matches("H1型号是哪种设备？", data) is None
    assert spreadsheet_matches("表头中的产品型号 ABC123", data) is None
    assert spreadsheet_matches("检索材料 H1", data) is None


def test_enterprise_coordinate_respects_permissions(tmp_path):
    s = EnterpriseStore(tmp_path / "realm", "internal", b"x" * 32)
    a = s.auth(s.bootstrap()["token"])
    u = s.auth(s.create_user(a, name="员工", role="employee")["token"])
    did = s.ingest(a, "技术测试.xlsx", b"fixture", rows())["id"]
    s.approve(a, did)
    query = "设备表的表头中 H1 对应什么字段？"
    for permission in ["deny", "preview", "qa", "download"]:
        s.grant(a, did, u["id"], permission)
        result = s.search(u, query, semantic=False, qa=True)["results"]
        assert len(result) == (2 if permission in {"qa", "download"} else 0)
        visible = s.search(u, query, semantic=False)["results"]
        assert len(visible) == (2 if permission in {"preview", "download"} else 0)
        if permission == "preview":
            assert all("text" not in hit for hit in visible)
    assert not s.search(u, query, filters={"ids": ["different"]})["results"]


def test_simple_question_preserves_missing_and_does_not_modify_policy_prompt():
    systems = []
    def fake(system, payload, config, **options):
        systems.append(system)
        return {"paragraphs": [], "missing": ["字段不明确"]}
    for question in ["表头字段名是什么", "根据表头判断是否合规"]:
        result = answer_question(question, rows()[1:2], {}, complete=fake, splitter=object())
        assert result["missing"] == ["字段不明确"]
    assert "简短的名称查询" in systems[0]
    assert "简短的名称查询" not in systems[1]
    data = [{"text": "文件首页标题" + "正文" * 600}]
    assert prepare_evidence("首页标题是什么？", data, SimpleNamespace())[0]["text"].startswith("文件首页标题")
