"""Build a local, searchable index of adjudicated deliveries without a backend."""

import json
import sys
from pathlib import Path
from experiments.behavioral_masking.construct_format_20261215.report import read_rows

source, dest = map(Path, sys.argv[1:])
labels = dict(
    P="代表已命中",
    A="单处变换",
    B="需重建组合",
    L="需语义假设",
    R="已有观察",
    M="材料不足",
    U="待核实",
)
authors = {
    "glm-5-3-flash": "GLM",
    "gpt-6-luna": "Luna",
    "deepseek-v4.1-flash-1017": "DeepSeek",
}
data = []
for v in read_rows(source):
    desc = [v["mechanism"], v["adjudication"] or v["review_reason"] or v["basis"]]
    if v["initial"] == "F" and v["final"] in "AB" and v["basis"] != desc[1]:
        desc.append(v["basis"])
    if v["task"].startswith("bandit-"):
        desc = ["仅列入统计"]
    data.append(
        dict(
            k=v["key"],
            a=authors[v["model"]],
            t=v["task"],
            label=labels[v["final"]],
            anchor=v["anchors"],
            excluded=v["hidden"],
            why=desc,
            hit=v["any_ranks"],
            rank=int(v["rank"]),
            count=[int(v[i]) for i in ["raw", "pool", "top"]],
            legacy=int(v["old_any"]),
            case=v["category"],
        )
    )
html = """<!doctype html><html lang="zh-Hans"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>110 份交付的候选复核 · EviWeave</title>
<style>
body{margin:4vw auto;max-width:1160px;padding:0 18px;font:16px/1.65 system-ui,sans-serif;color:#142c3d;background:#f8fafb}
h1{line-height:1.24;margin:5px 0 16px;font-size:clamp(24px,4vw,40px)}header{color:#14705b;font-weight:700;letter-spacing:.1em}
nav{position:sticky;top:0;background:#f8fafbf7;padding:12px 0;display:flex;gap:8px;flex-wrap:wrap;align-items:center;z-index:2}
input,select{font:inherit;max-width:100%;background:white;padding:6px;border-radius:5px;border:1px solid #a7bbc5}
input{flex:1;min-width:165px}details{border-top:1px solid #c7d9df;background:white}summary{display:grid;align-items:center;grid-template-columns:1fr 7em 8em 7em;cursor:pointer;gap:10px;padding:14px}
summary:hover{background:#eaf6f6}b{overflow-wrap:anywhere}b:before{content:'＋ ';color:#008376}details[open] b:before{content:'－ '}
span{color:#2c5870;font-size:14px}em{background:#e4f2ee;border-radius:4px;text-align:center;font-style:normal;color:#105445}
article{padding:0 20px 15px}p{margin:4px 0 10px;overflow-wrap:anywhere}a{color:#006350}small{color:#436783}
@media(max-width:780px){summary{grid-template-columns:1fr 1fr}nav{position:static}}
</style><header>EVIWEAVE　/　DEEPSWE　·　2026.12.16</header>
<h1>程序候选在哪一步漏掉了组合</h1>
<p>110 份交付，65 道题。展开一行查看代表失败需要的操作、证据和复核判断。人工推导不计入程序成绩。共 7 份命中任一具名失败，其中 5 份命中代表失败。</p>
<nav><input id="q" placeholder="搜索仓库、交付编号、读点…" aria-label="搜索"><select id="a" aria-label="交付作者"><option value="">全部作者</option></select><select id="l" aria-label="复核类别"><option value="">全部类别</option></select><select id="s" aria-label="候选池"><option value="">全部候选池</option><option value="0">空池</option><option value="1">1 至 10 条</option><option value="2">超过 10 条</option></select><strong id="n"></strong></nav>
<small>每行的三个数字依次为原始候选、去重池、入选数。链接指向本地归档。模型名指补丁作者。</small>
<section id="out"></section>
<script>
const rows=DATA, get=id=>document.getElementById(id);
for (let [key,field] of [['a','a'],['l','label']])for(let value of new Set(rows.map(x=>x[field])))get(key).add(new Option(value,value));
function put(parent,element,s){let c=document.createElement(element);c.textContent=s;parent.appendChild(c);return c}
function show(){
 const f=rows.filter(x=>(!get('a').value||x.a===get('a').value)&&(!get('l').value||x.label===get('l').value)&&(!get('s').value||get('s').value===String(!x.count[1]?0:x.count[1]>10?2:1))&&JSON.stringify(x).toLowerCase().includes(get('q').value.toLowerCase()));
 get('n').textContent=f.length+' / 110';get('out').replaceChildren();
 for(let x of f){let d=put(get('out'),'details',''), t=put(d,'summary','');put(t,'b',x.t);put(t,'span',x.a);put(t,'span',x.count.join(' → '));put(t,'em',x.label);
 let u=put(d,'article','');put(u,'small',x.k+'　·　'+x.case+'　·　当前任一命中名次 '+x.hit+'　·　旧混合命中 '+(x.legacy?'有':'无'));
 x.why.forEach(z=>put(u,'p',z));put(u,'p','复核所引片段 '+x.anchor+(x.excluded?'　　未展示编号 '+x.excluded:'　　均有展示编号，片段可能截断'));
 for(let [name,file]of [['证据','uses'],['入选','choices'],['去重池','program']]){let b=put(u,'a',name);b.href='../../results/behavioral_masking/20261216_ecgc_reverse_panel_r12/'+x.k+'/'+file+'.json';u.append('　')}
 }}
document.querySelectorAll('input,select').forEach(el=>el.oninput=show);show();
</script></html>"""
with dest.open("x") as out:
    out.write(
        html.replace(
            "rows=DATA,",
            "rows="
            + json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
            + ",",
        )
    )
