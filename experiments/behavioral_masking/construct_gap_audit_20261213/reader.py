"""Render the manually annotated cases with links relative to the study directory."""

import csv
import sys
from html import escape
from pathlib import Path

HEADER = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>EviWeave · 37 题组合缺口复核</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#f5f6f2;color:#172b33;font:16px/1.68 system-ui,sans-serif}
main{max-width:1110px;margin:auto;padding:30px 22px 60px}
h1{font-size:clamp(25px,4vw,37px);letter-spacing:-.03em;margin:5px 0}
h2{margin:0;font-size:20px}
small,footer{color:#486068;font-size:14px}
p{margin:6px 0 12px}
a{color:#025e65;text-underline-offset:3px}
nav{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:18px 0}
input,select{border:1px solid #a9bfbc;border-radius:6px;background:white;font:inherit;padding:7px 10px;max-width:100%}
input{flex:1;min-width:160px}
article{background:white;border:1px solid #cfddda;border-radius:10px;margin-bottom:15px;padding:18px 22px;scroll-margin-top:18px;overflow-wrap:anywhere}
article:target{border:2px solid #007675}
header{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
b{color:#814110;background:#fff3dc;font-weight:550;font-size:14px;border-radius:5px;padding:2px 7px}
.good{background:#dcf5eb;color:#0b5f50}
dl{display:grid;grid-template-columns:7em 1fr;gap:8px;margin:13px 0}
dt{font-weight:600;color:#395560}
dd{margin:0}
footer{border-top:1px solid #e4ebe9;padding-top:8px}
footer a{margin-right:15px;white-space:nowrap}
@media (max-width:670px){main{padding:14px}article{padding:13px}dl{display:block}dt{margin-top:8px}input,select{width:100%}}
</style>
<main id="top">
<small>EVIWEAVE　/　CONSTRUCT　/　2026.12.13</small>
<h1>37 题组合缺口复核</h1>
<p>从原始证据，追到模型的计划和实际执行。每题聚焦一个名额。优先检查 B 组，若 B 命中而 C 未命中，改查 C。右侧成绩按整题统计，其他名额可能命中同题的另一种失败。</p>
<p>A 用成对代码，B 加静态关系，C 再加历史检查。Live 另有多路规划和固定变化。D0 为首次执行，D 与 R 分别为交付版与参考版回放。<a href="README.md">方法与局限</a></p>
<nav>
<input id="term" placeholder="搜索题号、调用或输入条件" aria-label="搜索">
<select id="group" aria-label="按实验结果筛选">
<option value="">所有任务</option><option value="b">B 未命中</option>
<option value="c">B 命中、C 未命中</option>
<option value="none">四版均无同因命中，排除未知</option>
<option value="hit">B 和 C 均命中</option></select>
<select id="need" aria-label="按分析重点筛选"><option value="">所有分析重点</option></select>
<output id="count"></output></nav>
"""

FOOTER = """
<a href="#top">回到顶部 ↑</a></main>
<script>
const byId = k => document.getElementById(k)
const cards = Array.from(document.querySelectorAll('article'))
const term = byId('term'), group = byId('group'), need = byId('need')
for (const name of new Set(cards.map(el => el.dataset.focus))) need.add(new Option(name,name))
function filter() {
  let n = 0
  for (const el of cards) {
    el.hidden = !(el.textContent.toLowerCase().includes(term.value.toLowerCase().trim())
      && (!group.value || el.dataset.groups.split(' ').includes(group.value))
      && (!need.value || need.value == el.dataset.focus))
    if (!el.hidden) n++
  }
  byId('count').textContent = n+' / '+cards.length+' 题'
}
for (const el of [term,group,need]) el.addEventListener('input',filter)
filter()
</script></html>"""

TITLES = {"miss": "未中", "direct": "同因", "text_only": "仅原文", "unknown": "未知"}
LINKS = {
    "request": "实际提示",
    "analysis_file": "规划记录",
    "plan": "最终计划",
    "writer": "作者记录",
    "observations": "对应回放",
}


def card(r):
    tags = []
    if r["b"] == "miss":
        tags.append("b")
        if all(r[k] != "direct" for k in ("a", "c", "live")):
            tags.append("none")
    elif r["b"] == "direct":
        tags.append("hit" if r["c"] == "direct" else "c")
    grades = "　".join(f"{k.upper()} {TITLES[r[k]]}" for k in ("a", "b", "c", "live"))
    links = "".join(
        f'<a href="../../{Path(r[k]).relative_to(Path.cwd())}">{label}</a>'
        for k, label in LINKS.items()
    )
    position = f"{r['arm'].upper()} 组 · 名额 {r['slot']} · 规划分析字符 {r['span']}"
    if r["writer_trace_chars"] == "0":
        position += " · 作者首轮无分析文本"
    badge = ' class="good"' if r["stage"] == "已命中" else ""
    return f"""<article id="{r["case"]}" data-groups="{" ".join(tags)}" data-focus="{r["focus"]}">
<header><h2><a href="#{r["case"]}">{r["case"]}</a></h2>
<b{badge}>{r["focus"]}</b><small>{grades}</small></header>
<small>{position}</small>
<dl><dt>可见线索</dt><dd>{escape(r["source"])}</dd>
<dt>规划与取舍</dt><dd>{escape(r["analysis"])}</dd>
<dt>实际执行</dt><dd>{escape(r["outcome"])}</dd>
<dt>应保留或补充</dt><dd>{escape(r["need"])}</dd></dl>
<footer>{links}<a href="#top">回顶部 ↑</a></footer></article>"""


if __name__ == "__main__":
    print(HEADER)
    with Path(sys.argv[1]).open() as fp:
        for row in csv.DictReader(fp, delimiter="\t"):
            print(card(row))
    print(FOOTER)
