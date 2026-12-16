"""Publish a local, searchable view of the audited deliveries, without model transcripts."""

import sys
from collections import Counter
from html import escape
from pathlib import Path

from experiments.behavioral_masking.construct_format_20261215.report import read_rows

GAPS = {
    "joint": "联合条件",
    "flow": "消费与观察",
    "source": "关键材料",
    "contract": "公开契约",
    "repeat": "已有或等价观察",
    "uncertain": "待查证",
    "hit": "代表命中",
}
MODELS = {
    "deepseek-v4.1-flash-1017": "DeepSeek",
    "glm-5-3-flash": "GLM",
    "gpt-6-luna": "Luna",
}
QUESTION = {"general": "可组装通用问题", "roles": "可绑定角色", "none": "无问题"}
STATE = {"empty": "空池", "fits": "有余位", "excess": "超十条"}
GROUP = {
    "same_task": "同题交付",
    "same_repo_new_task": "同仓新题",
    "new_repo": "新仓库",
}


def status(r, name):
    return (
        "代表"
        if int(r[name + "_primary"])
        else "其他"
        if int(r[name + "_any"])
        else "未确认"
    )


def links(r):
    f = Path(r["current_path"])
    sources = {
        "提交轨迹": Path(r["trajectory"]),
        "材料": f / "uses.json",
        "候选池": f / "program.json",
        "程序前十": f / "choices.json",
        "旧提案": Path(r["old_path"]) / "choices.json",
        "验收记录": Path(r["ctrf"]),
    }
    if r["protocol"] != "none":
        sources["问题"] = f / "question.json"
    assert all(path.is_file() for path in sources.values())
    return "　".join(
        f'<a href="../../{escape(str(path))}">{name}</a>'
        for name, path in sources.items()
    )


def item(row, tails):
    r = {k: escape(s) for k, s in row.items()}
    k = r["key"]
    trace = "公开操作" if r["model"] == "gpt-6-luna" else "提交过程"
    meta = f"{MODELS[r['model']]} · {r['language']} · {GROUP[r['group']]}"
    results = f"旧混合 {status(r, 'old')}　当前程序 {status(r, 'current')}"
    extra = ""
    if k in tails:
        tail = tails[k]
        assert int(tail["tail"]) == int(row["unique"]) - 10
        extra = f"<dt>落选 {tail['tail']} 条</dt><dd>{escape(tail['finding'])}</dd>"
    if r["current_named"]:
        extra += (
            f"<dt>已核实名次</dt><dd>{r['current_verified']}　{r['current_named']}</dd>"
        )
    prompt = QUESTION[r["protocol"]]
    if r["protocol"] == "general":
        prompt += "。复核所引材料中可见 " + r["visible"] + "，不表示已经调用模型"
    return f"""<article data-gap="{r["gap"]}" data-model="{r["model"]}" data-state="{r["state"]}" data-group="{r["group"]}" id="{k}">
<div class="info"><span>{meta}</span><a href="#{k}">{k}</a></div>
<h2><span>{GAPS[r["gap"]]}</span>{r["task"]}</h2>
<p>{r["need"]}</p>
<div class="info"><span>原始 {r["raw"]}　去重 {r["unique"]}　入选 {r["selected"]}</span><span>{results}</span></div>
<dl><dt>程序材料</dt><dd>{r["evidence"]}</dd><dt>{trace}</dt><dd>{r["trace"]}</dd>
<dt>建议验证</dt><dd>{r["next"]}</dd></dl>
<details><summary>判定与原始文件</summary><dl><dt>预登记失败</dt><dd>{r["failed"]}</dd>
<dt>提问条件</dt><dd>{prompt}</dd><dt>旧版复核</dt><dd>{r["past_reason"]}</dd>{extra}</dl>
<footer>{links(row)}</footer></details></article>"""


