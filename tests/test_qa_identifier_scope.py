import pytest

from safety_report.qa_identifier_scope import identifier_mismatch


def source(text, name="资料汇总.pdf"):
    return {"text": text, "source": name}


REQUEST = "这批量具的校准证书编号怎么填？"
DOC = source(
    "文件编号 D-304\n样品编号：S-30\n安全技术说明书编号 安全技术说明书编号 XR-18/2"
)
CERT = source("校准证书编号：QC-1001\n产品编号：P-122")


@pytest.mark.parametrize(
    "claim",
    [
        "证书编号为 D-304。",
        "这批量具的证书号是 XR-18/2。",
        "编号：S-30",
        "XR-18/2",
        "说明书编号：XR-18/2",
        "D-304是证书号。",
        "证书编号：A-458。",
    ],
)
def test_no_relabelling_or_unbound_values(claim):
    assert identifier_mismatch(REQUEST, claim, [DOC])


@pytest.mark.parametrize(
    "question",
    [
        "能查到证书号吗？",
        "质检证书的编号是多少？",
        "报告编号呢？",
        "环境评价报告书的编号？",
        "《验收报告》编号怎么写？",
    ],
)
def test_explicit_owners(question):
    assert identifier_mismatch(question, "编号 D-304", [DOC])


@pytest.mark.parametrize(
    "text",
    [
        "未找到证书编号。",
        "现有证据不足，只有文件编号 D-304，无法确认所需证书号。",
        "D-304 是文件编号，并非证书号。",
        "证书号不是 D-304。",
        "说明书编号为 XR-18/2，未检索到证书编号。",
        "资料未载明这批量具的证书号。",
        "没有明确的报告编号，现有资料中仅见文件编号 D-304。",
    ],
)
def test_gap_is_not_an_affirmative_claim(text):
    assert not identifier_mismatch(REQUEST, text, [DOC])


def test_gap_elsewhere_cannot_validate_an_invalid_certificate():
    assert identifier_mismatch(REQUEST, "证书编号 D-304。报告编号未见。", [DOC])


def test_positive_match_requires_its_own_source():
    assert identifier_mismatch(
        REQUEST, "证书编号 QC-1001", [source("校准证书"), source("编号 QC-1001")]
    )
    assert not identifier_mismatch(REQUEST, "证书编号 QC-1001", [DOC, CERT])
    assert not identifier_mismatch(
        REQUEST, "编号 QC-1001", [source("校准证书\n编号 QC-1001")]
    )
    assert not identifier_mismatch(
        REQUEST, "QC-1001", [source("编号 QC-1001", "校准证书.pdf")]
    )


def test_named_field_wins_over_generic_title():
    assert identifier_mismatch(
        "报告编号？", "报告编号 S-10", [source("样品编号 S-10", "检测报告.pdf")]
    )
    assert not identifier_mismatch(
        "报告编号？", "报告编号 S-10", [source("样品编号 S-10"), source("报告号 S-10")]
    )


def test_number_must_be_complete():
    assert identifier_mismatch(REQUEST, "证书号 QC-100", [CERT])
    assert identifier_mismatch(REQUEST, "证书号 QC-1001", [source("证书号 QC-1001-A")])
    assert not identifier_mismatch(REQUEST, "证书号 ＱＣ－１００１", [CERT])


def test_different_kinds_and_mixed_claims():
    report = source("检测报告书编号：JD-125")
    assert identifier_mismatch(REQUEST, "证书号 JD-125", [CERT, report])
    assert identifier_mismatch(
        REQUEST, "证书号 QC-1001", [source("检定证书编号 QC-1001")]
    )
    assert not identifier_mismatch("检测报告的编号？", "报告号是JD-125。", [report])
    q = "请提供报告号和证书编号。"
    assert not identifier_mismatch(q, "报告号 JD-125，证书号 QC-1001", [CERT, report])
    assert identifier_mismatch(q, "报告号 QC-1001，证书号 JD-125", [CERT, report])


def test_unrelated_questions_and_requested_additional_fields():
    assert not identifier_mismatch("文档编号多少？", "文档编号 D-304", [DOC])
    assert not identifier_mismatch("报告中列出的样品编号？", "样品编号 S-30", [DOC])
    assert not identifier_mismatch("同时列文件编号、证书号。", "文件编号 D-304", [DOC])
    assert not identifier_mismatch(REQUEST, "最近一次送检日期为 2025 年 3 月。", [DOC])


def test_support_secondary_field_without_hiding_a_relabelled_value():
    assert not identifier_mismatch(
        REQUEST, "文件编号 D-304，证书号 QC-1001。", [DOC, CERT]
    )
    assert identifier_mismatch(
        REQUEST, "文件编号 D-304，证书号：是 D-304。", [DOC, CERT]
    )
    assert identifier_mismatch(
        REQUEST, "证书号 QC-1001，另一个证书编号是D-304。", [DOC, CERT]
    )


def test_unqualified_claim_among_multiple_requests_still_needs_evidence():
    assert identifier_mismatch("合同编号和证书编号分别是什么？", "编号是RX-97", [CERT])


def test_gap_explaining_a_different_number():
    assert not identifier_mismatch(
        REQUEST, "编号 D-304 是文件编号，未见证书号。", [DOC]
    )
