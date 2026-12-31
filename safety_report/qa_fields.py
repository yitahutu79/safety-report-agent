"""High-precision factual lookups in a short, already permission-filtered context."""

import re

from .qa_packing import _norm
from .qa_ranking import contains_label


def _gap(message):
    return {"paragraphs": [], "missing": [message]}


def event_gap(question, evidence):
    """A scheduled action, recommendation or form does not establish an actual event."""
    evidence = list(evidence)
    text = "\n".join(item["text"] for item in evidence)
    q = _norm(question)
    compact = _norm(text)
    # Contract requirements do not identify the actual counterparty or signing date.
    # Absence here is scoped to the retrieved evidence, never the entire document.
    if (
        re.search(r"实际|已经|签订了|签署了", q)
        and re.search(r"哪家|哪个单位|单位名称|对方名称|哪一方", q)
        and re.search(r"签[订署约](?:日期|时间|日|于哪)", q)
        and re.search(r"协议|合同", q)
        and re.search(r"签[订署][^。；]{0,30}(?:协议|合同)", compact)
        and not re.search(r"签署方|甲方|乙方|签[订署约](?:日|时间|单位)|(?:公司|厂|中心|所)[与曾于已签]|有限公司|(?:年|\d{4}[./-])\d{1,2}[月./-]\d{1,2}日?", compact)
    ):
        return _gap("本次证据无法确认实际签约单位名称和签订日期。请核对签署页、盖章记录或合同台账。")
    # Inlet loads and estimates cannot establish measured outlet values.
    # Require a downstream measurement in the same sentence or table row.
    if (
        re.search("实测|监测结果|实测值|检测值", q)
        and re.search("处理后|出口|排放口|排口|出水", q)
        and re.search("浓度|mg/l|mg/m3", q)
        and re.search("进水浓度|进口浓度|产生浓度|处理前浓度|类比估算", compact)
    ):
        points = r"处理后|出口|排放口|排口|出水|排放浓度"
        readings = r"实测|监测|检测|采样"
        if not any(
            re.search(points, line)
            and re.search(readings, line)
            and re.search(r"\d+(?:\.\d+)?(?:mg/|μg/)|(?:mg/|μg/)[^。]{0,40}=\d", line)
            for line in map(_norm, re.split(r"[。\n；]", text))
        ):
            return _gap(
                "现有片段未提供处理后排放口的实测浓度。产生浓度、处理前数据或类比估算"
                "不能代替排口实测结果，请核对注明采样点、检测项目和实测值的监测记录。"
            )
    # A corrective action triggered by a hypothetical failed measurement
    # cannot establish either a reading or a failure at commissioning.
    if (re.search("实测|测得|实地检测", q) and re.search("多少|具体数值|结果如何", q)
            and not re.search("限值|要求|允许|规定|最大|最小|上限|下限|是否符合|怎么办|措施", q)
            and q.count("?") <= 1
            and re.search(r"(?:实测|测量|检测)(?:值|结果)?(?:不满足|不符合|未达|超出)[^。;,]{0,16}时", compact)):
        without_conditions = re.sub(r"(?:若|如果|当)?(?:实测|测量|检测)(?:值|结果)?(?:不满足|不符合|未达|超出)[^。;,]{0,16}时", "", compact)
        if not re.search(r"(?:实测|测得|检测值|检测结果|测量值|读数|实地检测)[^。;]{0,32}\d", without_conditions):
            return _gap("片段给出的是未达到要求时的处理措施，不能据此确认实际检测结果。请补充现场实测记录。")
    # Planned capacities and commissioning requirements do not establish a
    # recorded test result. Keep questions about the allowable limit answerable.
    if (re.search(r"实测|实际.{0,8}(?:用时|用了|耗时)|最近一次.{0,30}(?:试验|检测|测试)", q)
            and re.search("多少|多久|几秒|几分钟|具体数值", q)
            and not re.search("规定|要求|允许|上限|下限|不应|不得|限值|设计值|标准值|分别|是否符合", q)
            and q.count("?") <= 1
            and not re.search(r"实测|测得|检测结果|检测值|测定值|实耗|测试记录|测试结果|调试记录|试验记录|试验结果|监测结果|现场记录|验收记录|实际(?:测量|检测|用时|耗时|启动|流量|噪声|压力|读数|结果)(?:为|值|时间|[:=]){0,3}\d", compact)
            and not any(re.search(r"检测|监测|试验|测试|调试|实测", _norm(item.get("source", "")))
                        for item in evidence)):
        metric = re.search("流量|浓度|噪声|压力|距离|水量|温度|风量|电阻|时间|耗时", q)
        label = metric[0] if metric else ("耗时" if "多久" in q or "秒" in q else "数据")
        return _gap("所给片段不能确认现场实测" + label + "。请补充对应的检测或试验记录，不能用设计参数或规定值代替。")
    if (
        re.search("距离|间距", q)
        and re.search("多少米|几米", q)
        and re.search("隔开|隔离|分开|单独设置", compact)
        and not re.search(
            r"(?:\d|[一二三四五六七八九十百千])(?:\.\d+)?(?:米|m\b)", compact
        )
        and evidence
        and all(item.get("article_label") for item in evidence)
    ):
        return _gap(
            "检索到的条文描述了隔离或单独设置条件，未给出所问的具体距离。请补充适用于该情形的定量间距条款。"
        )
    if (
        re.search("危险废物代码|危废代码|废物代码", q)
        and re.search("每年|年产生量", q)
        and not re.search(r"(?<!\d)\d{3}[-—]\d{3}[-—]\d{2}(?!\d)|废物代码[=:]", compact)
        and not re.search(r"\d(?:吨|kg|t/a|千克)", compact)
    ):
        return _gap(
            "当前片段没有可核对的废物代码和年产生量。工序标记不能代替废物代码，请补充对应的危险废物清单或台账。"
        )
    # A specification of who is eligible cannot prove who received an actual
    # transfer. Avoid asserting that a planned transaction occurred.
    if (
        re.search("实际|已交|已委托|最终交", q)
        and re.search("委托|处置|接收|移交|承接|交给", q)
        and re.search("哪家|哪个单位|单位名称|接收方|承接方", q)
        and re.search(
            r"(?:交|由|委托)(?:给|由)?(?:相应|具备|具有|有|符合)[^。\n；]{0,15}资质[^。\n；]{0,6}(?:单位|机构)",
            compact,
        )
        and not re.search(
            r"有限公司|公司名称|接收方|移交单|转移联单|受托方|合同编号|许可证(?:号|编号)|签收|实际移交",
            compact,
        )
    ):
        missing = "实际承接单位"
        if re.search(r"许可(?:证)?(?:编)?号", q):
            missing += "和许可证号"
        return _gap(
            "现有片段只说明承接单位应具备的资质，无法确认是否实际移交、"
            + missing
            + "。请核对移交记录、合同及相应许可证。"
        )
    if re.search("实际签领|实际领用|实领数量", q) and not re.search(
        r"签领|发放日期|领用|实领", text
    ):
        return _gap(
            "未找到对应时段的实际签领明细。发放标准和配备数量不能证明个人实领数量，请核对签领记录。"
        )
    if (
        re.search(r"(?:购入|购置|采购)", q)
        and "制造日期=" in compact
        and not re.search(r"购入|购置|采购|原值|金额=", compact)
    ):
        return _gap(
            "未找到设备购置时间和购置金额记录。制造日期不能代替购入日期，请核对采购合同、发票或资产台账。"
        )
    # An empty form label followed by another key has no value. Do not consume
    # the next field, or generalize from this excerpt to the entire document.
    if re.search("方法|指标|参数|编号|措施", q):
        for label in re.findall(
            r"(?m)^[ \t]*([\u4e00-\u9fa5]{2,14})[：:][ \t]*\n[ \t]*(?=[\u4e00-\u9fa5]{2,16}[：:])",
            text,
        ):
            if (
                label in q
                and not re.search(re.escape(label) + r"[：:][ \t]*[^ \t\n]", text)
                and len({x.get("document_id") for x in evidence}) == 1
                and all(x.get("locator", "").startswith("page[") for x in evidence)
            ):
                gap = "和对应标准编号" if "标准编号" in q else ""
                return _gap(
                    "当前可见片段中“"
                    + label
                    + "”栏为空，无法核实该项"
                    + gap
                    + "。请复核原件或补充相关记录。"
                )
    # A statutory clock belongs to a specific legal procedure. Do not transfer
    # a review body's processing time to an applicant's window for filing.
    procedure = re.search("行政复议|行政诉讼", q)
    if (
        procedure
        and re.search("申请|提出|提起", q)
        and re.search("几天|多少天|期限|几日|多少日", q)
    ) and not re.search(procedure[0], compact):
        return _gap(
            "本次命中条文未说明提出"
            + procedure[0]
            + "的期限。其他程序的办理日期不能代用，请补充规定该期限和起算条件的条文。"
        )
    start = re.search(r"(?:自|从)([\u4e00-\u9fa5]{2,10})之日起", q)
    if (
        start
        and "工作日" in q
        and not re.search(
            re.escape(start[1]) + r"(?:之日|日期|之时|时|后|起)[^。；\n]{0,30}工作日",
            compact,
        )
    ):
        return _gap(
            "未找到以“"
            + start[1]
            + "”为起算事件的工作日期限，不能套用其他程序的时限。请补充载明起算条件和期限的条款。"
        )
    if re.search(r"实际采购|采购总额|采购金额", q) and not re.search(
        r"采购|订货|购入|交易|入库单|结算", compact
    ):
        return _gap(
            "未找到该时段的实际采购数量与金额记录。请补充采购台账、发票或结算记录。"
        )
    if re.search("哪日|几日|几号|哪一天|几月几", q) and re.search(
        "制造|生产日期|出厂", q
    ):
        stamps = re.findall(
            r"(?:制造|生产|出厂)日期=(\d{4})[^\d|]{0,6}(?:缺损|不清|模糊)", compact
        )
        if (
            stamps
            and len(set(stamps)) == 1
            and not re.search(r"(?:制造|生产|出厂)日期=\d{4}[./年-]\d", compact)
        ):
            return _gap(
                "日期栏记录存在缺损，无法确认具体月日。请补充清晰铭牌或出厂合格证。"
            )
    events = list(
        dict.fromkeys(re.findall(r"注销|拆除|报废|停用|复用|启用|移交|投产", q))
    )
    if (
        events
        and re.search(r"哪天|何时|日期|哪年|哪一日|几月", q)
        and "检验日期=" in compact
    ):
        # Status records and unrelated dates in the same row are not event timestamps.
        date = r"(?:19|20)\d{2}[-./年]\d{1,2}[-./月]\d{1,2}"
        if not any(
            re.search(
                event + r"(?:的|办理|实际)?(?:时间|日期|日)?[=:于]?" + date, compact
            )
            or re.search(date + r"日?(?:已|办理|正式|完成)?" + event, compact)
            for event in events
        ) and not re.search("检验日期|检验时间|出厂日期|制造日期", q):
            return _gap(
                "缺少可对应到"
                + "、".join(events)
                + "的实际日期。设备状态和检验日期不能证明该事件发生的时间，请核对相应处置记录。"
            )
    if (
        re.search("哪家|厂商|生产厂家|制造商", q)
        and "型号" in q
        and not re.search(
            r"厂商|生产厂家|制造商|公司|制造单位|型号|[a-z]{2,}-?\d{2,}", compact
        )
    ):
        return _gap(
            "本次证据未提供设备的生产厂商和具体型号。请核对设备铭牌、采购合同或产品合格证。"
        )
    if re.search(r"(?:检定|校准|计量).{0,8}证书(?:编)?号", q) and not re.search(
        r"(?:检定|校准|计量).{0,10}证书.{0,5}[a-z0-9]{2,}|证书(?:编)?号.{0,6}\d",
        compact,
    ):
        return _gap(
            "未检索到对应的检定或校准证书编号。表格序号、检测标准编号和设备编号均不能用作证书号，请补充证书或仪器检定台账。"
        )
    if (
        "cas" in q
        and re.search("号|登记|编号", q)
        and not re.search(r"(?<!\d)\d{2,7}-\d{2}-\d(?!\d)", compact)
    ):
        if re.search("哪种|哪一种|化合物|具体名称|化学名称", q):
            for line in text.splitlines():
                label = re.fullmatch(
                    r"\s*([\u4e00-\u9fff]{2,8}剂)\s+\d+(?:\.\d+)?\s*%(?:\s*[-~至]\s*\d+(?:\.\d+)?\s*%)?\s*",
                    line,
                )
                if label and label[1] in q and text.count(label[1]) == 1:
                    return _gap(
                        "所选成分行仅列出"
                        + label[1]
                        + "及占比，无法据此确定具体化合物名称和 CAS 登记号。请核对完整成分明细。"
                    )
        return _gap(
            "所选证据未给出可核对的 CAS 登记号。请补充包含该物质登记号的成分表或安全技术说明书。"
        )
    # A single aggregate across several named sites cannot be multiplied by site.
    if re.search(r"分别|各自|各有|每(?:个|座|栋)", q) and re.search(
        r"(?:几|多少)(?:台|套|人|个)", q
    ):
        sites = set(
            re.findall(
                r"(?:厂房|车间|仓库|站点|装置区|楼栋|工区|生产线)[一二三四五六七八九十0-9a-z甲乙丙丁]+",
                q,
            )
        )
        if len(sites) >= 2 and all(site in compact for site in sites):
            counts = r"\d+(?:台|套|人|个)"
            distinct = [
                line
                for line in re.split(r"[，,。；;|\n]", compact)
                if re.search(counts, line)
            ]
            if not all(
                any(
                    site in line and sum(s in line for s in sites) == 1
                    for line in distinct
                )
                for site in sites
            ) and not re.search(
                r"(?:各(?:设有?|配有?|安装|新增|有)?|每[座栋个间].{0,8})" + counts,
                compact,
            ):
                return _gap(
                    "当前资料未能将数量逐一对应到各个地点。请补充按地点列明数量的设备布置表或分配清单，不能把汇总数当成每处数量。"
                )
    if (
        re.search(r"新(?:增|招|入职)", q)
        and re.search(r"岗位|分配|工种", q)
        and re.search(
            r"(?:无法提供|缺少|未提供|不能确定)[^。；\n]{0,40}岗位(?:分配|分布)", text
        )
    ):
        return _gap(
            "缺少新增人员按岗位分配的明细。汇总定员不能证明某个岗位新招人数，请补充岗位分配记录。"
        )
    if re.search(r"(?:后|完成|首次).{0,8}复(?:测|检|查|核|验)", q) and not re.search(
        r"(复测|复检|复查|复核|复验|再次[检测量]+|重新[检测量]+)", text
    ):
        return _gap(
            "已有记录不能证明后续复测或复查的时间和结果。请补充完成整改后的检测记录或复核报告。"
        )
    # A failed review in one clause and an acceptance document in the next
    # do not constitute a question about the actual acceptance event.
    acceptance_detail = re.search(
        r"验收(?:的|实际|具体|正式|最终){0,3}(?:正式结论|日期|时间)", q
    )
    acceptance_status = re.search(
        r"通过[一-龥]{0,5}验收(?!单|报告|意见|记录|(?:会议)?纪要|资料|文件|标准|要求)", q
    ) and not re.search(r"原因|为什么|为何|怎么|如何", q)
    if (acceptance_detail or acceptance_status) and not re.search(
        r"验收(?:组|意见|结论|日期|[未不]?(?:通过|合格))|通过[一-龥]{0,12}验收|验收.{0,8}(?:年|月|日)",
        text,
    ):
        return _gap(
            "缺少能证实实际验收日期和结论的记录，请核对签署的验收意见或验收会议纪要。"
        )
    if re.search(r"编号.{0,16}(多少|几)位", q) and not re.search(
        r"编号.{0,80}(?:[一二三四五六七八九十百0-9]+位|组成|编码|分段)", text
    ):
        return _gap(
            "现有证据不足以确定编号位数及各段含义，请核对正式的编号规则或编码说明。"
        )
    if (
        re.search(r"期限|办理|起算|申请|受理|公示|审批", q)
        and re.search(r"(?:多少|几)(?:个工作)?[日天]", q)
        and not re.search(r"[一二三四五六七八九十百零0-9]+(?:个工作)?[日天]", compact)
    ):
        return _gap(
            "目前检索到的条文未给出所问的具体天数。请补充规定起算时间和办理期限的条款。"
        )
    return None


