"""Render an offline case-by-case comparison of independent Construct scores."""

import argparse
import csv
import json
import os
from html import escape
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[3]
RESEARCH = ROOT / "research/construct_budget_20261212"
VIEWS = {
    "recall": {
        "acceptance": "需求验收",
        "cross": "轨迹交叉",
        "risks": "实现风险",
        "rank_usage": "用法排序",
    },
    "selection": {"rank_code": "代码排序", "sensitivity": "敏感性"},
    "woven": {"woven": "合并提案"},
}
LABELS = {
    "contrast": "命中 · R 对照",
    "blocked": "命中 · R 阻塞",
    "miss": "漏检",
    "unknown": "待定",
}


def table(paths):
    rows = {}
    for path in paths:
        with path.open() as f:
            for row in csv.DictReader(f, delimiter="\t"):
                sid = row["case"]
                if sid in rows:
                    raise ValueError(f"duplicate {sid} in {path}")
                rows[sid] = row
    return rows


def report(out, scores, costs=None):
    views = {
        key: table(RESEARCH / f"{key}_{part}.tsv" for part in "abc") for key in VIEWS
    }
    versions = [
        (json.loads((p / "summary.json").read_text()), table([p / "evidence.tsv"]))
        for p in scores
    ]
    cases = sorted(views["woven"])
    if len(cases) != 37 or any(sorted(rows) != cases for rows in views.values()):
        raise ValueError("expected the same 37 cases in all static reviews")

    parts = [HEADER]
    options = []
    if costs:
        design = json.loads((costs / "summary.json").read_text())
        v2_static = design["used"]["total_tokens"]
        v2_total = v2_static + versions[1][0]["usage"]["total_tokens"]
        parts.append("""<p style="grid-column:1/-1">目标为每份交付至多 10 个探针、至少 30 份同因命中、总 token 低于 V2 的一半。
总量包含静态设计、生成、推理及缓存命中。V1 有两次请求未取得用量，只列已记录值。</p>""")
    previous = None
    for i, (summary, rows) in enumerate(versions, 1):
        hits = {s for s, row in rows.items() if row["status"] == "hit"}
        if (
            sorted(rows) != cases
            or summary["submissions"] != len(cases)
            or len(hits) != summary["hit_count"]
        ):
            raise ValueError(f"V{i}: scores and evidence disagree")
        name = escape(Path(summary["run"]).name)
        options.append(f'<option value="{i - 1}">V{i}</option>')
        blocked = sum(r["comparison"] == "blocked" for r in rows.values())
        unknown = sum(r["status"] == "unknown" for r in rows.values())
        parts.append(f"""<article><b>V{i}</b> <small>{name}</small>
<div><strong>{len(hits)}</strong> / {len(cases)} 同因命中</div>
<p>R 对照 {len(hits) - blocked}　R 阻塞 {blocked}　漏检 {len(cases) - len(hits) - unknown}　待定 {unknown}</p>
<small>每案 {summary["slots_per_case"]} 个名额 · 执行 {summary["native_attempts"]} 次 · 准入 {summary["probes"]} 项</small>""")
        if costs:
            generation = summary["usage"]["total_tokens"]
            if i <= 2:
                binding = design["used_by_stage"]["binding"]["total_tokens"]
                static = v2_static - binding if i == 1 else v2_static
                decision = "已记录用量" if i == 1 else "比较基线"
            else:
                bill = json.loads((scores[i - 1] / "budget.json").read_text())
                static = bill["static_usage"]["total_tokens"]
                if bill["v2_tokens"] != v2_total:
                    raise ValueError("inconsistent baseline cost")
                decision = "缺用量"
                if bill["usage_complete"]:
                    result = "达标" if bill["meets_goal"] else "未达标"
                    decision = f"较 V2 节省 {bill['saved_fraction']:.2%} · {result}"
            parts.append(f"""<p><b>{static + generation:,} token</b> · {decision}<br>
<small>设计 {static:,}　生成 {generation:,}</small></p>""")
        if previous is not None:
            for label, diff in (
                ("新增命中", hits - previous),
                ("失去命中", previous - hits),
            ):
                parts.append(
                    f"<div>较 V{i - 1} {label} {len(diff)}　{' '.join(sorted(diff))}</div>"
                )
        previous = hits
        parts.append("</article>")

    def link(path, label):
        url = quote(os.path.relpath(path.resolve(strict=True), out.parent))
        return f'<a href="{url}" target="_blank" rel="noopener">{label} ↗</a>'

    def metrics(sid=None):
        for view, fields in VIEWS.items():
            for key, label in fields.items():
                rows = views[view]
                value = (
                    rows[sid][key] if sid else sum(r[key] != "-" for r in rows.values())
                )
                yield f"<div>{label}<b>{escape(str(value))}</b></div>"

    parts.append(f"""</section><h2>静态潜力</h2>
<p>各视角中明确给出候选刺激与观察的案例数，分母均为 37。各列可能重叠，未计入实测分数。</p>
<section class="metrics">{"".join(metrics())}</section><h2>逐案证据</h2>
<div id="tools"><label>筛选版本 <select id="version">{"".join(options)}</select></label>
<select id="status" aria-label="结论"><option value="">全部结论</option><option value="hit">命中</option>
<option value="miss">漏检</option><option value="blocked">R 阻塞</option>
<option value="contrast">R 对照</option><option value="unknown">待定</option></select>
<input type="search" placeholder="案例号，如 S032" aria-label="案例号">
<button id="toggle">展开当前</button><output aria-live="polite"></output></div>""")
    for sid in cases:
        badges, columns = [], []
        for i, (summary, rows) in enumerate(versions, 1):
            row = rows[sid]
            state = row["comparison"] or row["status"]
            badge = f'<span class="{state}">V{i}　{LABELS[state]}</span>'
            badges.append(badge)
            run = ROOT / summary["run"] / "cases" / sid / "agentic_construct"
            links = []
            if row["status"] == "hit":
                event = ROOT / row["receipt"]
                source = run / "exec" / json.loads(event.read_text())["exec_dir"]
                links.append(link(source / "probe_run.txt", "探针源码"))
                label = f"名额 {row['slot_rank']} · 冻结序号 {row['rank']} · 原事件"
            else:
                event = (
                    ROOT / summary["evaluation"] / "cases" / sid / "observations.json"
                )
                label = "本案复测记录"
            links.append(link(event, label))
            links.append(link(run / "selection.json", "执行前排序"))
            note = escape(row["reference_note"])
            columns.append(f"""<article>{badge}<h3>{escape(row["mechanism"])}</h3>
<p>{escape(row["evidence"])}</p>{f'<p class="note">{note}</p>' if note else ""}
{"　".join(links)}</article>""")
        merged = views["woven"][sid]["woven"]
        desc = "合并提案 −" if merged == "-" else f"合并提案 {merged}"
        benchmark = (
            ROOT
            / "results/behavioral_masking/20261109_combination_alternatives_n88_r01"
            / "cases"
            / sid
            / "evaluation_failures.json"
        )
        parts.append(f"""<details id="{sid}"><summary><b>{sid}</b><small>{escape(desc)}</small>{"".join(badges)}</summary>
<section>{"".join(columns)}</section><div class="basis">{link(benchmark, "原评测失败记录")}　<b>静态提案序号</b>　− 表示未标记
<div class="metrics">{"".join(metrics(sid))}</div>""")
        for view, title in zip(VIEWS, ("初始视角", "排序与敏感性", "合并后")):
            parts.append(
                f"<p><b>{title}</b>　{escape(views[view][sid]['remarks'])}</p>"
            )
        parts.append("</div></details>")
    with out.open("x") as f:
        f.write("\n".join([*parts, FOOTER]))