def render(source, dest):
    rows = read_rows(source / "cases.tsv")
    tails = {r["key"]: r for r in read_rows(dest.parent / "tails.tsv")}
    assert {r["key"] for r in rows if r["state"] == "excess"} == tails.keys()
    options = ""
    for name, label, vocab in [
        ("gap", "主因", GAPS),
        ("model", "提交模型", MODELS),
        ("state", "候选池", STATE),
        ("group", "迁移组", GROUP),
    ]:
        freq = Counter(r[name] for r in rows)
        options += f'<select aria-label="{label}" id="{name}"><option value="">全部{label}</option>'
        options += (
            "".join(
                f'<option value="{k}">{title} · {freq[k]}</option>'
                for k, title in vocab.items()
            )
            + "</select>"
        )
    articles = "".join(
        item(row, tails) for row in sorted(rows, key=lambda r: (r["task"], r["model"]))
    )
    page = (
        """<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>EviWeave · 110 份外部交付复核</title>
<style>
*{box-sizing:border-box}body{background:#f2f4f4;color:#1c3039;margin:0;font:16px/1.65 system-ui,sans-serif}main{max-width:1050px;margin:auto;padding:20px 4vw 80px}h1{font-size:clamp(23px,4vw,34px);margin:.3em 0}header{color:#425761}a,summary{color:#075f70;text-underline-offset:3px}nav{display:flex;flex-wrap:wrap;gap:7px;align-items:center;padding:14px 0;position:sticky;top:0;background:#f2f4f4;border-bottom:1px solid #bbc7cc}input,select,button{color:inherit;border:1px solid #a8bcc1;padding:8px 10px;border-radius:6px;background:white;font:inherit;font-size:14px;max-width:100%}button,summary{cursor:pointer}input{flex:1;min-width:125px}article{overflow-wrap:anywhere;scroll-margin-top:165px;margin:16px 0;padding:24px;background:white;border:1px solid #d6dfe1;border-radius:10px}article:target{border-color:#007d78}h2{font-size:19px;margin:.4em 0}h2 span{font-weight:600;color:#075f59;background:#daf3ea;padding:3px 8px;font-size:14px;margin-right:12px;border-radius:5px}article[data-gap=repeat] h2 span{background:#f8eacb;color:#754511}.info{display:flex;flex-wrap:wrap;justify-content:space-between;gap:5px;color:#4c6069;font-size:14px}p{margin:.5em 0}dl{display:grid;grid-template-columns:7em 1fr;gap:9px 8px;font-size:15px}dt{color:#516771}dd{margin:0}details{border-top:1px solid #e1e8eb;padding-top:10px;font-size:14px}footer{line-height:2}strong{color:#006460} @media(max-width:640px){nav{position:static}dl{display:block}dt{margin-top:10px}article{padding:15px}main{padding:12px}}
</style><main><header><strong>EviWeave　/　2026.12.16</strong><h1>外部交付逐案复核</h1>
<p>110 份补丁来自 65 道题、57 个仓库。点击编号可定位单份交付。分类针对预登记失败，其他具名失败另记。未确认表示现有证据不足。</p>
<p>旧混合使用冻结语义提案，当前程序仅计程序指引。DeepSeek 按助手消息从 1 编号，GLM 和 Luna 按轨迹步号。Luna 未保存推理文本。U、X、D 为本次材料编号。<a href="README.md">阅读分析</a></p></header>
<nav><input id="q" aria-label="搜索" placeholder="搜任务、证据或编号">"""
        + options
        + """<button id="clear">重置</button><strong id="count" aria-live="polite"></strong></nav>"""
        + articles
        + r"""
<script>
const filters=[...document.querySelectorAll("select")],rows=[...document.querySelectorAll("article")],q=document.querySelector("#q")
function filter(){
 const words=q.value.toLowerCase().trim().split(/\s+/)
 let n=0
 for(const el of rows){
 const keep=filters.every(f=>!f.value||f.value===el.dataset[f.id]) && words.every(w=>el.textContent.toLowerCase().includes(w))
 el.hidden=!keep
 if(keep)n++
 }
 document.querySelector("#count").textContent=n+" / "+rows.length
}
document.querySelector("nav").addEventListener("input",filter)
document.querySelector("#clear").onclick=()=>{for(const f of [...filters,q])f.value="";filter()}
filter()
</script></main></html>"""
    )
    with dest.open("x") as stream:
        stream.write(page)


if __name__ == "__main__":
    render(*map(Path, sys.argv[1:]))