def _visible_table_row(item, row):
    """Require the selectors and values to coexist in a single projected line."""
    fields = {f"{k}={v}" for k, v in zip(item["table_rows"][0], row) if v}
    return any(
        fields <= {cell.strip() for cell in line.split("|")}
        for line in item["text"].splitlines()
    )


_DERIVED_REQUEST = re.compile(
    r"算(?:一?(?:算|遍|下|次)|出来?|得)|(?:重|复|验|换|核)算(?!单|表|书|清单|明细|金额|依据|结果|方法)"
    r"|乘以|除以|加上|减去|相[加减乘除]|差多少"
    r"|对(?:一(?:对|下|遍)|得上|不上|不对|上(?:了)?吗)|(?:能否|能不能|是否)对上"
)


_ROW_QUERY = re.compile(
    r"(?:请)?(?:查一下|查询|查看|核对|列出|(?:为了?)?调取)?"
    r"(?P<key>设备|资产|项目|工单|场次|批次|编号)?(?P<code>[a-z][a-z0-9]*-\d+)"
    r"(?:的(?P<form>[一-龥]{2,16}(?:单|表|记录)),)?"
    r"的?,?(?:请)?(?:查一下|查询|查看|列出|给出)?(?P<fields>.+)"
)
_MONTHS = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二"]


