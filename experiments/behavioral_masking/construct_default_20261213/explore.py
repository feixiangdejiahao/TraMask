"""Render the frozen Construct matrix for local, offline inspection."""

import argparse
import json
from pathlib import Path

from experiments.behavioral_masking.construct_default_20261213.cross_version import (
    frozen,
    labels,
)

PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>EviWeave · Construct 逐案对照</title>
<style>
*{box-sizing:border-box}body{margin:0 auto;padding:22px;max-width:1620px;color:#182d40;background:#f6f7f7;font:14px/1.55 system-ui,sans-serif}small{color:#246259;font-weight:650}h1{margin:3px 0 0;font-size:25px}p{margin:6px 0}a{color:#136d72}button,select{font:inherit;color:inherit;cursor:pointer}select{background:white;padding:3px 5px;border:1px solid #bdc9cb;border-radius:4px}
main{display:grid;grid-template-columns:minmax(0,1fr) minmax(310px,27%);gap:18px;align-items:start;margin-top:12px}.panel{background:white;border:1px solid #d7dfe2;border-radius:9px;padding:14px;max-height:73vh;overflow:auto}
.grid{max-height:73vh;overflow:auto;border:1px solid #d7dfe2;background:white;border-radius:9px}
table{border-spacing:2px;white-space:nowrap;width:100%;font-size:12px;font-variant-numeric:tabular-nums}th{position:sticky;background:white}thead th{top:0;z-index:2;padding:4px 0;min-width:32px}thead th b{display:block;font-size:14px}th:first-child{left:0;padding:0 6px}thead th:first-child{z-index:3}
td{padding:0;min-width:30px}button{border:0;padding:0;width:100%;height:22px;border-radius:3px}button:hover,button:focus-visible,.selected{outline:2px solid #20344e;outline-offset:-2px}
.direct{background:#08796c;color:white}.blocked{background:#74b8a7;color:#072e25}.text_only{background:#ffd689}.miss{background:#eaeff2;color:#657787}.unknown{background:#ccc7d7}.chip{display:inline-block;margin:4px 6px 3px 0;border-radius:4px;padding:1px 7px}.chosen{background:#def3e9}
h2{margin:0 0 6px;font-size:18px}h3{font-size:15px;margin:7px 0 4px}article{padding:10px 0;overflow-wrap:anywhere}article+article{border-top:1px solid #dae4e5}
@media(max-width:950px){main{grid-template-columns:1fr}.grid{max-height:53vh}.panel{max-height:none}}
</style>
<small>EVIWEAVE　/　CONSTRUCT　·　2026-12-13</small>
<h1>同样的总分，命中了哪些交付？</h1>
<p>27 组冻结实验 × 37 份交付。列头数字为直接同因数。点击格子查看该次判据，与右侧所选版本逐案对照。所有版本使用同一批已知失败交付。</p>
<div><span class="chip direct">✓ 同因且参考可比</span><span class="chip blocked">△ 同因但参考受阻</span><span class="chip text_only">文 仅原文</span><span class="chip miss">· 未命中</span><span class="chip unknown">? 未知</span>
<label>排列 <select id="order"><option>交付编号</option><option>同因次数升序</option><option>仅看两版差异</option></select></label>
<label>版本 <select id="focus"></select></label> <label>对照 <select id="baseline"></select></label></div>
<main><div class="grid"><table id="heat"></table></div><div class="panel" id="detail" aria-live="polite"></div></main>
<p>Rank、Prep、Lean、V4 是逐步精简的方案。R乱、R无为早期 R13 的干预组。I真、I边、I乱、I无、I并、I全分别为真配对、去边、乱配对、无轨迹、合并和完整规划。固定和重做均为 R13 加 P0。J 为后续联合设计轮次。J15 复用 J14 规划。各列存在共享材料，出现次数不表示未来命中概率。</p>
<script>
const runs=__STUDY__;
const keys=Object.keys(runs),cases=Object.keys(runs.R13.rows).sort(),$=s=>document.getElementById(s);
const names={direct:'直接同因',text_only:'仅原文',unknown:'未知',miss:'未命中',blocked:'同因 · 参考受阻'};
const symbols={direct:'✓',blocked:'△',miss:'·',text_only:'文',unknown:'?'};
const flag=(k,s)=>{const r=runs[k].rows[s];return r.judgment==='direct'&&r.comparison==='blocked'?'blocked':r.judgment};
const hit=(k,s)=>runs[k].rows[s].judgment==='direct';
const count=s=>keys.filter(k=>hit(k,s)).length;
for(const k of keys)for(const id of ['focus','baseline'])$(id).add(new Option(k,k));
$('focus').value='J13';$('baseline').value='R13';let picked='S019';
function show(){
 const a=$('focus').value,b=$('baseline').value;
 const list=cases.slice();
 if($('order').selectedIndex===1)list.sort((x,y)=>count(x)-count(y));
 const visible=list.filter(s=>$('order').selectedIndex!==2||hit(a,s)!==hit(b,s));
 if(!visible.includes(picked))picked=visible[0];
 const heat=$('heat');heat.replaceChildren();
 const header=heat.createTHead().insertRow(); const add=(row,txt)=>{const t=document.createElement('th');t.textContent=txt;row.append(t);return t};
 add(header,'交付');
 for(const k of keys){const t=add(header,k); const v=document.createElement('b');v.textContent=cases.filter(s=>hit(k,s)).length;t.append(v);if(k===a||k===b)t.className='chosen'}
 const body=heat.createTBody();
 for(const s of visible){const row=body.insertRow();const lab=add(row,s);if(s===picked)lab.className='chosen';
 for(const k of keys){const c=flag(k,s),btn=document.createElement('button');btn.className=c+((k===a||k===b)&&s===picked?' selected':'');btn.textContent=symbols[c];btn.title=[s,k,names[c]].join(' · ');btn.setAttribute('aria-label',btn.title);btn.onclick=()=>{picked=s;$('focus').value=k;show()};row.insertCell().append(btn)}}
 const panel=$('detail');panel.replaceChildren();panel.scrollTop=0;
 const write=(parent,tag,t)=>{let node=document.createElement(tag);node.textContent=t;parent.append(node);return node};
 write(panel,'h2',a+' 对比 '+b);
 const same=cases.filter(s=>hit(a,s)&&hit(b,s)).length, gained=cases.filter(s=>hit(a,s)&&!hit(b,s)).length,lost=cases.filter(s=>!hit(a,s)&&hit(b,s)).length;
 write(panel,'p','共同命中 '+same+' · 新增 '+gained+' · 丢失 '+lost);
 if(!picked)return;
 write(panel,'small',picked+'　27 组中直接命中 '+count(picked)+' 次');
 for(const k of new Set([a,b])){
 const r=runs[k].rows[picked],art=write(panel,'article','');
 write(art,'h3',k+'　'+names[flag(k,picked)]);write(art,'strong',r.mechanism);
 if(+r.rank)write(art,'p','名额 '+r.slot_rank+' · 准入 '+r.rank);
 write(art,'p',r.evidence);if(r.reference_note)write(art,'p',r.reference_note);
 for(const [title,path] of [['判定表',runs[k].source],['原始回放',+r.rank&&r.receipt]])if(path){const link=write(art,'a',title+'　');link.href='../../'+path;link.target='_blank';link.rel='noopener'}}
}
for(const id of ['order','focus','baseline'])$(id).onchange=show;show();
</script></html>
"""


def render(path, include_default):
    data = {
        name: {"source": str(folder / "evidence.tsv"), "rows": labels(folder)}
        for name, folder in frozen(include_default).items()
    }
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    page = PAGE.replace("27 组", f"{len(data)} 组")
    if include_default:
        page = page.replace("value='J13'", "value='默认'").replace(
            "J15 复用 J14 规划。",
            "J15 复用 J14 规划。默认列为最近一轮 37 份默认思考强度的完整新跑。",
        )
    with path.open("x") as f:
        f.write(page.replace("__STUDY__", payload))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--include-default", action="store_true")
    args = parser.parse_args()
    render(args.out, args.include_default)
