"""Render the QA comparison entirely in memory, with no external resources."""

from base64 import b64encode
from hashlib import sha256
from html import escape

_STAGES = {"blind": "首次盲测", "development": "开发集对照"}
_GROUPS = {
    "A": "原流程",
    "B": "BGE 重排",
    "C": "Docling、Haystack 和 BGE",
    "R": "揭盲后同题回归",
}
_SCORES = {2: "正确", 1: "部分正确", 0: "错误"}
_CHANGES = {
    "gain": "改善",
    "loss": "退步",
    "same": "持平",
    "unknown": "缺少对照",
}

_STYLE = """
*{box-sizing:border-box}
:root{--ink:#142f40;--dim:#506573;--line:#d8e0e2;--teal:#006e65;--bg:#f3f6f6}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.6 system-ui,"PingFang SC","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
main{max-width:1336px;margin:auto;padding:32px clamp(14px,4vw,48px) 60px}
h1,h2,h3,p,ul,dl{margin:0}
h1{font-size:clamp(24px,3.7vw,38px);line-height:1.35;margin:9px 0}
h2{font-size:22px;margin:30px 0 12px}
h3{font-size:17px}
header{background:#123449;color:white;border-radius:16px;padding:clamp(20px,3.6vw,42px);display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:20px}
header p{color:#d4e4ed}header .kicker{color:#88e4cb;letter-spacing:.09em;font-weight:700}
.hero{border-left:3px solid #68dbbb;padding-left:20px}
.hero strong{display:block;line-height:1.24;font-size:40px}
.notice{background:#fff8e8;color:#72460f;border-left:4px solid #c8811c;padding:13px 16px;margin-top:16px;border-radius:4px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,310px),1fr));gap:14px;align-items:start}
.card,details,.controls{background:#fff;border:1px solid var(--line);border-radius:12px}
.card{padding:18px;height:100%;border-top:4px solid #9cacb5}
.selected{border-top-color:var(--teal)}
.review{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,330px),1fr));gap:18px}
.review .card,.answer.reviewed{background:#fffaf1;border-color:#d4b77a}
.row{display:flex;gap:10px;align-items:center;justify-content:space-between;flex-wrap:wrap}
.tag{display:inline-block;font-size:13px;line-height:1.6;border-radius:5px;padding:2px 8px;background:#eaf0f4;color:#365265;font-weight:600}
.ok{background:#e2f5ee;color:#00624f}
.bad{background:#ffebe8;color:#9e332a}
.part{background:#fff1d3;color:#855100}
.rate{margin-top:14px;font-size:30px;font-weight:720}
progress{display:block;width:100%;accent-color:var(--teal);height:12px;margin:4px 0 10px}
table{border-collapse:collapse;width:100%;font-size:14px}
th,td{text-align:right;border-bottom:1px solid var(--line);padding:7px 0}
th:first-child{text-align:left}
th{font-weight:600}
.muted,dt,th{color:var(--dim);font-size:13px}
.card dl{display:grid;grid-template-columns:1fr auto 1fr auto;gap:6px 10px;margin:14px 0}
dd{margin:0;font-weight:600}
.card p{margin-top:4px}
.controls{display:flex;gap:14px;flex-wrap:wrap;padding:15px;margin:14px 0;align-items:flex-end}
label{font-size:13px;font-weight:600;color:var(--dim)}
.search{flex:1 0 min(230px,100%)}
select,input,button{display:block;width:100%;padding:8px 12px;font:inherit;font-size:14px;color:var(--ink);border-radius:7px;border:1px solid #b6c5cb;background:white;height:40px;margin-top:4px}
button{width:auto;background:var(--ink);color:white;border-color:transparent}
button,select,summary{cursor:pointer}
:focus-visible{outline:3px solid #168675;outline-offset:3px}
output{font-size:14px;color:var(--dim)}
details{margin:10px 0}
summary{padding:15px 18px}
summary::marker{color:var(--teal)}
summary:hover{background:#f9fbfc;border-radius:12px}
summary .tag{margin:2px 4px 2px 0}
.question{display:block;font-weight:650;font-size:17px;margin:8px 0 2px;white-space:pre-wrap}
.content{padding:0 16px 16px}
.reference,.answer{border-radius:8px;padding:16px}
.reference{background:#eff5f8;margin-bottom:12px}
.answer{border:1px solid var(--line);height:100%}
.answer.selected{border:1px solid #7cbdb3}
.content h4{font-size:13px;color:var(--dim);margin:12px 0 3px}
.content p,li{white-space:pre-wrap}
ul{padding-left:19px}
.error{color:#962e23}
[hidden]{display:none!important}
@media(max-width:550px){main{padding-top:14px}.controls label{width:100%}.controls button{width:100%}.card dl{grid-template-columns:1fr auto}.content{padding:0 9px 9px}.content .grid{grid-template-columns:1fr}.hero strong{font-size:32px}}
@media print{body{background:white}.controls,output{display:none}.card,.answer{break-inside:avoid}header{color:var(--ink);background:white}header p,header .kicker{color:var(--ink)}}
"""