def _row_fields(parts, headers):
    """Resolve whole questions, including a repeated label omitted from a list."""
    selected = []
    month = None
    for part in parts:
        part = re.sub(r"^对应的|(?:是|为)?(?:谁|什么|多少)$", "", part)
        field = re.fullmatch(r"(?:属于|归属|在)(?:哪个|哪一个)([一-龥]{2,8})", part)
        when = re.fullmatch(
            r"([一二三四五六七八九十\d]{1,2})月(?:是)?(?:哪天|哪一天|几号)"
            r"(?:做|完成|进行|办理)的([一-龥]{2,8})",
            part,
        )
        if field:
            choices = {field[1], "所在" + field[1], "所属" + field[1]}
        elif when:
            if month:
                return None
            choices = {when[2] + "日期"}
        elif selected and part in {"日期", "地点", "时间"}:
            stem = re.sub(r"(?:日期|地点|时间)$", "", selected[-1])
            choices = {part, stem + part}
        else:
            choices = {part}
        matches = [key for key in headers if _norm(key) in choices]
        if len(matches) != 1 or matches[0] in selected:
            return None
        selected.append(matches[0])
        if when:
            month = (matches[0], when[1])
    return selected, month


def _identified_fields(query, parts, known):
    matches = []
    for uid, item in known.items():
        rows = item.get("table_rows")
        if not rows:
            continue
        header = rows[0]
        fields = _row_fields(parts, header)
        if not fields:
            continue
        selected, month = fields
        if query["form"] and not any(
            len(key) > 2
            and key.endswith(("日期", "地点", "时间"))
            and query["form"].startswith(key[:-2])
            for key in selected
        ):
            continue
        for row in rows[1:]:
            if query["code"] not in map(_norm, row):
                continue
            if (
                item.get("table_overflow")
                or len(row) != len(header)
                or len(set(header)) != len(header)
                or not _visible_table_row(item, row)
            ):
                return None
            cells = dict(zip(header, row))
            anchors = [k for k, v in cells.items() if _norm(v) == query["code"]]
            if (
                len(anchors) != 1
                or not re.search("编号|代码|场次|批次|单号|档号", anchors[0])
                or (query["key"] and query["key"] not in anchors[0])
            ):
                return None
            if month:
                value = month[1]
                if not value.isdecimal() and value not in _MONTHS:
                    return None
                number = int(value) if value.isdecimal() else _MONTHS.index(value) + 1
                if not 1 <= number <= 12 or not re.fullmatch(
                    rf"(?:\d{{4}}年)?(?:0?{number}|{_MONTHS[number - 1]})月\d{{1,2}}日",
                    cells[month[0]],
                ):
                    return None
            if any(
                not cells[k].strip() or cells[k] in {"/", "-", "未知", "待填"}
                for k in selected
            ):
                return None
            values = "，".join(f"{key}为{cells[key]}" for key in selected)
            matches.append(
                {"text": f"{cells[anchors[0]]}的{values}。", "evidence_ids": [uid]}
            )
    return {"paragraphs": matches, "missing": []} if len(matches) == 1 else None


