from safety_report.enterprise_store import EnterpriseStore
from safety_report.qa_sds_fields import field_window
from safety_report.qa_sds_validation import validation_copy


def test_pick_conditions_and_wrapped_fields():
    text = "1. 外观\n液体\n2. 物理和化学性质\npH値 在 27 °C: 6.3\n形状: 混合液\n颜色: 浅黄色\n气味: 轻微\n其他\n相对密度 0.88"
    score, excerpt = field_window("pH值、液体外观和颜色是什么？", text)
    assert score > 0
    assert "在 27 °C: 6.3" in excerpt
    assert "颜色: 浅黄色" in excerpt
    assert "相对密度" not in excerpt


def test_classification_is_not_component_classification():
    q = "皮肤刺激和严重眼损伤分别属于什么类别？"
    product = "2 危险性概述\n皮肤刺激 第2类\n严重眼损伤 类别2"
    component = "3 组成信息\n组分名称\n皮肤刺激 第1类\n严重眼损伤 类别1"
    assert field_window(q, product)[0] > field_window(q, component)[0]


def test_same_wording_in_other_modes_does_not_disappear_during_ingestion(tmp_path):
    store = EnterpriseStore(tmp_path / "test", "internal", b"u" * 32)
    user = store.auth(store.bootstrap()["token"])
    rows = []
    for page, parts in enumerate(
        [
            ["安全技术说明书\n产品名称: TA 880\n"],
            [
                "第14部分 运输信息\nADR/RID\n",
                "14.1 联合国编号: UN 0123\n",
                "14.2 正式运输名称: 原料\n",
                "14.3 运输危险性分类\n类别: 5\n",
                "14.6 运输注意事项: 无\nIMDG\n",
                "14.1 联合国编号: UN 0123\n",
                "14.2 正式运输名称: 原料\n",
                "14.3 运输危险性分类\n类别: 5\n",
                "14.5 环境危险: 见说明\n",
            ],
        ],
        1,
    ):
        offset = 0
        for text in parts:
            rows.append({"locator": f"page[{page}]", "text": text, "offset": offset})
            offset += len(text)
    record = store.ingest(
        user, "TA 880.pdf", b"sample", rows, classification="internal"
    )
    store.approve(user, record["id"])
    hits = store.search(
        user, "TA 880 在 IMDG 里的环境危险栏填的是什么？", qa=True, semantic=False
    )["results"]
    assert hits and hits[0]["qa_transport"] == "IMDG"
    assert "环境危险: 见说明" in hits[0]["text"]
    assert hits[0]["qa_transport_heading_id"] in {r["id"] for r in hits}


def test_copy_of_heading_must_match_original():
    row = {"text": "第7部分：仓储说明\n库存条件宜干燥。", "source": "样本.pdf"}
    result = validation_copy("7部分：仓储说明\n库存条件宜干燥。", [row])
    assert result and result[0].startswith(":仓储说明")
    assert "8" in validation_copy("8部分：其他说明\n库存条件宜干燥。", [row])[0]


def _packed_page(query, text):
    from safety_report.qa_datasheet import pack_datasheets

    row = {
        "id": "a",
        "document_id": "doc",
        "document_revision": 3,
        "source": "产品资料.pdf",
        "locator": "page[4]",
        "text": text,
        "qa_datasheet": True,
        "qa_product": "样品甲",
        "library": "internal",
    }
    result = pack_datasheets(query, [row])
    assert len(result) == 1
    assert {**result[0], "text": text} == row and row["text"] == text
    return result[0]["text"]


def test_alternate_name_and_registry_labels_survive_joint_field_request():
    page = (
        "第一部分：标识信息\n化学品中文名：样品甲\n英文名称：Example\n"
        "中文名称（３）：模拟品\n备注：演示用\n安全技术说明书编码：S-012\n"
        "旧版：不可用\nCAS No.：123-45-6\n单位：资料科\n签发部门：资料科"
    )
    for query in (
        "中文别名、技术说明书编码和CAS号各是什么？",
        "另一个中文名和说明书编号、CAS 登记号怎么填？",
    ):
        packed = _packed_page(query, page)
        for line in (
            "中文名称（３）：模拟品",
            "安全技术说明书编码：S-012",
            "CAS No.：123-45-6",
        ):
            assert line in packed.splitlines()
    assert field_window("中文别名", "中文名称（３）：模拟品")[0] > 0
    assert field_window("中文别名", "企业名称：模拟品")[0] == 0


def test_pictogram_codes_before_signal_word_preserve_printed_lines():
    page = (
        "标签要素\n资料样本\nGHS01 GHS03\nGHS 05\n其他信息\n"
        "信号词：测试甲\n说明：演示\n尾页\n登记编号：103"
    )
    packed = _packed_page("象形图的代码和信号词是什么？", page)
    assert "GHS01 GHS03\nGHS 05" in packed
    assert "信号词：测试甲" in packed
    assert "登记编号" not in packed
    assert field_window("GHS 编码", "GHS 05")[0] > 0
    assert field_window("GHS 编码", "H205 P305")[0] == 0


def test_ghs_prefix_must_match_even_if_unrelated_digits_exist():
    cited = [{"text": "GHS01 GHS 03\n修订号：05", "source": "资料.pdf"}]
    assert validation_copy("象形图代码为ghs01、GHS03。", cited)
    assert validation_copy("象形图代码为GHS05。", cited) is None
    assert validation_copy("象形图代码为GHS3。", cited) is None
    assert (
        validation_copy(
            "象形图代码为GHS01。", [{"text": "AGHS01", "source": "资料.pdf"}]
        )
        is None
    )