_SCRIPT = r"""
const byId = id => document.getElementById(id);
const controls = byId('filters');
const items = Array.from(document.querySelectorAll('details.record'), el =>
  ({el, text: el.textContent.toLowerCase()}));
function filterRows() {
  const stage = byId('stage').value;
  const group = byId('category').value;
  const outcome = byId('outcome').value;
  const terms = byId('keyword').value.toLowerCase().trim().split(/\s+/);
  let count = 0;
  for (const {el, text} of items) {
    const d = el.dataset;
    const visible = (!stage || d.stage === stage) && (!group || d.category === group)
      && (!outcome || d.flags.split(' ').includes(outcome))
      && terms.every(term => text.includes(term));
    el.hidden = !visible;
    if (visible) count++;
  }
  byId('count').textContent = '显示 ' + count + ' / ' + items.length + ' 题';
  byId('empty').hidden = count !== 0;
}
controls.addEventListener('input', filterRows);
controls.addEventListener('change', filterRows);
byId('reset').addEventListener('click', () => {
  controls.querySelectorAll('input,select').forEach(el => { el.value = ''; });
  filterRows();
});
byId('toggle').addEventListener('click', () => {
  const visible = items.filter(({el}) => !el.hidden);
  const expand = visible.some(({el}) => !el.open);
  visible.forEach(({el}) => { el.open = expand; });
});
filterRows();
"""


def _safe(value):
    return escape(str(value)) if value is not None else ""


def _items(values, fallback="无记录"):
    if isinstance(values, str):
        values = [values]
    body = "".join(f"<li>{_safe(x)}</li>" for x in (values or []) if x)
    return f"<ul>{body}</ul>" if body else f'<p class="muted">{_safe(fallback)}</p>'


def _rate(metric):
    total = int(metric.get("total", 0))
    return int(metric["correct"]) / total if total else None


def _percent(metric):
    rate = _rate(metric)
    return f"{rate:.1%}" if rate is not None else "—"


def _seconds(value):
    return f"{float(value):.2f} 秒" if value is not None else "—"


def _hero(summary, selected):
    blind = summary.get("blind", {})
    result = blind.get(selected, {}).get("全部", {})
    baseline = blind.get("A", {}).get("全部", {})
    rate = _rate(result)
    base = _rate(baseline)
    detail = "尚无盲测结果"
    if rate is not None:
        detail = f"答对 {int(result['correct'])} / {int(result['total'])} 题"
        if base is not None:
            detail += f"　比 A 组 {(rate - base) * 100:+.1f} 个百分点"
    return f"""<header>
<div><p class="kicker">专业问答 · 本地评测</p><h1>开源 RAG 对照报告</h1>
<p>模型　{_safe(summary.get("model"))}</p></div>
<div class="hero"><p>{selected} 组首次盲测整体正确率</p>
<strong>{_percent(result)}</strong><p>{detail}</p></div></header>
<p class="notice">本次只在同一项目的新文件上做了小样本盲测，采用 AI 复核。
D 组未执行。结果不能代表其他项目的准确率，也不足以证明新题能稳定达到 90%。</p>"""