def table_lookup(question, known):
    """Project explicitly requested columns from a uniquely identified Word table row."""
    from .qa_matrix import matrix_lookup
    from .qa_records import record_lookup

    # A matching result column cannot substitute for requested arithmetic
    # or reconciliation. Leave the evidence intact for the regular reader.
    q = _norm(question)
    if any(h.get("qa_link_code") for h in known.values()):
        return None
    if _DERIVED_REQUEST.search(q):
        return None
    matrix = matrix_lookup(question, known)
    if matrix is not None:
        return matrix
    matched, answer = record_lookup(question, known)
    if matched:
        return answer
    from .qa_projection import project
    exact = project(question, known)
    if exact:
        return exact
    if re.search(
        r"推断|建议|计算|总计|合计|累计|一共|相差|是否|为什么|解释|依据|为何|风险|所有|后续|合规|符合|对比|比较|变化|原因|分别",
        q,
    ):
        return None
    query = _ROW_QUERY.fullmatch(q.rstrip("?。"))
    if query:
        parts = re.split(r"[?,、;。]|以及|和|及|与", query["fields"])
        if len(parts) >= 2:
            return _identified_fields(query, parts, known)
    # Only the dedicated projections above can validate a complete field
    # list. The fallback matches headings literally and can omit qualifiers.
    # A unit rate alone cannot establish a billable quantity or extended cost.
    if "单价" in q and re.search(
        r"数量|件数|工程量(?!清单)|计量数|(?:计(?:入|量)?|结算?)(?:多少|几)"
        r"|金额|总价|总额|价款|费用|应收|应付|推算|测算",
        q,
    ):
        return None
    if re.search(
        r"相符|吻合|一致|差异|有(?:无|多大)?出入|(?:列出|列明|写出|写明|给出)[^。?,;]{1,48}(?:、|和|与|及)",
        q,
    ):
        return None
    if re.search(r"多少|几万|各列", q):
        units = ("万元", "万吨", "吨", "小时", "分钟", "毫米", "米")
        projected = []
        for item in known.values():
            rows = item.get("table_rows")
            if not rows or item.get("table_overflow"):
                continue
            fields = [
                (i, u)
                for i, k in enumerate(rows[0])
                for u in units
                if "(" + u + ")" in _norm(k) and u in q
            ]
            if len(fields) != 1:
                continue
            i, unit = fields[0]
            for row in rows[1:]:
                names = [
                    v
                    for v in row
                    if 3 <= len(_norm(v)) <= 45 and contains_label(q, _norm(v)) and not v.isdigit()
                ]
                if (
                    not names
                    or len(row) != len(rows[0])
                    or not re.fullmatch(r"\d+(?:\.\d+)?", row[i])
                ):
                    continue
                subject = max(names, key=len)
                if _visible_table_row(item, row):
                    projected.append((subject, row[i] + unit, item["id"]))
        if (
            len(projected) >= 2
            and len(projected) <= 6
            and len({v[0] for v in projected}) == len(projected)
        ):
            return {
                "paragraphs": [
                    {"text": name + "为" + value + "。", "evidence_ids": [eid]}
                    for name, value, eid in projected
                ],
                "missing": [],
            }
    # A field copied from a location in the question is not the requested measure.
    if re.search("实测|标准值|对照|结果怎么|怎么判|各自|各是|各有", q):
        return None
    # A single question mark can cover several different requested attributes.
    asks = len(re.findall(r"什么|多少|几(?!何)|谁|何时|哪(?:个|家|些|种|天|里)", q))
    matches = []
    for item in known.values():
        rows = item.get("table_rows")
        if not rows or item.get("table_overflow"):
            continue
        headings = rows[0]
        wanted = [
            i
            for i, key in enumerate(headings)
            if len(_norm(key)) >= 2 and _norm(key) in q
        ]
        if not wanted or len(set(headings)) != len(headings):
            continue
        if max(q.count("?"), asks) > len(wanted) or any(
            len(_norm(key)) < 3
            and any(
                _norm(v).endswith(_norm(key)) and contains_label(q, _norm(v))
                for row in rows[1:]
                for v in row
                if v
            )
            for key in (headings[i] for i in wanted)
        ):
            continue
        group = item.get("table_group", "")
        for row in rows[1:]:
            if len(row) != len(headings):
                continue
            if len(set(row)) == 1 and 1 < len(row[0]) <= 80:
                group = row[0]
                continue
            anchors = [
                v
                for i, v in enumerate(row)
                if i not in wanted
                and 3 <= len(_norm(v)) <= 60
                and contains_label(q, _norm(v))
                and not v.isdigit()
            ]
            if not anchors:
                continue
            subject = max(anchors, key=len)
            values = [(headings[i], row[i]) for i in wanted]
            complete = all(value and len(value) <= 100 for _, value in values)
            # Equal names do not imply equal scope. Keep even an omitted row
            # as an ambiguity signal, never as a source for an answer.
            scope = frozenset(
                (key, row[i]) for i, key in enumerate(headings) if i not in wanted
            )
            matches.append(
                (
                    len(_norm(subject)),
                    subject,
                    values,
                    item["id"],
                    (group, scope),
                    complete and _visible_table_row(item, row),
                )
            )
    if not matches:
        return None
    best = max(x[0] for x in matches)
    matches = [m for m in matches if m[0] == best]
    if (
        len(matches) > 5
        or len({m[3] for m in matches}) != len(matches)
        or len({(_norm(m[1]), m[4]) for m in matches}) != 1
        or not all(m[5] for m in matches)
    ):
        return None
    answers = {}
    for _, subject, values, eid, _, _ in matches:
        text = subject + "的" + "，".join(f"{key}为{val}" for key, val in values) + "。"
        answers.setdefault(text, []).append(eid)
    return {
        "paragraphs": [
            {"text": text, "evidence_ids": ids} for text, ids in answers.items()
        ],
        "missing": ["不同记录对同一对象的记载不一致，请核对表格版本和适用范围。"]
        if len(answers) > 1
        else [],
    }


def corroborate(question, paragraph, known):
    """Cross-document agreement needs the same measurement and field in each source."""
    text = paragraph.get("text", "")
    ids = paragraph.get("evidence_ids", [])
    if (isinstance(text, str) and isinstance(ids, list) and len(ids) == 1
            and isinstance(ids[0], str) and ids[0] in known and known[ids[0]].get("table_rows")
            and re.search("相符|一致|相同", question) and re.search("相符|一致|相同", text)
            and not re.search("不|差异|相反|无法|未能|缺少", text)):
        from .qa_records import parameter_reference
        source = parameter_reference(question, text, known[ids[0]], known)
        if source is not None:
            ids.append(source)
    if (
        not isinstance(text, str)
        or not re.search("是否一致|是否相同|对照|对比", question)
        or not re.search(r"(?<!不)(?:一致|相同)", text)
        or re.search(r"不一致|不相同|不是|不同", text)
        or not isinstance(ids, list)
        or not ids
        or not all(isinstance(i, str) and i in known for i in ids)
    ):
        return
    measurement = re.findall(
        r"(?<![\d.])\d+(?:\.\d+)?(?:m[23]/h|m[23]|mpa|kw|kpa|kg|mm|t/h|次/h|db|万件|吨)",
        _norm(text),
    )
    if len(set(measurement)) != 1:
        return
    number = measurement[0]
    # Require identical measurement, unit, metric and a non-trivial object qualifier.
    windows = set(re.findall(r"(?=([\u4e00-\u9fff]{4}))", _norm(question)))
    windows &= set(re.findall(r"(?=([\u4e00-\u9fff]{4}))", _norm(text)))
    seen = {known[i].get("document_id") for i in ids}
    if len(seen) != 1 or not windows:
        return

    def support(item):
        content = _norm(item["text"])
        if re.search("类比|假设|拟定", content):
            return False
        # Keep the shared subject and its metric in the very same clause as the number.
        metrics = set(
            re.findall(
                "流量|压力|风量|产量|产能|功率|容量|面积|高度|长度|距离|浓度|速度|体积",
                question,
            )
        )
        for sentence in re.split(r"[；;。\n]", item["text"]):
            previous = ""
            for part in map(_norm, re.split(r"[，,]", sentence)):
                if re.search(
                    r"(?<![\d.])" + re.escape(number) + r"(?![a-z0-9/])", part
                ) and all(metric in part for metric in metrics):
                    if any(k in part for k in windows):
                        return True
                    # A predicate can follow the named device after a comma.
                    # Never cross a completed measurement or introduce a new subject.
                    if (
                        metrics
                        and re.sub(
                            r"^(?:抽|送|排|总|额定|设计|实际)", "", part
                        ).startswith(tuple(metrics))
                        and not any(m in previous for m in metrics)
                        and any(k in previous for k in windows)
                    ):
                        return True
                previous = part
        return False

    if not any(support(known[i]) for i in ids):
        return
    for i, item in known.items():
        if item.get("document_id") not in seen and support(item):
            ids.append(i)
            return


def align_section(paragraph, known):
    """Resolve a mis-numbered page only from a named section and exact text in the same revision."""
    text = _norm(paragraph["text"])
    ids = paragraph.get("evidence_ids")
    if (
        not isinstance(ids, list)
        or len(ids) != 1
        or not isinstance(ids[0], str)
        or ids[0] not in known
    ):
        return
    cited = known[ids[0]]
    if not cited.get("document_id") or not cited.get("locator", "").startswith("page["):
        return
    candidates = []
    for item in known.values():
        if any(
            item.get(k) != cited.get(k) for k in ("document_id", "document_revision")
        ):
            continue
        body = item["text"]
        for head in re.finditer(
            r"(?m)^\s*(?:[一二三四五六七八九十]+、|第\S{1,4}部分[：: ]*)\s*([^\s，。]{3,20})\s*$",
            body,
        ):
            if _norm(head[1]) not in text or _norm(head[1]) in _norm(cited["text"]):
                continue
            following = re.split(
                r"(?m)^\s*(?:[一二三四五六七八九十]+、|第\S{1,4}部分)",
                body[head.end() :],
                maxsplit=1,
            )[0]
            # Require a verbatim value as well as the heading. Do not rely on token similarity.
            value = re.split(r"[，,。；：:是为]", text.rstrip("。"))[-1]
            if (
                len(value) >= 5
                and value in _norm(following)
                and value not in _norm(cited["text"])
            ):
                candidates.append(item["id"])
    if len(candidates) == 1:
        paragraph["evidence_ids"] = candidates


