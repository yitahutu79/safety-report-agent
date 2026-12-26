"""Local, extractive reading aids. Each suggestion points to an original block."""
import re

GUIDE_VERSION = 3
INDUSTRIES = {
    "工贸": "工贸 冶金 印刷 有色 金属加工 轻工 建材 机械制造 纺织 商贸",
    "危化": "危险化学品 危化 易燃 化工企业 危险化学物质",
    "矿山": "矿山 煤矿 矿井 井下 尾矿库",
    "交通": "道路运输 交通运输 道路交通 水路运输 港口运输 危险货物运输",
    "建筑": "建筑施工 建设工程 施工现场 建筑工程 建筑安全 施工单位",
}
# A match recommends a review topic, never a legal finding or emergency instruction.
SCENARIOS = (
    ("有限空间作业", "有限空间 受限空间", "核对作业清单、审批及监护记录是否覆盖所列场所。", "有限空间事故专项处置"),
    ("火灾与动火", "火灾 动火 消防", "核对涉及场所、消防设施检查及动火审批记录。", "火灾事故现场处置方案"),
    ("爆炸风险", "爆炸 粉尘爆燃", "核对危险场所划分与设备清单是否一致。", "火灾爆炸专项预案"),
    ("危险物料泄漏", "泄漏 泄露", "核对涉及物料、储存地点与泄漏记录。", "危险化学品泄漏处置"),
    ("中毒或窒息", "中毒 窒息", "核对风险辨识记录中涉及的物质与作业环节。", "中毒窒息事故现场处置方案"),
    ("电气作业", "触电 带电作业 临时用电", "核对电气设施检查记录与作业人员资质。", "触电事故现场处置方案"),
    ("高处作业", "高处作业 高处坠落", "核对作业位置、审批和防护检查记录。", "高处坠落事故现场处置方案"),
    ("矿山作业", "冒顶 透水 瓦斯", "核对矿井风险清单与涉及作业区域。", "矿山事故专项预案"),
    ("机械设备", "机械伤害 机械设备 生产设备 生产装备 起重机械", "核对设备台账、检验记录及适用型号。", "机械伤害事故处置方案"),
    ("交通运输", "交通事故 道路运输 危险货物运输", "核对运输方式、车辆及相关资质记录。", "交通运输事故专项预案"),
    ("教育培训", "安全培训 教育培训 作业资格", "核对培训范围、考核记录及证书有效期。", ""),
    ("应急管理", "应急预案 应急演练", "核对预案版本、责任分工与演练记录。", "生产安全事故应急预案"),
)
CONSTRAINT = re.compile(r"禁止|不得|严禁|不准|不应|必须|应当|须按|应(?:设置|建立|符合|采取|进行|配备|满足|按照|及时|当|有|对|由|保持|制订|制定|在|确保|保存|具备|提供|采用|检查|安装|明确|防止|使用|根据|定期)|要求(?:企业|单位|各|从业人员)")
ITEM = re.compile(r"^(?:[（(][一二三四五六七八九十百〇零0-9]+[）)]|[0-9]+[、)）])")


def interpret_guide(text, chunks):
    tags = [tag for tag, words in INDUSTRIES.items() if any(w in text for w in words.split())]
    paragraphs = []
    for item in chunks or [{"text": text}]:
        for p in item.get("text", "").splitlines():
            if p.strip():
                paragraphs.append((p.strip(), item.get("locator") or f"paragraph[{len(paragraphs)+1}]"))
    clauses, scope, checks, risks, plans, scenes = [], [], [], [], [], []
    parent = None
    for p, location in paragraphs:
        line = {"text": p, "locator": location}
        if len(scope) < 10 and re.search(r"适用范围|适用于|本(?:标准|规定|办法|规程|条例|规范|法|文件).{0,36}适用", p):
            scope.append(line)
        if parent is not None and ITEM.match(p):
            parent.setdefault("items", []).append(line)
            continue
        parent = None
        if not CONSTRAINT.search(p):
            continue
        if len(clauses) < 300:
            kind = "禁止" if re.search("禁止|不得|严禁|不准|不应", p) else "必须" if "必须" in p else "要求"
            clause = dict(line, type=kind)
            clauses.append(clause)
            if p.endswith(("：", ":")):
                parent = clause
        if len(checks) < 24:
            for sentence in re.split(r"(?<=[。！？])", p):
                match = CONSTRAINT.search(sentence)
                if match:
                    checks.append({"text": sentence.strip(), "locator": location, "keyword": match.group()})
                    break
    for scene, words, prompt, topic in SCENARIOS:
        for p, loc in paragraphs:
            word = next((w for w in words.split() if w in p), "")
            if not word:
                continue
            ref = {"basis": word, "locator": loc}
            scenes.append({"name": scene, **ref})
            risks.append({"text": prompt, **ref})
            if topic:
                plans.append({"topic": topic, "status": "建议核对", **ref})
            break
    if not risks and checks:
        risks.append({"text": "核对条款适用对象、执行责任和留存的证明材料。", "basis": checks[0]["keyword"],
                      "locator": checks[0]["locator"]})
    return {"guide_version": GUIDE_VERSION, "industry_tags": tags or ["通用安全"],
            "scope_clauses": scope, "scenarios": scenes, "mandatory_clauses": clauses,
            "compliance_checks": checks, "risk_prompts": risks, "emergency_matches": plans}


def match_emergency_plan(match, plan, chunks):
    """Find one verifiable scene reference. Callers supply only authorized plan text."""
    basis = match["basis"]
    words = next((words.split() for _, words, _, topic in SCENARIOS
                  if topic == match["topic"] and basis in words.split()), [])
    keywords = [basis, *(word for word in words if word != basis)]
    result = {"id": plan["id"], "name": plan["name"], "revision": plan["current_revision"]}
    # Prefer the regulation's original term over a related scenario term, even
    # when the latter occurs earlier. Retain only a short, unmodified passage.
    for word in keywords:
        for index, chunk in enumerate(chunks, 1):
            text = chunk.get("text") or ""
            start = text.find(word)
            if start < 0:
                continue
            left = max(0, start - 48, text.rfind("\n", 0, start) + 1)
            right = min(len(text), start + len(word) + 72)
            excerpt = text[left:right].partition("\n")[0].strip()
            return {**result, "match_type": "body", "keyword": word, "excerpt": excerpt,
                    "locator": chunk.get("locator") or f"chunk[{index}]"}
    # For a preview-only plan the authorized title is the only evidence.
    for word in keywords:
        if word in plan["name"]:
            return {**result, "match_type": "title", "locator": "文件名", "keyword": word, "excerpt": ""}
    return None