def _card(group, metric, selected):
    overall = metric["全部"]
    chosen = group == selected
    badge = '<span class="tag ok">入选对照</span>' if chosen else ""
    rows = []
    for label in ("可答", "缺证", "全部"):
        m = metric[label]
        rows.append(
            f'<tr><th scope="row">{label}</th><td>{int(m["correct"])}/{int(m["total"])}</td>'
            f"<td>{_percent(m)}</td><td>{int(m['partial'])}</td><td>{int(m['errors'])}</td></tr>"
        )
    stats = [
        ("用时中位数", _seconds(metric.get("median_seconds"))),
        ("检索中位数", _seconds(metric.get("median_retrieval"))),
        ("BGE 评分对", int(metric.get("bge_pairs", 0))),
        ("融合题数", int(metric.get("haystack", 0))),
        ("增强分片", int(metric.get("docling_records", 0))),
        ("自动重试", int(metric.get("repairs", 0))),
    ]
    if loc := metric.get("locations"):
        stats.extend(
            [
                ("位置命中", f"{int(loc['retrieved'])}/{int(loc['targets'])}"),
                ("位置引用", f"{int(loc['cited'])}/{int(loc['targets'])}"),
            ]
        )
    data = "".join(f"<dt>{k}</dt><dd>{v}</dd>" for k, v in stats)
    changes = ""
    if group != "A":
        for key, label in (("gained", "新增答对"), ("lost", "原本答对后失分")):
            ids = metric.get(key) or []
            detail = "、".join(_safe(i) for i in ids)
            changes += f'<p class="muted">{label} {len(ids)} 题　{detail}</p>'
    return f"""<article class="card{" selected" if chosen else ""}">
<div class="row"><h3>{group} 组 · {_GROUPS[group]}</h3>{badge}</div>
<div class="rate">{_percent(overall)}</div>
<progress aria-label="整体正确率" max="1" value="{_rate(overall) or 0}"></progress>
<table><thead><tr><th>题型</th><th>答对/题数</th><th>正确率</th><th>部分</th><th>异常</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table><dl>{data}</dl>{changes}</article>"""


def _score(answer):
    if answer.get("error"):
        return None
    value = answer.get("score")
    return value if value in _SCORES else None


def _badge(group, answer):
    score = _score(answer)
    label = _SCORES.get(score, "异常" if answer.get("error") else "未评分")
    style = {0: "bad", 1: "part", 2: "ok"}.get(score, "bad")
    suffix = f" {score}/2" if score is not None else ""
    return f'<span class="tag {style}">{group} 组 {label}{suffix}</span>'


def _answer(group, answer, selected):
    error = answer.get("error")
    failure = f'<p class="error">{_safe(error)}</p>' if error else ""
    return f"""<article class="answer{" selected" if group == selected else " reviewed" if group == "R" else ""}">
<div class="row"><h3>{_GROUPS[group]}</h3>{_badge(group, answer)}</div>
<span class="muted">用时 {_seconds(answer.get("seconds"))}</span>{failure}
<h4>回答原文</h4>{_items(answer.get("text"), "未返回回答")}
<h4>缺失信息</h4>{_items(answer.get("missing"), "未列出缺项")}
<h4>评分理由</h4><p>{_safe(answer.get("reason") or "未记录")}</p>
<h4>实际引用</h4>{_items(answer.get("actual_citations"), "未提供引用")}</article>"""


def _record(row, selected):
    stage, category = row["stage"], row["type"]
    answers = row["answers"]
    groups = [g for g in _GROUPS if g in answers]
    old, new = (_score(answers.get(group, {})) for group in ("A", selected))
    change = "unknown"
    if old is not None and new is not None:
        change = "gain" if new > old else "loss" if new < old else "same"
    flags = [change]
    if new != 2:
        flags.append("miss")
    if new == 0:
        flags.append("wrong")
    if any(a.get("error") for a in answers.values()):
        flags.append("error")
    if old != 2:
        flags.append("original")
    if "R" in answers and _score(answers["R"]) != 2:
        flags.append("residual")
    badges = "".join(_badge(g, answers[g]) for g in groups)
    panels = "".join(_answer(g, answers[g], selected) for g in groups)
    return f"""<details class="record" data-stage="{_safe(stage)}" data-category="{_safe(category)}" data-flags="{" ".join(flags)}">
<summary><span class="tag">{_STAGES[stage]}</span> <b>{_safe(row["id"])}</b>
<span class="muted">　{_safe(category)} · {_safe(row.get("kind"))}</span>
<span class="question">{_safe(row["question"])}</span>
{badges}<span class="tag">{selected} 组{_CHANGES[change]}</span></summary>
<div class="content"><div class="reference grid">
<div><h3>预期答案</h3>{_items(row.get("expected"), "未提供预期答案")}</div>
<div><h3>判定依据</h3>{_items(row.get("gold_citations"), "未标注依据")}</div>
</div><div class="grid">{panels}</div></div></details>"""