def wording_lookup(question, known):
    """Resolve narrowly phrased comparisons from labeled passages, preserving qualifiers."""
    q = _norm(question)
    if "是否一致" in q and "建成" in q and "产能" in q:
        from .qa_records import matching_phase
        match = matching_phase(q, known)
        if match:
            return match
    if re.search(r"判断|推断|合规|为什么|举例|计算|能否|是否符合", q):
        return None
    # Compare the predicate, not inferred permissions or prohibitions.
    if re.search(r"表述|措辞|用词|原话|写法", q) and re.search(
        r"区别|不同|差别|差异", q
    ):
        phrases = []
        for item in known.values():
            if not item.get("article_item"):
                continue
            actor = re.search(r"([\u4e00-\u9fff]{2,9}企业)有下列", item["text"])
            pred = re.search(
                r"((?:存在|缺少|未设置|超过|不足)[^，。；、\n]{2,24})的[；。]?\s*$",
                item["text"],
            )
            if not actor or not pred or actor[1] not in q or pred[1][-2:] not in q:
                continue
            phrases.append((actor[1], pred[1], item))
        if (
            len(phrases) == 2
            and phrases[0][0] != phrases[1][0]
            and phrases[0][1][-2:] == phrases[1][1][-2:]
            and phrases[0][2].get("document_id") == phrases[1][2].get("document_id")
            and phrases[0][2].get("document_revision")
            == phrases[1][2].get("document_revision")
        ):
            return {
                "paragraphs": [
                    {
                        "text": actor + "对应条文的表述为“" + value + "”。",
                        "evidence_ids": [item["id"]],
                    }
                    for actor, value, item in phrases
                ],
                "missing": [],
            }

    # For explicit parallel section lookups carry the relation alongside each number.
    targets = list(dict.fromkeys(re.findall(r"(?<![\d.])\d+(?:\.\d+){2,}(?![\d.])", q)))
    if 2 <= len(targets) <= 5 and re.search("怎么写|多长|多久|多少分钟", q):
        answers = []
        for section in targets:
            clauses = []
            for item in known.values():
                if not item["text"].startswith(section + " "):
                    continue
                for line in re.split("[，。；\n]", item["text"]):
                    match = re.search(
                        r"([\u4e00-\u9fa5]{2,10}时间)\s*(?:为)?\s*((?:不少于|不低于|不小于|不超过|不大于|至少|大于|小于|约|[≥≤><])?\s*\d+(?:\.\d+)?\s*(?:分钟|小时|min|h))(?![a-zA-Z/])",
                        line,
                    )
                    if (
                        match
                        and match[1][-4:] in q
                        and not re.search(
                            "不$|超过$|以上|以下|范围|至|[~～]", line[match.end() :]
                        )
                    ):
                        clauses.append((match[0], item["id"]))
            if len(clauses) != 1:
                return None
            phrase, eid = clauses[0]
            answers.append(
                {
                    "text": section + " 记载的时长为“" + phrase + "”。",
                    "evidence_ids": [eid],
                }
            )
        return {"paragraphs": answers, "missing": []}
    return None


def _matching_instructions(question, known):
    """For two named SDSs, project the action following an explicitly quoted anchor
    from each own sentence. Keep qualifiers; never infer a procedure by similarity.
    """
    if not re.search("对照|分别|各自", question) or not re.search(
        "容器|包装|收集", question
    ):
        return None
    anchors = re.findall(r'[“「"]([\u4e00-\u9fff]{3,14})[”」"]', question)
    if len(anchors) != 1:
        return None
    matches = {}
    for key, item in known.items():
        if not item.get("locator", "").startswith("page["):
            return None
        names = [
            name
            for name in re.findall(r"[\u4e00-\u9fff]{2,16}", item.get("source", ""))
            if name in question
            and name not in {"安全技术说明书", "说明书", "成分", "安全技术"}
        ]
        if len(names) != 1 or not item.get("document_id"):
            continue
        body = re.sub(r"\s+", "", item["text"])
        parts = re.findall(
            re.escape(anchors[0])
            + r"[，,]((?:收集于|置于|装入|放入)[^。；]{1,55})[。；]",
            body,
        )
        if len(parts) != 1:
            continue
        if names[0] in matches:
            return None
        matches[names[0]] = (item["document_id"], key, parts[0])
    if len(matches) != 2 or len({v[0] for v in matches.values()}) != 2:
        return None
    return {
        "paragraphs": [
            {
                "text": name
                + "在所问收集方式下的要求为“"
                + anchors[0]
                + "，"
                + matches[name][2]
                + "”。",
                "evidence_ids": [matches[name][1]],
            }
            for name in sorted(matches, key=question.index)
        ],
        "missing": [],
    }


def named_pdf_fields(question, known):
    """Project only a field anchored in its own document."""
    aligned = _matching_instructions(question, known)
    if aligned:
        return aligned
    q = _norm(question)
    if re.search("差异|为何|依据|解释|判定|建议|影响|计算|比较|适用|原因|分析", q):
        return None
    if (
        len(
            {(s.get("document_id"), s.get("document_revision")) for s in known.values()}
        )
        != 1
    ):
        return None
    labels = re.findall(r'[“「"]([\u4e00-\u9fa5]{2,16})[”」"]', q)
    if (
        len(labels) == 2
        and all(k.endswith("日期") for k in labels)
        and re.search("是否一致|是否相同", q)
    ):
        values = {}
        for label in labels:
            found = {}
            for eid, item in known.items():
                where = item.get("locator", "")
                if not where.startswith("page["):
                    return None
                if label == labels[0] and "首页" in q and where != "page[1]":
                    continue
                for line in item["text"].splitlines():
                    match = re.match(
                        r"\s*"
                        + re.escape(label)
                        + r"\s*[：:]\s*(\d{4}[-./年]\d{1,2}[-./月]\d{1,2}日?)(?!\d)",
                        line,
                    )
                    if match:
                        found[match[1]] = eid
            if len(found) != 1:
                return None
            values[label] = next(iter(found.items()))
        dates = {
            tuple(map(int, re.findall(r"\d+", value))) for value, _ in values.values()
        }
        same = "一致" if len(dates) == 1 else "不一致"
        return {
            "paragraphs": [
                {
                    "text": "，".join(f"{k}为{v}" for k, (v, _) in values.items())
                    + f"，两处日期{same}。",
                    "evidence_ids": list(
                        dict.fromkeys(eid for _, eid in values.values())
                    ),
                }
            ],
            "missing": [],
        }
    fields = {}
    for eid, item in known.items():
        if not item.get("locator", "").startswith("page["):
            return None
        for line in item["text"].splitlines():
            pair = re.fullmatch(
                r"\s*([\u4e00-\u9fa5]{2,16})(?:[（(]是[/／]否[）)])?\s*[：:]\s*([^：:\n，；]{1,22})\s*",
                line,
            )
            if not pair or pair[1] not in q:
                continue
            key, value = pair[1], pair[2].strip()
            if (
                not value
                or value.endswith(("，", ",", "、"))
                or re.search("另见|详见|参考|参见|见第", value)
            ):
                continue
            if key in fields and fields[key][0] != value:
                return None
            fields[key] = (value, eid)
    if (
        len(fields) == len(labels) == 1
        and labels[0] in fields
        and q.count("?") <= 1
        and re.fullmatch(
            r'[”」"](?:这|一)?(?:栏|项|字段)(?:中|里)?(?:怎么写|写了什么|是什么|如何填写|的内容是什么)\??',
            q.split(labels[0], 1)[-1],
        )
    ):
        label = labels[0]
        value, eid = fields[label]
        return {
            "paragraphs": [
                {"text": f"{label}一栏为“{value}”。", "evidence_ids": [eid]}
            ],
            "missing": [],
        }
    if len(fields) < 2 or len(fields) > 6 or q.count("?") > 1:
        return None
    # Only enumerate fields in a simple list, not a multipart interpretation.
    keys = sorted(fields, key=q.index)
    rest = q[q.index(keys[0]) :]
    for k in keys:
        rest = rest.replace(k, "")
    if re.sub(
        r"分别|怎么|各自|各|什么|如何|是否|属于|为|是|填写|记录|的|和|与|及|以及|多少|[、,?。]",
        "",
        rest,
    ):
        return None
    return {
        "paragraphs": [
            {"text": f"{k}一栏为“{fields[k][0]}”。", "evidence_ids": [fields[k][1]]}
            for k in keys
        ],
        "missing": [],
    }


