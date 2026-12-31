"""Shared operation vocabulary. This is a guard on model choices, never a source of facts."""

import re

from .qa_clock import minute_question

# Only operation-level cues belong here. Tables provide their own field names.
_CUES = {
    "sum": r"合计|合并|合起来|总计|总共|总数|总量|总和|共计|一共|累计|加上|加起来|相加|之和|求和|汇总|算上|共[有几多少]|总[人数件]|两.+总",
    "subtract": r"差|剩|扣|减|余|抵|净|比.+[多少早晚高低]|缺|未付|未到|多出|少了",
    "multiply": r"总价|总金额|费用|价值|值多少|乘|价款|成本|总额|开支|应付|花费|货款|[一-龥]费[，。？、]|(?:算|计).{0,15}金额",
    "divide": r"平均|均摊|分摊|平摊|均价",
    "percent": r"占|率|百分|比例|比重|%",
    "days": r"几天|多少.{0,2}天|日差|间隔|相隔|日期差|先后|多少日|自然日|几日|天数",
    "min": r"最低|最少|最小|最早|较小|较早",
    "max": r"最高|最多|最大|最晚|最后一|较大|较晚",
}
OPS = tuple(_CUES)
_EXCLUDE = re.compile(
    "工作日|节假日|含首尾|含当天|为什么|为何|合规|符合|依据|条款|按期|逾期|规定|截止|是否|可否|怎么办|建议|风险|原文|全文|列出所有|全部记录|翻译|证明|假如|假设|如果|视频|字幕|画面|图纸|图层|录音中|听录音"
)


def supported(question):
    if minute_question(question):
        question = re.sub("截止(?=时间|时刻|时点)", "", question)
    return not _EXCLUDE.search(question)


def operations(question):
    available = [op for op, pattern in _CUES.items() if re.search(pattern, question)]
    if (
        "days" in available
        and "subtract" in available
        and not re.search("余|缺|扣", question)
    ):
        available.remove("subtract")
    if (
        "multiply" in available
        and "sum" in available
        and not re.search("合计|累计|加|两|各|之和|总量|总数", question)
    ):
        available.remove("sum")
    if minute_question(question):
        if "days" in available and not re.search("天|日差|几日|多少日", question):
            available.remove("days")
        if "subtract" not in available:
            available.append("subtract")
    return tuple(available)