def _digest(text):
    return b64encode(sha256(text.encode("utf-8")).digest()).decode("ascii")


def render_report(summary, rows):
    """Return one offline report. Only fixed code and CSS enter executable contexts."""
    selected = summary["selected"]
    if selected not in ("B", "C"):
        raise ValueError("所选组应为 B 或 C")
    sections = []
    for stage, title in _STAGES.items():
        metrics = summary.get(stage, {})
        cards = "".join(_card(g, metrics[g], selected) for g in _GROUPS if g in metrics)
        if cards:
            sections.append(
                f'<section><h2>{title}</h2><div class="grid">{cards}</div></section>'
            )
    review = ""
    residual = ""
    if regression := summary.get("regression"):
        review = f"""<section><h2>修复回归 · 已看过的问题</h2><div class="review">
{_card("R", regression, selected)}
<div class="card"><h3>与首次盲测分开看</h3>
<p>R 组在看过上述新题和失分原因后做了修改。它用同一批原件、问题和评分标准重新作答，增减题数相对 {selected} 组计算。该组成绩只反映已见题的修复效果。</p>
<p>黄色卡片列出修后回答。表格按机构逐行取值，两个日期有明确出处时按自然日计算。对无法核实的内容，保留可确认的缺项。</p>
<p>检索和引用按原文位置统计。同一张表内即使漏掉正确的行，也可能计为位置命中。模型自动重试包含在单题耗时中。</p></div></div></section>"""
        residual = '<option value="residual">修后仍未完全答对</option>'
    records = [_record(row, selected) for row in rows]
    policy = (
        f"default-src 'none'; style-src 'sha256-{_digest(_STYLE)}'; "
        f"script-src 'sha256-{_digest(_SCRIPT)}'; base-uri 'none'; form-action 'none'"
    )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{policy}">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>开源 RAG 对照报告</title><style>{_STYLE}</style></head><body><main>
{_hero(summary, selected)}
{"".join(sections)}
<p class="muted">正确率仅计完全正确的回答。部分正确不计入答对题数。开发集用于选择方案，首次盲测单独统计。</p>
{review}
<section><h2>逐题复核</h2>
<p>按题目展开查看原文与依据。改善和退步按 {selected} 组相对 A 组的得分变化判断，异常单列。</p>
<div class="controls" id="filters">
<label>阶段<select id="stage"><option value="">全部阶段</option>
<option value="blind">首次盲测</option><option value="development">开发集对照</option></select></label>
<label>题型<select id="category"><option value="">全部题型</option>
<option>可答</option><option>缺证</option></select></label>
<label>结果<select id="outcome"><option value="">全部结果</option>
<option value="wrong">{selected} 组答错</option><option value="miss">{selected} 组未完全答对</option>
<option value="original">A 组未完全答对</option><option value="gain">改善</option>
<option value="loss">退步</option><option value="same">持平</option>
<option value="error">存在异常</option>{residual}</select></label>
<label class="search">关键词<input type="search" id="keyword" autocomplete="off" placeholder="题号、问题、回答或依据"></label>
<button id="reset" type="button">重置筛选</button><button id="toggle" type="button">展开或收起全部</button></div>
<output id="count" aria-live="polite">共 {len(records)} 题</output>
<p id="empty" hidden>没有符合条件的题目。</p>
{"".join(records)}</section></main><script>{_SCRIPT}</script></body></html>"""