def paired_clause_lookup(question, known):
    """A ban and its penalty can share the same conduct but not their legal effect."""
    q = _norm(question)
    entries = []
    for item in known.values():
        if not item.get("article_item"):
            continue
        intro, sep, body = item["text"].partition("\n")
        if not sep:
            continue
        body = (
            re.sub(r"^[（(][一二三四五六七八九十百0-9]+[）)]\s*", "", body)
            .rstrip("；。")
            .removesuffix("的")
        )
        entries.append((item, intro, body))
    if (
        "年限" in q
        and "职称" in q
        and not re.search("年限以外|比例|罚款|学历|是否|项目", q)
    ):
        # Distinguish seniority from professional rank. Never transfer one role's
        # qualification to another in the same article.
        roles = set(re.findall(r"(?:技术负责人|质量负责人|专职技术人员|主要负责人)", q))
        aligned = {}
        for item, intro, body in entries:
            years = re.search(
                r"(?:在本行业领域)?工作[一二三四五六七八九十百0-9]+年以上", body
            )
            title = re.search(r"具有([^、，；。]{2,20}职称)", body)
            for role in roles:
                if (
                    years
                    and role in body
                    and (body.startswith(role) or "、" + role in body)
                ):
                    aligned.setdefault(role, []).append(
                        (item, years[0], title[0] if title else "")
                    )
        if (
            len(roles) == 2
            and all(len(aligned.get(r, [])) == 1 for r in roles)
            and len(
                {
                    (
                        aligned[r][0][0].get("document_id"),
                        aligned[r][0][0].get("article_label"),
                    )
                    for r in roles
                }
            )
            == 1
            and all(
                aligned[r][0][2]
                for r in roles
                if re.search(r + "[^？?。]{0,12}职称", q)
            )
            and any(aligned[r][0][2] for r in roles)
        ):
            return {
                "paragraphs": [
                    {
                        "text": r
                        + "的要求为"
                        + years
                        + ("，" + rank if rank else "")
                        + "。",
                        "evidence_ids": [item["id"]],
                    }
                    for r in sorted(roles, key=q.index)
                    for item, years, rank in aligned[r]
                ],
                "missing": [],
            }
    if (
        "罚款" in q
        and "措辞" in q
        and "分别" in q
        and "一般情形" in q
        and "个人" not in q
    ):
        # Pair ordinary-case penalty verbs with their own numbered conduct.
        matched = []
        for item, intro, body in entries:
            act = body.split("、")[0].replace("按照", "按")
            fine = re.search(
                r"(可以处|并处|可处)([^，；。]{2,32}罚款)", intro.split("；")[0]
            )
            if (
                len(act) >= 6
                and act in q.replace("按照", "按")
                and fine
                and fine[1] in q
            ):
                matched.append((act, item, fine[0]))
        if (
            len(matched) == 2
            and len({a for a, _, _ in matched}) == 2
            and len({row.get("document_id") for _, row, _ in matched}) == 1
        ):
            return {
                "paragraphs": [
                    {
                        "text": f"{act}，条文措辞为“{penalty}”。",
                        "evidence_ids": [row["id"]],
                    }
                    for act, row, penalty in matched
                ],
                "missing": [],
            }
    # For a single explicitly named substance or object, match the complete
    # preceding action in one item. No site-specific judgement is made.
    if len(entries) == 1 and not re.search("是否|现场|本项目|我厂", q):
        item, intro, body = entries[0]
        seek = re.search(
            r"([\u4e00-\u9fff]{4,18})(?:哪一种|哪种|什么)(?:物质|气体|液体|材料)", q
        )
        if seek:
            match = re.search(
                re.escape(seek[1]) + r"([\u4e00-\u9fff]{2,8})$", _norm(body)
            )
            if match:
                return {
                    "paragraphs": [
                        {"text": match[1] + "。", "evidence_ids": [item["id"]]}
                    ],
                    "missing": [],
                }
    # Match the same conduct in a prohibition and a proportional penalty.
    # Do not substitute a multiplier from a different class of violation.
    if (
        "违法所得" in q
        and re.search("罚款|罚则", q)
        and re.search("违反|禁止|不得", q)
        and not re.search("无违法所得|没有违法所得|个人|责任人|是否|本项目", q)
    ):
        matched = []
        for ban, header, body in entries:
            if "不得" not in header or "罚款" in header:
                continue
            for sanction, intro, observed in entries:
                if not all(
                    ban.get(k) is not None and ban[k] == sanction.get(k)
                    for k in ("document_id", "document_revision")
                ):
                    continue
                fine = re.search(
                    r"没收违法所得，并处违法所得[^；。]{2,24}罚款，但不得超过[^。，；]{1,14}元",
                    intro,
                )
                if not fine:
                    continue
                for act in set(re.split("[，,]", body)) & set(
                    re.split("[，,]", observed)
                ):
                    if len(act) < 6:
                        continue
                    if act in q or any(
                        (act[z:] + act[:z]) in q for z in range(2, min(len(act) - 2, 5))
                    ):
                        matched.append((ban["id"], sanction["id"], act, fine[0]))
        if len(matched) == 1:
            rule, penalty, act, amount = matched[0]
            return {
                "paragraphs": [
                    {"text": "禁止行为为“" + act + "”。", "evidence_ids": [rule]},
                    {
                        "text": "有违法所得时，" + amount + "。",
                        "evidence_ids": [penalty],
                    },
                ],
                "missing": [],
            }
    # Keep the prohibition separate from the sanction. Cross-link only a unique,
    # identical conduct in the same revision, with the requested penalty stage.
    stages = set(re.findall(r"逾期未改正|情节严重", q))
    if (
        len(stages) == 1
        and re.search("违反|禁止|不得", q)
        and re.search("罚款|罚则|处罚", q)
        and "机构" in q
        and not re.search("责任人|个人|是否|本项目|本公司|我司|从业人员", q)
    ):
        stage = next(iter(stages))
        candidates = []
        for ban, header, act in entries:
            core = _norm(act).removesuffix("等有关工作")
            if not (
                "不得" in header
                and "罚款" not in header
                and len(core) >= 8
                and core in q
            ):
                continue
            for penalty, intro, other in entries:
                if (
                    act != other
                    or "机构" not in intro
                    or not all(
                        ban.get(k) is not None and ban[k] == penalty.get(k)
                        for k in ("document_id", "document_revision")
                    )
                ):
                    continue
                fine = re.search(
                    r"(?:^|[；;])\s*" + stage + r"的[，,]\s*(处[^；;，。]{2,34}罚款)",
                    intro,
                )
                if fine:
                    candidates.append((ban["id"], penalty["id"], fine[1], act))
        if len(candidates) == 1:
            rule, sanction, amount, act_text = candidates[0]
            return {
                "paragraphs": [
                    {"text": "禁止行为为“" + act_text + "”。", "evidence_ids": [rule]},
                    {
                        "text": "机构" + stage + "的，" + amount + "。",
                        "evidence_ids": [sanction],
                    },
                ],
                "missing": [],
            }
    if (
        re.search("罚款|罚则|处罚", q)
        and re.search("禁止|不得", q)
        and re.search("没有违法所得|无违法所得", q)
    ):
        for ban, b_head, act in entries:
            if "不得" not in b_head or len(act) < 8:
                continue
            for penalty, p_head, other in entries:
                if act != other or not all(
                    penalty.get(k) == ban.get(k)
                    for k in ("document_id", "document_revision")
                ):
                    continue
                fine = re.search(
                    r"(?:没有|无)违法所得的[，,]\s*(处[^，。；]{3,40}罚款)", p_head
                )
                if (
                    fine
                    and "罚款" not in b_head
                    and re.search("机构|单位|企业", q)
                    and not re.search("个人|负责人|责任人", q)
                ):
                    return {
                        "paragraphs": [
                            {
                                "text": "禁止行为为“" + act + "”。",
                                "evidence_ids": [ban["id"]],
                            },
                            {
                                "text": "对机构没有违法所得的情形，罚则规定“"
                                + fine[1]
                                + "”。",
                                "evidence_ids": [penalty["id"]],
                            },
                        ],
                        "missing": [],
                    }
    if (
        len(entries) == 1
        and "隔离" in q
        and re.search("防范|防止|预防", q)
        and "事故" in q
        and not re.search("是否|合规|现场|本项目|怎样|怎么办", q)
    ):
        item, intro, body = entries[0]
        pair = re.search(
            r"未对([^，；。]{3,100}?)采取隔离措施，或者未落实防止([^，；。]{2,48}?)等安全措施",
            body,
        )
        if pair and any(
            name in q
            for name in re.findall(
                r"[\u4e00-\u9fff]{3,}(?=[、前])", body.split("前，")[0] + "前"
            )
        ):
            return {
                "paragraphs": [
                    {
                        "text": "条文列举的隔离对象为"
                        + pair[1]
                        + "，另列防止"
                        + pair[2]
                        + "等安全措施。",
                        "evidence_ids": [item["id"]],
                    }
                ],
                "missing": [],
            }
    if (
        len(entries) == 1
        and re.search(r"哪(?:个|一)?区", q)
        and not re.search("本项目|我厂|该项目|是否", q)
    ):
        item, intro, body = entries[0]
        zone = re.search(r"划分?为\s*(\d{1,2}区)", body)
        if zone and any(body[j : j + 4] in q for j in range(len(body) - 3)):
            return {
                "paragraphs": [
                    {
                        "text": "条文中划分为" + zone[1] + "。",
                        "evidence_ids": [item["id"]],
                    }
                ],
                "missing": [],
            }
    if (
        len(entries) == 1
        and re.search(r"情形|哪些|哪种|判定|判为|认定", q)
        and not re.search(r"本项目|该项目|我厂|是否符合|为什么|具体企业", q)
    ):
        item, intro, body = entries[0]
        if "有下列情形之一" in intro and 8 <= len(body) <= 160:
            # Keep the subject list on the correct side of the predicate.
            many = re.fullmatch(
                r"([^，。；与]+、[^，。；与]+)(与.{2,40})，或者(.{2,80})", body
            )
            if many:
                named = [
                    subject
                    for subject in many[1].split("、")
                    if subject in q and len(subject) >= 2
                ]
                if len(named) == 1 and named[0] in many[3]:
                    return {
                        "paragraphs": [
                            {
                                "text": "条文列出的情形为"
                                + named[0]
                                + many[2]
                                + "，或者"
                                + many[3]
                                + "。",
                                "evidence_ids": [item["id"]],
                            }
                        ],
                        "missing": [],
                    }
    return None