HEADER = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>EviWeave · Construct 同因命中</title>
<style>
*{box-sizing:border-box}body{margin:auto;padding:36px 4% 80px;max-width:1220px;background:#f6f7f9;color:#1c3145;font:15px/1.65 system-ui,sans-serif;overflow-wrap:anywhere}
header{color:#176653;font-weight:700;letter-spacing:.12em}h1,h3,p{margin:.45em 0}h2{font-size:20px;margin:26px 0 4px}
section,.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,310px),1fr));gap:12px}
article,details,.metrics{background:white;border:1px solid #d8e0e6;border-radius:12px}article,.basis{padding:18px}
strong{font-size:36px;color:#146352}small,.note,.metrics{color:#52677c;font-size:14px}.note{border-left:3px solid #bed1d9;padding-left:10px}
.metrics{grid-template-columns:repeat(auto-fit,minmax(90px,1fr));text-align:center;padding:12px;margin:10px 0;font-size:13px}
.metrics b{display:block;font-size:19px;color:#304e73}.metrics div:last-child b{color:#176653}
#tools,summary{display:flex;gap:10px;align-items:center;flex-wrap:wrap}#tools{position:sticky;top:0;background:#f6f7f9;padding:12px 0}
input,select,button{font:inherit;color:inherit;padding:6px 10px;border-radius:7px;border:1px solid #c5d1dd;background:white}
input{width:175px}button,summary{cursor:pointer}output{margin-left:auto}details{margin-top:7px}
summary{padding:12px 18px}summary b{font-variant-numeric:tabular-nums}summary small{margin-right:auto}
summary:after{content:"＋"}details[open] summary:after{content:"−"}details[open]{border-color:#7b9da8}
summary:hover,button:hover{background:#eef4f6;border-radius:10px}details article{border:0;border-top:1px solid #dae3e8;border-radius:0}
span{font-size:13px;padding:3px 9px;font-weight:600;border-radius:6px;background:#e7eef4}
.contrast{background:#dcf3ea;color:#145746}.blocked{background:#ffedc4;color:#724605}.miss{background:#fce6e3;color:#8d312c}
.basis{background:#f6f9fc;border-radius:0 0 12px 12px;font-size:14px}a{color:#1a5f89}
@media(max-width:600px){body{padding-top:16px}h1{font-size:24px}summary small{flex:1 1 65%}#tools{position:static}}
</style><header>EVIWEAVE　/　CONSTRUCT</header><h1>测试复现了哪些失败原因？</h1>
<p>交付版首次执行（D0）与独立复测（D）都触发原评测的同一失败机制，才计为命中。参考版（R）能否形成有效对照另列。待定保留在分母中。</p>
<h2>独立实测</h2><p>每版单独计分。版本得失按下方顺序与前一版比较。</p><section>"""

FOOTER = """<script>
const version=document.querySelector('#version'), statusFilter=document.querySelector('#status'),
      search=document.querySelector('input'), toggle=document.querySelector('#toggle'),
      groups=[...document.querySelectorAll('details')];
version.selectedIndex=version.length-1;
function filter(){
  const want=statusFilter.value, text=search.value.trim().toUpperCase();
  for(const g of groups){
    const state=g.querySelectorAll('summary span')[version.selectedIndex].className;
    const ok=want==='hit'?['contrast','blocked'].includes(state):!want||state===want;
    g.hidden=!ok||!g.id.includes(text);
  }
  const visible=groups.filter(g=>!g.hidden);
  document.querySelector('output').textContent=visible.length+' / '+groups.length+' 案';
  toggle.disabled=!visible.length;
  toggle.textContent=visible.length&&visible.every(g=>g.open)?'收起当前':'展开当前';
}
document.querySelector('#tools').addEventListener('input',filter);
groups.forEach(g=>g.addEventListener('toggle',filter));
toggle.onclick=()=>{const expand=groups.some(g=>!g.hidden&&!g.open); for(const g of groups)if(!g.hidden)g.open=expand};
filter();
</script></html>"""

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--scores", nargs="+", type=Path, required=True)
    parser.add_argument(
        "--costs",
        type=Path,
        help="V2 ledger for V1, V2 and the subsequent costed versions, in order",
    )
    args = parser.parse_args()
    report(args.out, args.scores, args.costs)
