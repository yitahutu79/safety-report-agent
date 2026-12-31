"""An explicitly named unit can resolve a derived operand, never a prose fact."""

from safety_report.qa_equation import checked_text


def test_chain_distinguishes_derived_units_without_assuming_ambiguous_raw_units():
    rows = [
        {"text": text, "id": str(i)}
        for i, text in enumerate(("东组9件", "西组6件", "另有15箱", "退货2件"))
    ]
    results = []
    assert checked_text("合计9件+6件=15件。", rows[:2], prior=[], results=results)

    def verify(text, sources=rows):
        return checked_text(text, sources, prior=results, results=[], bind_units=True)

    assert verify("实收15件-2件=13件。其他15件。") == "实收-2件。其他15件。"
    assert verify("实收15-2件=13件。") is None
    assert verify("实收15件-2件=13件。", rows[1:]) is None
    assert verify("实收15箱-2件=13件。") is None
    assert verify("实收15件+15件=30件。") is None
    assert verify("实收15件-2件=14件。") is None
    assert verify("不良15箱+15箱=30箱。") is None
    assert verify("实收15件-2件=13件，另计15件-6件=9件。") == "实收-2件，另计-6件。"


def test_chain_no_double_credit_for_same_original_amount():
    rows = [{"text": "东组9件，西组6件，单独登记15件。", "id": "a"}]
    assert (
        checked_text(
            "合计9件+6件=15件，实收15件+15件=30件。", rows, prior=[], results=[]
        )
        is None
    )


def test_verified_clock_duration_is_bound_to_its_citations():
    from safety_report.qa_time_equation import checked_times

    rows = [
        {"id": "a", "text": "开始08:05，结束08:52。"},
        {"id": "b", "text": "休息5分钟。"},
    ]
    results = []
    assert (
        checked_times("用时08:52-08:05=47分钟。", rows[:1], results=results) == "用时。"
    )
    assert (
        checked_text("净时长47分钟-5分钟=42分钟。", rows, prior=results, results=[])
        == "净时长-5分钟。"
    )
    assert (
        checked_text("净时长47分钟-5分钟=42分钟。", rows[1:], prior=results, results=[])
        is None
    )
    assert (
        checked_text("净时长47分钟-5分钟=41分钟。", rows, prior=results, results=[])
        is None
    )
    assert (
        checked_text(
            "净时长47分钟-5分钟=42分钟。另有47分钟。", rows, prior=results, results=[]
        )
        == "净时长-5分钟。另有47分钟。"
    )
    pending = []
    assert (
        checked_times(
            "用时08:52-08:05=47分钟，另一次08:52-08:05=17分钟。", rows, results=pending
        )
        is None
    )
    assert pending == []