def explicit_qualifier(question, known):
    """Project an exception or a progress field only when its binding is unambiguous."""
    q = _norm(question)
    if q.count("?") > 1 or re.search(
        "原因|为何|是否|怎么做|建议|合规|本项目|该项目|我厂", q
    ):
        return None
    # When each listed authority is accountable for its own decisions,
    # never conflate the named actor with every other actor in the enumeration.
    if re.search("谁|哪个部门", q) and "责任" in q and len(known) == 1:
        i, row = next(iter(known.items()))
        if row.get("article_label"):
            m = re.fullmatch(
                r"第[一二三四五六七八九十百0-9]+条(?:第[一二三四五六七八九十百0-9]+款)?\s*"
                r"([\u4e00-\u9fa5]{2,12}部门(?:、[\u4e00-\u9fa5]{2,12}部门)+)以([^，；。]{2,75})为依据，作出(?:相关)?([^，；。]{2,45})决定的，"
                r"(应当对其决定承担[^。；，]{0,10}责任)。?",
                row["text"].strip(),
            )
            if m:
                actors = [a for a in m[1].split("、") if a in q]
                actions = [a for a in m[3].split("、") if a + "决定" in q]
                grounds = [a for a in m[2].split("、") if a in q]
                if (
                    len(actors) == len(actions) == len(grounds) == 1
                    and f"{actors[0]}以{grounds[0]}为依据作出{actions[0]}决定" in q
                ):
                    return {
                        "paragraphs": [
                            {"text": actors[0] + m[4] + "。", "evidence_ids": [i]}
                        ],
                        "missing": [],
                    }
    found = []
    if re.search("例外|排除|除外", q) and re.search("哪|什么", q):
        for i, row in known.items():
            if not row.get("article_label"):
                continue
            for m in re.finditer(
                r"(?:^|[。；\n])(?:第[一二三四五六七八九十百0-9]+条)?\s*除([^。；，\n]{2,55}?)(?:以)?外，([^。；\n]{4,140})",
                row["text"],
            ):
                # Require the operative clause to match the question too.
                if any(m[2][j : j + 4] in q for j in range(len(m[2]) - 3)):
                    found.append((i, "该条明确排除的是“" + m[1] + "”。"))
    elif re.search("整改|改造|落实|执行", q) and re.search(
        "进展|进度|哪一步|什么状态", q
    ):
        for i, row in known.items():
            if not row.get("table_rows"):
                continue
            for line in row["text"].splitlines():
                for cell in line.split("|"):
                    m = re.fullmatch(
                        r"\s*(?:整改|改造|落实|执行)(?:落实|完成)?(?:情况|进展|进度|状态)=([^|。；]{2,60})。?\s*",
                        cell,
                    )
                    if m and any(m[1][j : j + 4] in q for j in range(len(m[1]) - 3)):
                        found.append((i, "表中记录的进展为“" + m[1] + "”。"))
    if len(found) == 1:
        i, text = found[0]
        return {"paragraphs": [{"text": text, "evidence_ids": [i]}], "missing": []}
    return None


def field_instructions(question, known):
    """Preserve the requested dimensions and coverage on multi-part questions."""
    prompts = []
    if _DERIVED_REQUEST.search(_norm(question)) and sum(
        bool(row.get("table_rows")) for row in known.values()
    ) >= 2:
        prompts.append(
            "跨表核对时，先单独列出同一对象、同一适用版本的原始参数和单位，引用参数所在表。"
            "如要求计算，另段列出算式，并与另一表的原文数值核对，该段同时引用参数和对照值的来源。"
            "区分计算值与原文值，缺少参数时不得用对照值倒推。"
        )
    if len({c.get("source") for c in known.values()}) > 1 and re.search(
            "差异|分别|两份|一致|各自|对照|有何区别|对比", question):
        from .qa_ranking import _GENRES, _normalize
        groups = {}
        for i, item in enumerate(known.values(), 1):
            source = _normalize(item.get("source"))
            genres = [group[0] for group in _GENRES
                      if any(term in source for term in group)]
            label = item.get("qa_source_genre") or (genres[0] if len(genres) == 1 else None)
            if label:
                groups.setdefault(label, []).append(f"E{i}")
        if len(groups) > 1:
            # Only fixed, known labels enter the system prompt, never document text.
            allowed = {group[0] for group in _GENRES}
            prompts.append("证据分组如下。" + "。".join(
                name + "对应" + "、".join(ids) for name, ids in groups.items() if name in allowed)
                + "。每份材料单独一段，写明该材料的对象、范围和所问事实，只引本组编号。最后回答相同点或差异并引用双方。不得扩大否定范围，不把一个阶段、物料或用途的结论推广到全公司。不要重复书名或表名。")
    if re.search("同时满足|任一|二者都|缺一不可", question):
        prompts.append("逐字辨认原文的‘或’和‘且’，明确回答是否要求同时成立。")
    if (
        re.search(r"职称|学历|年限|资格", question)
        and question.count("？") + question.count("?") > 1
    ):
        prompts.append(
            "请按不同对象逐一核对所问的年限、职称、学历或资格。第二问独立作答并引具体项，勿只答第一问。"
        )
    if (
        re.search("布置在哪|设置在哪|位置在哪|设在哪", question)
        and len({c.get("source") for c in known.values()}) > 1
    ):
        prompts.append(
            "设备安装位置只以明确写明布置或安装的资料为准，使用区域或服务对象不能代替安装位置。分开列出每份文件的结果，各自引用。"
        )
    if re.search(r"(?i)CTWA|PC-(?:TWA|STEL)|CSTE", question):
        prompts.append(
            "按检测项目、车间和岗位共同定位。各列的单位与大于、小于符号必须一并保留。不同量纲不能互换，采样器具与检测值分别作答、分别引用。"
        )
    return "".join(prompts)


def conflicting_dimensions(question, text):
    """Only reject explicit incompatible units. Do not infer a safe exposure level."""
    return not re.search("噪声|声级", question) and any(
        re.search(r"(?i)(?:PC[-‐]?TWA|CTWA|PC[-‐]?STEL|CSTE)", sentence)
        and re.search(r"(?i)\d\s*dB", sentence)
        for sentence in re.split(r"[。；\n]", text)
    )


def _count_template(question):
    q = re.sub(r"\s+", "", question)
    parts = re.fullmatch(
        r"([\u4e00-\u9fffA-Za-z]{2,24}?)(共有|一共有|有|配有|共计|存有)"
        r"(?:多少|几)([台套个件辆张箱根条本只座名份])([\u4e00-\u9fff]{1,18})"
        r"[？?]?(?:请用(?:阿拉伯)?数字回答[。.]?)?", q,
    )
    if not parts or re.search(r"或|及|分别|预计|暂定|估计|可能|不|未|无|最[多少]|至少|上限|下限", q):
        return None
    return parts.groups()


def _sentence(text):
    return re.sub(r"\s+", "", text).removesuffix("。")


def _literal_count(parts, known):
    """Require one authorized sentence with only the question word replaced."""
    subject, verb, unit, item = parts
    match = None
    for uid, row in known.items():
        text = _sentence(row["text"])
        if subject not in text or item not in text:
            continue
        if (match or row.get("article_label") or row.get("library") != "internal"
                or not re.fullmatch(subject + verb + r"[0-9]+" + unit + item, text)):
            return None
        match = (uid, text)
    return match


def _confirmed_count_request(message, question, verified, known):
    """Only dismiss a repeated request for the literal count in one cited sentence."""
    if len(verified) != 1 or len(verified[0]["evidence_ids"]) != 1:
        return False
    parts = _count_template(question)
    if not parts:
        return False
    subject, _, unit, item = parts
    requested = re.fullmatch(
        r"(?:需要?|缺少|请提供)(?:E[0-9]+或)?(?:其他|更多)?(?:明确|直接|具体)?的?"
        r"(?:来源|证据|资料)(?:来|以)?(?:确认|证明|核实|说明)(.+?)[。.]?",
        re.sub(r"\s+", "", message),
    )
    if not requested or requested[1] not in {
        subject + sep + item + end + noun
        for sep in ("", "的") for end in ("", "的") for noun in ("数量", unit + "数")
    }:
        return False
    return _literal_count(parts, known) == (
        verified[0]["evidence_ids"][0], _sentence(verified[0]["text"].replace("**", ""))
    )


def resolve_echo(question, message, known):
    """A question echoed as the only missing field carries no new evidence."""
    asked = re.sub(r"请用(?:阿拉伯)?数字回答[。.]?$", "", question.strip()).rstrip("？?")
    if not asked or len(asked) > 160 or message.strip().rstrip("？?。") != asked:
        return None
    parts = _count_template(question)
    if parts and (match := _literal_count(parts, known)):
        uid, text = match
        return {"paragraphs": [{"text": text, "evidence_ids": [uid]}], "missing": []}
    return _gap("本次检索未能确认所问事实，请核对相关原始记录。")


def redundant_request(message, question, verified, known):
    """Recognize a redundant document request only against a verified source.

    Do not remove a request for a field, measurement, proof, or a different
    version. Both the visible answer and the cited text must supply the fact.
    """
    if not verified or re.search(
        r"版本|原件|全文|记录|是否实施|现场|实测|现行|有效期|另需|补充资料", question
    ):
        return False
    if _confirmed_count_request(message, question, verified, known):
        return True
    description = re.fullmatch(
        r"(.{4,100})中关于([\u4e00-\u9fff]{4,16})的(?:具体|详细)(?:描述|说明|表述)[。]?",
        message,
    )
    complete = re.fullmatch(
        r"(.{4,100})的完整版本[，,]以确认(?:具体的)?([\u4e00-\u9fff]{4,32})[。]?",
        message,
    )
    if not (description or complete):
        return False
    name, subject = (description or complete).groups()
    for paragraph in verified:
        for uid in paragraph["evidence_ids"]:
            row = known[uid]
            title = _norm(row.get("source", "").rsplit(".", 1)[0])
            if _norm(name) != title and not (
                len(name) >= 6 and name in question and title.endswith(_norm(name))
                and row.get("document_id")
                and len({(v.get("document_id"), v.get("document_revision")) for v in known.values()}) == 1
            ):
                continue
            answer, source = _norm(paragraph["text"]), _norm(row["text"])
            if description and subject in question:
                for negative in ("无", "没有", "不存在", "不涉及", "不产生"):
                    phrase = negative + subject
                    if phrase in source and phrase in answer and "是否" not in answer:
                        return True
            if complete and re.search("核对|依据|根据", question):
                fields = re.split("和|以及", subject)
                terms = [term.removesuffix("要求") for term in fields]
                if (
                    all(len(x) >= 2 and x in answer and x in source for x in terms)
                    and max(map(len, terms)) >= 6
                    and re.search("根据|依据", answer)
                    and re.search("根据|依据", source)
                ):
                    return True
    return False
