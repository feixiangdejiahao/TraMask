"""Self-contained, minimalist academic HTML report generator (English & Chinese).

Produces offline, zero-dependency multi-panel analytical dashboards (`report.html` and
`report.zh.html`) styled in a restrained editorial / journal-plate aesthetic:
  - Dynamic research findings synthesized from the active filter slice
  - Figure 1: 2x2 metric-by-category small-multiple grouped bar subplots
  - Figure 2: Benchmark-separated outcome breakdowns (with and without a reference)
  - Figure 3: Pareto efficiency frontier (Log/Linear toggle) & method complementarity / overlap
  - Figure 4: Token anatomy (with reasoning-token share) & runtime distribution whisker plot
  - Figure 5: Per-task x method outcome matrix with quick diagnostic filters
  - Table 1 & Table 2: Sortable booktabs summary (with ungraded rate and cost per contrast) & run details
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any


def _safe_json_for_script(obj: Any) -> str:
    """Serialize JSON safely for inline <script> embedding (escapes </script> and line separators)."""
    raw = json.dumps(obj, ensure_ascii=False)
    return (
        raw.replace("</", "<\\/")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="__HTML_LANG__">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>__PAGE_TITLE__</title>
<style>
  :root {
    --canvas: #f9f9f6;
    --paper: #ffffff;
    --subtle: #f2f4f2;
    --ink: #1b2826;
    --muted: #586966;
    --faint: #8a9996;
    --rule: #d5dcd8;
    --rule-strong: #233330;

    /* Restrained academic palette */
    --hit: #17665e;
    --hit-bg: #e7f3f0;
    --hit-line: #a6d1c8;

    --same: #9f5a21;
    --same-bg: #f9efe5;
    --same-line: #e4c1a0;

    --alert: #356484;
    --alert-bg: #eaf1f6;
    --alert-line: #b4cde0;

    --miss-bg: #f4f5f4;
    --miss-ink: #647471;
    --miss-line: #dce1df;

    --timeout: #8f4f2d;
    --timeout-bg: #f6ebe5;
    --timeout-line: #dfc0ae;

    --incompat-bg: #ecefed;
    --incompat-ink: #6b7976;
    --incompat-line: #cfd5d2;

    --err: #96342e;
    --err-bg: #f9e9e8;
    --err-line: #e0b3b0;

    --serif: "STIX Two Text", "Source Serif 4", "Noto Serif CJK SC", "Songti SC", Georgia, serif;
    --sans: Inter, -apple-system, BlinkMacSystemFont, "Noto Sans CJK SC", "PingFang SC", "Segoe UI", sans-serif;
    --mono: "IBM Plex Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }

  * { box-sizing: border-box; }
  html { scroll-behavior: smooth; }
  body {
    margin: 0;
    background: var(--canvas);
    color: var(--ink);
    font: 14px/1.65 var(--sans);
    -webkit-font-smoothing: antialiased;
  }

  /* Masthead */
  header {
    background: var(--paper);
    border-bottom: 1px solid var(--rule);
    padding: 26px 28px 20px;
  }
  .wrap { max-width: 1320px; margin: 0 auto; }
  .mast-top {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 20px;
    flex-wrap: wrap;
  }
  .eyebrow {
    font-size: 11px;
    letter-spacing: .12em;
    text-transform: uppercase;
    color: var(--hit);
    font-weight: 600;
    margin-bottom: 5px;
  }
  h1 {
    margin: 0;
    font: 600 25px/1.25 var(--serif);
    color: var(--ink);
    letter-spacing: -0.01em;
  }
  .abstract {
    margin: 9px 0 0;
    max-width: 82ch;
    color: var(--muted);
    font-size: 13.5px;
  }
  .mast-actions {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-shrink: 0;
  }
  .meta-stamp {
    font: 12px var(--mono);
    color: var(--muted);
    border: 1px solid var(--rule);
    background: var(--canvas);
    padding: 4px 10px;
  }
  .lang-switch {
    display: inline-flex;
    border: 1px solid var(--rule-strong);
    background: var(--paper);
  }
  .lang-switch button {
    border: none;
    background: transparent;
    color: var(--muted);
    font: 600 12px var(--sans);
    padding: 5px 11px;
    cursor: pointer;
  }
  .lang-switch button.active {
    background: var(--rule-strong);
    color: #fff;
  }

  main { max-width: 1320px; margin: 0 auto; padding: 18px 28px 56px; }

  /* Collapsible reading guide */
  details.guide {
    background: var(--paper);
    border: 1px solid var(--rule);
    border-left: 3px solid var(--hit);
    margin-bottom: 16px;
  }
  details.guide summary {
    list-style: none;
    cursor: pointer;
    padding: 10px 16px;
    font: 600 13.5px var(--sans);
    color: var(--ink);
    display: flex;
    justify-content: space-between;
    align-items: center;
  }
  details.guide summary::-webkit-details-marker { display: none; }
  details.guide summary .hint {
    font-size: 12px;
    font-weight: 400;
    color: var(--muted);
  }
  .guide-body {
    border-top: 1px solid var(--rule);
    padding: 14px 18px 16px;
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 16px 28px;
    font-size: 13px;
    color: var(--muted);
  }
  @media (max-width: 860px) { .guide-body { grid-template-columns: 1fr; } }
  .guide-body h3 {
    margin: 0 0 6px;
    font: 600 13px var(--serif);
    color: var(--ink);
  }
  .guide-body ul { margin: 0; padding-left: 17px; }
  .guide-body li { margin-bottom: 4px; }
  .guide-body strong { color: var(--ink); }

  /* Filter strip */
  .filter-bar {
    position: sticky;
    top: 0;
    z-index: 30;
    background: rgba(249, 249, 246, 0.96);
    backdrop-filter: blur(6px);
    border-top: 1px solid var(--rule-strong);
    border-bottom: 1px solid var(--rule);
    padding: 10px 12px;
    margin-bottom: 16px;
    display: flex;
    flex-wrap: wrap;
    gap: 10px 14px;
    align-items: center;
  }
  .f-item { display: flex; align-items: center; gap: 6px; }
  .f-item label { font-size: 12px; color: var(--muted); font-weight: 500; }
  .f-item select, .f-item input {
    border: 1px solid var(--rule);
    background: var(--paper);
    color: var(--ink);
    padding: 4px 8px;
    font: 12.5px var(--sans);
  }
  .f-item input { width: 175px; }
  .btn-plain {
    border: 1px solid var(--rule);
    background: var(--paper);
    color: var(--ink);
    padding: 4px 10px;
    font: 500 12px var(--sans);
    cursor: pointer;
  }
  .btn-plain:hover { border-color: var(--rule-strong); }
  .filter-count {
    margin-left: auto;
    font: 12px var(--mono);
    color: var(--muted);
  }

  /* Summary metric strip */
  .metric-strip {
    display: grid;
    grid-template-columns: repeat(5, 1fr);
    background: var(--paper);
    border-top: 1.5px solid var(--rule-strong);
    border-bottom: 1px solid var(--rule-strong);
    margin-bottom: 16px;
  }
  @media (max-width: 920px) { .metric-strip { grid-template-columns: repeat(2, 1fr); } }
  .metric-cell {
    padding: 13px 16px;
    border-right: 1px solid var(--rule);
  }
  .metric-cell:last-child { border-right: none; }
  .metric-k { font-size: 11.5px; color: var(--muted); letter-spacing: .02em; }
  .metric-v { font: 600 23px/1.2 var(--serif); color: var(--ink); margin: 4px 0 3px; }
  .metric-v.hit { color: var(--hit); }
  .metric-v.same { color: var(--same); }
  .metric-sub { font-size: 11.5px; color: var(--muted); }

  /* Key Findings analytical cards */
  .findings-box {
    background: var(--paper);
    border: 1px solid var(--rule);
    padding: 16px 20px 18px;
    margin-bottom: 18px;
  }
  .findings-grid {
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 12px;
    margin-top: 10px;
  }
  @media (max-width: 1080px) { .findings-grid { grid-template-columns: repeat(2, 1fr); } }
  @media (max-width: 640px) { .findings-grid { grid-template-columns: 1fr; } }
  .finding-card {
    background: var(--canvas);
    border: 1px solid var(--rule);
    border-top: 2.5px solid var(--hit);
    padding: 11px 13px;
  }
  .finding-card.accent-same { border-top-color: var(--same); }
  .finding-card.accent-alert { border-top-color: var(--alert); }
  .finding-card.accent-time { border-top-color: #6b4c8a; }
  .finding-tag {
    font-size: 10.5px;
    font-weight: 700;
    letter-spacing: .06em;
    text-transform: uppercase;
    color: var(--muted);
    margin-bottom: 4px;
  }
  .finding-headline {
    font: 600 13.5px/1.35 var(--serif);
    color: var(--ink);
    margin-bottom: 5px;
  }
  .finding-body {
    font-size: 12px;
    line-height: 1.55;
    color: var(--muted);
  }
  .finding-body strong { color: var(--ink); }

  /* Figure & table plates */
  .plate-grid {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 18px;
    margin-bottom: 18px;
  }
  .sub-grid-2x2 {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 14px;
  }
  @media (max-width: 980px) {
    .plate-grid, .sub-grid-2x2 { grid-template-columns: 1fr; }
  }
  .plate {
    background: var(--paper);
    border: 1px solid var(--rule);
    padding: 16px 20px 15px;
    margin-bottom: 18px;
  }
  .plate-grid .plate { margin-bottom: 0; }
  .sub-card {
    border: 1px solid var(--rule);
    background: var(--canvas);
    padding: 12px 14px 10px;
  }
  .sub-head {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 8px;
    margin-bottom: 6px;
  }
  .sub-title {
    font: 600 13px/1.3 var(--serif);
    color: var(--ink);
    margin: 0;
  }
  .sub-meta {
    font: 11px var(--mono);
    color: var(--muted);
  }
  .plate-head {
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 12px;
    flex-wrap: wrap;
    padding-bottom: 8px;
    border-bottom: 1px solid var(--rule);
    margin-bottom: 12px;
  }
  .plate-title {
    margin: 0;
    font: 600 15px/1.35 var(--serif);
    color: var(--ink);
  }
  .plate-num {
    font-weight: 700;
    color: var(--hit);
    margin-right: 6px;
  }
  .plate-cap {
    margin: 10px 0 0;
    font-size: 12px;
    color: var(--muted);
    line-height: 1.55;
  }
  .controls-row {
    display: flex;
    gap: 8px;
    align-items: center;
    flex-wrap: wrap;
  }
  .seg-toggle {
    display: inline-flex;
    border: 1px solid var(--rule);
    background: var(--canvas);
  }
  .seg-toggle button {
    border: none;
    background: transparent;
    color: var(--muted);
    font: 500 11.5px var(--sans);
    padding: 3px 9px;
    cursor: pointer;
  }
  .seg-toggle button.active {
    background: var(--ink);
    color: #fff;
  }

  /* Legend */
  .legend {
    display: flex;
    flex-wrap: wrap;
    gap: 6px 14px;
    font-size: 11.5px;
    color: var(--muted);
    margin-bottom: 10px;
  }
  .legend-item { display: inline-flex; align-items: center; gap: 5px; }
  .sw { width: 10px; height: 10px; display: inline-block; }

  /* Horizontal bar charts */
  .bars { display: flex; flex-direction: column; gap: 8px; }
  .bar-group-hdr {
    font: 600 11.5px var(--mono);
    color: var(--ink);
    background: var(--subtle);
    padding: 3px 8px;
    margin-top: 4px;
    border-left: 2.5px solid var(--rule-strong);
  }
  .bar-group-hdr:first-child { margin-top: 0; }
  .bar-row {
    display: grid;
    grid-template-columns: 158px 1fr 118px;
    gap: 10px;
    align-items: center;
  }
  @media (max-width: 640px) { .bar-row { grid-template-columns: 115px 1fr 88px; } }
  .bar-lbl {
    font-size: 12px;
    color: var(--ink);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .bar-lbl small { display: block; font: 10.5px var(--mono); color: var(--muted); }
  .bar-track {
    height: 18px;
    background: var(--miss-bg);
    border: 1px solid var(--miss-line);
    display: flex;
    overflow: hidden;
  }
  .bar-seg {
    height: 100%;
    display: flex;
    align-items: center;
    justify-content: center;
    font: 600 10px var(--mono);
    color: #fff;
    overflow: hidden;
    white-space: nowrap;
  }
  .bar-num {
    font: 11.5px var(--mono);
    color: var(--ink);
    text-align: right;
    white-space: nowrap;
  }

  /* SVG charts */
  svg.chart-svg { width: 100%; height: auto; display: block; }

  /* Overlap matrix */
  .overlap-title {
    font: 600 12px var(--serif);
    color: var(--ink);
    margin: 14px 0 6px;
  }
  table.overlap-tbl {
    width: 100%;
    border-collapse: collapse;
    font-size: 11.5px;
  }
  table.overlap-tbl th, table.overlap-tbl td {
    border: 1px solid var(--rule);
    padding: 5px 6px;
    text-align: center;
  }
  table.overlap-tbl th {
    background: var(--subtle);
    font-weight: 600;
    color: var(--ink);
  }
  table.overlap-tbl td.row-lbl {
    text-align: left;
    font-weight: 600;
    background: var(--canvas);
    white-space: nowrap;
  }

  /* Tooltip */
  .tooltip {
    position: fixed;
    pointer-events: none;
    display: none;
    z-index: 60;
    background: var(--ink);
    color: #f4f7f6;
    padding: 8px 11px;
    font-size: 12px;
    line-height: 1.5;
    max-width: 310px;
    box-shadow: 0 6px 20px rgba(0, 0, 0, .18);
  }

  /* Task x Method matrix */
  .matrix-wrap {
    overflow: auto;
    max-height: 520px;
    border-top: 1.5px solid var(--rule-strong);
    border-bottom: 1.5px solid var(--rule-strong);
  }
  table.matrix { width: 100%; border-collapse: collapse; font-size: 12px; }
  table.matrix th {
    position: sticky;
    top: 0;
    z-index: 5;
    background: var(--paper);
    border-bottom: 1px solid var(--rule-strong);
    padding: 8px 10px;
    font: 600 12px var(--sans);
    color: var(--ink);
    text-align: left;
    white-space: nowrap;
  }
  table.matrix td {
    border-bottom: 1px solid var(--rule);
    padding: 6px 8px;
    vertical-align: middle;
  }
  table.matrix tbody tr:hover { background: var(--subtle); }
  td.task-col { min-width: 240px; }
  .task-name { font: 600 12px var(--mono); color: var(--ink); }
  .task-sub { font-size: 11px; color: var(--muted); }

  .cell-chip {
    display: inline-block;
    min-width: 96px;
    padding: 3px 7px;
    text-align: center;
    cursor: pointer;
    border: 1px solid transparent;
    font: 600 11px/1.3 var(--sans);
    transition: opacity .12s ease;
  }
  .cell-chip:hover { opacity: .82; }
  .cell-chip small { display: block; font: 400 10px var(--mono); opacity: .88; }

  .st-hit { background: var(--hit-bg); color: var(--hit); border-color: var(--hit-line); }
  .st-same { background: var(--same-bg); color: var(--same); border-color: var(--same-line); }
  .st-alert { background: var(--alert-bg); color: var(--alert); border-color: var(--alert-line); }
  .st-miss { background: var(--miss-bg); color: var(--miss-ink); border-color: var(--miss-line); }
  .st-timeout { background: var(--timeout-bg); color: var(--timeout); border-color: var(--timeout-line); }
  .st-incompat { background: var(--incompat-bg); color: var(--incompat-ink); border-color: var(--incompat-line); }
  .st-err { background: var(--err-bg); color: var(--err); border-color: var(--err-line); }

  /* Academic booktabs tables */
  .table-wrap { overflow-x: auto; }
  table.booktabs { width: 100%; border-collapse: collapse; font-size: 12.5px; }
  table.booktabs thead th {
    border-top: 1.5px solid var(--rule-strong);
    border-bottom: 1px solid var(--rule-strong);
    padding: 8px 9px;
    text-align: left;
    font: 600 12px var(--sans);
    color: var(--ink);
    white-space: nowrap;
    cursor: pointer;
    user-select: none;
  }
  table.booktabs thead th.num, table.booktabs tbody td.num {
    text-align: right;
    font-variant-numeric: tabular-nums;
  }
  table.booktabs tbody td {
    padding: 7px 9px;
    border-bottom: 1px solid var(--rule);
    white-space: nowrap;
  }
  table.booktabs tbody tr:last-child td { border-bottom: 1.5px solid var(--rule-strong); }
  table.booktabs.clickable tbody tr { cursor: pointer; }
  table.booktabs tbody tr:hover { background: var(--subtle); }
  .mono { font-family: var(--mono); font-size: 11.5px; }
  .pill-sm {
    display: inline-block;
    padding: 1px 7px;
    font: 600 11px var(--sans);
    border: 1px solid transparent;
  }

  /* Inspector drawer */
  .drawer-bg {
    position: fixed;
    inset: 0;
    background: rgba(20, 30, 28, .35);
    display: none;
    justify-content: flex-end;
    z-index: 80;
  }
  .drawer-bg.open { display: flex; }
  .drawer {
    width: min(560px, 95vw);
    height: 100%;
    background: var(--paper);
    border-left: 1px solid var(--rule-strong);
    padding: 20px 22px;
    overflow-y: auto;
  }
  .drawer-head {
    display: flex;
    justify-content: space-between;
    align-items: flex-start;
    gap: 12px;
    padding-bottom: 12px;
    border-bottom: 1px solid var(--rule);
    margin-bottom: 14px;
  }
  .drawer-head h2 { margin: 0; font: 600 17px/1.3 var(--serif); }
  .drawer-sub { font-size: 12px; color: var(--muted); margin-top: 3px; }
  .kv-grid {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 8px 12px;
    margin-bottom: 14px;
  }
  .kv { border: 1px solid var(--rule); background: var(--canvas); padding: 8px 10px; }
  .kv label { display: block; font-size: 11px; color: var(--muted); }
  .kv div { font: 600 12.5px var(--sans); color: var(--ink); margin-top: 2px; word-break: break-all; }
  .diag-box {
    border-left: 3px solid var(--same);
    background: var(--same-bg);
    color: var(--same);
    padding: 8px 11px;
    font-size: 12.5px;
    margin-bottom: 14px;
  }
  details.raw-json summary {
    cursor: pointer;
    font-size: 12px;
    font-weight: 600;
    color: var(--muted);
    margin-bottom: 6px;
  }
  pre.json-pre {
    background: var(--canvas);
    border: 1px solid var(--rule);
    padding: 10px 12px;
    font: 11px/1.5 var(--mono);
    color: var(--ink);
    overflow-x: auto;
    max-height: 320px;
  }
  .empty { text-align: center; padding: 28px 16px; color: var(--muted); font-size: 13px; }
</style>
</head>
<body>
<header>
  <div class="wrap">
    <div class="mast-top">
      <div>
        <div class="eyebrow" id="elEyebrow"></div>
        <h1 id="elTitle"></h1>
        <p class="abstract" id="elAbstract"></p>
      </div>
      <div class="mast-actions">
        <span class="meta-stamp" id="elStamp"></span>
        <div class="lang-switch" role="group" aria-label="Language">
          <button id="btnLangZh" type="button">中文</button>
          <button id="btnLangEn" type="button">EN</button>
        </div>
      </div>
    </div>
  </div>
</header>

<main>
  <details class="guide">
    <summary>
      <span id="elGuideTitle"></span>
      <span class="hint" id="elGuideHint"></span>
    </summary>
    <div class="guide-body" id="elGuideBody"></div>
  </details>

  <div class="filter-bar">
    <div class="f-item"><label for="fBenchmark" id="lblBenchmark"></label><select id="fBenchmark"></select></div>
    <div class="f-item"><label for="fModel" id="lblModel"></label><select id="fModel"></select></div>
    <div class="f-item"><label for="fMethod" id="lblMethod"></label><select id="fMethod"></select></div>
    <div class="f-item"><label for="fStatus" id="lblStatus"></label><select id="fStatus"></select></div>
    <div class="f-item"><label for="fSearch" id="lblSearch"></label><input id="fSearch" type="search" /></div>
    <button class="btn-plain" id="btnReset" type="button"></button>
    <div class="filter-count" id="elFilterCount"></div>
  </div>

  <section class="metric-strip" id="elMetrics"></section>

  <!-- Auto-synthesized Analytical Findings -->
  <section class="findings-box">
    <div class="plate-head" style="margin-bottom:4px;">
      <h2 class="plate-title"><span class="plate-num" id="findNum"></span><span id="findTitle"></span></h2>
      <span class="sub-meta" id="findSub"></span>
    </div>
    <div class="findings-grid" id="elFindingsGrid"></div>
  </section>

  <!-- Figure 1: 2x2 Small Multiples by Metric x Category -->
  <section class="plate">
    <div class="plate-head">
      <h2 class="plate-title"><span class="plate-num" id="fig1Num"></span><span id="fig1Title"></span></h2>
      <div class="controls-row">
        <div class="seg-toggle" id="togFig1Scale">
          <button type="button" class="active" data-scale="linear" id="btnF1Lin"></button>
          <button type="button" data-scale="log" id="btnF1Log"></button>
        </div>
      </div>
    </div>
    <div class="legend" id="fig1MethodLegend"></div>
    <div class="sub-grid-2x2">
      <div class="sub-card">
        <div class="sub-head"><h3 class="sub-title" id="f1aTitle"></h3><span class="sub-meta" id="f1aMeta"></span></div>
        <svg class="chart-svg" id="svgF1A" viewBox="0 0 560 225"></svg>
      </div>
      <div class="sub-card">
        <div class="sub-head"><h3 class="sub-title" id="f1bTitle"></h3><span class="sub-meta" id="f1bMeta"></span></div>
        <svg class="chart-svg" id="svgF1B" viewBox="0 0 560 225"></svg>
      </div>
      <div class="sub-card">
        <div class="sub-head"><h3 class="sub-title" id="f1cTitle"></h3><span class="sub-meta" id="f1cMeta"></span></div>
        <svg class="chart-svg" id="svgF1C" viewBox="0 0 560 225"></svg>
      </div>
      <div class="sub-card">
        <div class="sub-head"><h3 class="sub-title" id="f1dTitle"></h3><span class="sub-meta" id="f1dMeta"></span></div>
        <svg class="chart-svg" id="svgF1D" viewBox="0 0 560 225"></svg>
      </div>
    </div>
    <p class="plate-cap" id="fig1Cap"></p>
  </section>

  <!-- Figure 2: Benchmark-Separated Outcome Composition -->
  <section class="plate">
    <div class="plate-head">
      <h2 class="plate-title"><span class="plate-num" id="fig2Num"></span><span id="fig2Title"></span></h2>
    </div>
    <div class="legend" id="fig2Legend"></div>
    <div class="plate-grid" id="elBenchmarkFacets" style="margin-bottom:0;"></div>
    <p class="plate-cap" id="fig2Cap"></p>
  </section>

  <!-- Figure 3: Pareto Frontier & Method Complementarity -->
  <div class="plate-grid">
    <section class="plate">
      <div class="plate-head">
        <h2 class="plate-title"><span class="plate-num" id="fig3aNum"></span><span id="fig3aTitle"></span></h2>
        <div class="controls-row">
          <div class="seg-toggle" id="togXMode">
            <button type="button" class="active" data-xmode="cost" id="btnXCost"></button>
            <button type="button" data-xmode="time" id="btnXTime"></button>
          </div>
          <div class="seg-toggle" id="togXScale">
            <button type="button" class="active" data-xscale="log" id="btnXLog"></button>
            <button type="button" data-xscale="linear" id="btnXLin"></button>
          </div>
        </div>
      </div>
      <div class="legend" id="elScatterLegend"></div>
      <svg class="chart-svg" id="elScatterSvg" viewBox="0 0 600 295"></svg>
      <p class="plate-cap" id="fig3aCap"></p>
    </section>

    <section class="plate">
      <div class="plate-head">
        <h2 class="plate-title"><span class="plate-num" id="fig3bNum"></span><span id="fig3bTitle"></span></h2>
      </div>
      <div class="legend" id="fig3bLegend"></div>
      <div class="bars" id="elCompBars"></div>
      <div id="elOverlapWrap"></div>
      <p class="plate-cap" id="fig3bCap"></p>
    </section>
  </div>

  <!-- Figure 4: Token Anatomy & Runtime Distribution Diagnostics -->
  <div class="plate-grid">
    <section class="plate">
      <div class="plate-head">
        <h2 class="plate-title"><span class="plate-num" id="fig4aNum"></span><span id="fig4aTitle"></span></h2>
      </div>
      <div class="legend" id="fig4aLegend"></div>
      <div class="bars" id="elTokenBars"></div>
      <p class="plate-cap" id="fig4aCap"></p>
    </section>

    <section class="plate">
      <div class="plate-head">
        <h2 class="plate-title"><span class="plate-num" id="fig4bNum"></span><span id="fig4bTitle"></span></h2>
      </div>
      <div class="legend" id="fig4bLegend"></div>
      <svg class="chart-svg" id="elWhiskerSvg" viewBox="0 0 600 320"></svg>
      <p class="plate-cap" id="fig4bCap"></p>
    </section>
  </div>

  <!-- Figure 5: Per-Task x Method Matrix -->
  <section class="plate">
    <div class="plate-head">
      <h2 class="plate-title"><span class="plate-num" id="fig5Num"></span><span id="fig5Title"></span></h2>
      <div class="controls-row">
        <div class="seg-toggle" id="togMatrixFilter">
          <button type="button" class="active" data-mfilter="all" id="btnMfAll"></button>
          <button type="button" data-mfilter="hit" id="btnMfHit"></button>
          <button type="button" data-mfilter="unique" id="btnMfUnique"></button>
          <button type="button" data-mfilter="same" id="btnMfSame"></button>
        </div>
      </div>
    </div>
    <div class="legend" id="fig5Legend"></div>
    <div class="matrix-wrap" id="elMatrixWrap"></div>
    <p class="plate-cap" id="fig5Cap"></p>
  </section>

  <!-- Table 1: Aggregated Summary -->
  <section class="plate">
    <div class="plate-head">
      <h2 class="plate-title"><span class="plate-num" id="tab1Num"></span><span id="tab1Title"></span></h2>
    </div>
    <div class="table-wrap">
      <table class="booktabs" id="elSummaryTable">
        <thead><tr id="elSummaryHead"></tr></thead>
        <tbody></tbody>
      </table>
    </div>
    <p class="plate-cap" id="tab1Cap"></p>
  </section>

  <!-- Table 2: Individual Run Details -->
  <section class="plate">
    <div class="plate-head">
      <h2 class="plate-title"><span class="plate-num" id="tab2Num"></span><span id="tab2Title"></span></h2>
    </div>
    <div class="table-wrap" style="max-height:440px;overflow-y:auto;">
      <table class="booktabs clickable" id="elRunsTable">
        <thead><tr id="elRunsHead"></tr></thead>
        <tbody></tbody>
      </table>
    </div>
    <p class="plate-cap" id="tab2Cap"></p>
  </section>
</main>

<div class="tooltip" id="elTooltip"></div>

<div class="drawer-bg" id="elDrawerBg">
  <div class="drawer" role="dialog" aria-modal="true">
    <div class="drawer-head">
      <div>
        <h2 id="elDrawerTitle"></h2>
        <div class="drawer-sub" id="elDrawerSub"></div>
      </div>
      <button class="btn-plain" id="elDrawerClose" type="button"></button>
    </div>
    <div class="kv-grid" id="elDrawerKv"></div>
    <div class="diag-box" id="elDrawerDiag" style="display:none;"></div>
    <details class="raw-json">
      <summary id="elDrawerRawSum"></summary>
      <pre class="json-pre" id="elDrawerJson"></pre>
    </details>
  </div>
</div>

<script>
const RAW_ROWS = __ROWS_JSON__;
const INITIAL_LANG = __INITIAL_LANG__;
const CUSTOM_TITLE = __CUSTOM_TITLE__;
const GENERATED_AT = __GENERATED_AT__;

const METHOD_ORDER = ["eviweave", "testora_spec_oracle", "tdd_agent", "llm_acts", "traj_comb_prompt", "coverup"];
const MODEL_ORDER = ["gpt-6-luna", "deepseek-v4-flash", "glm-5.3-flash"];

const BENCHMARK_NAMES = {
  deepswe: "DeepSWE v1.1",
  roadmapbench: "RoadmapBench",
  nl2repobench: "NL2Repo-Bench"
};

const METHOD_NAMES = {
  zh: {
    eviweave: "EviWeave",
    testora_spec_oracle: "Testora（需求核验）",
    tdd_agent: "TDD-Agent（双轨 TDD）",
    traj_comb_prompt: "全轨迹续写",
    llm_acts: "LLM + ACTS",
    coverup: "CoverUp"
  },
  en: {
    eviweave: "EviWeave",
    testora_spec_oracle: "Testora (Spec-Oracle)",
    tdd_agent: "TDD-Agent (Dual-Track)",
    traj_comb_prompt: "Trajectory Cont.",
    llm_acts: "LLM + ACTS",
    coverup: "CoverUp"
  }
};

const METHOD_COLORS = {
  eviweave: "#17665e",
  testora_spec_oracle: "#356484",
  tdd_agent: "#b24c3e",
  llm_acts: "#9f5a21",
  traj_comb_prompt: "#6b4c8a",
  coverup: "#788582"
};
const FALLBACK_COLORS = ["#2b6f6a", "#8f4a67", "#4c5f8f", "#7a6634", "#556b52"];

const I18N = {
  zh: {
    eyebrow: "评测分析报告 · 软件补丁组合缺陷检测",
    defaultTitle: "补丁组合缺陷检测评测报告",
    abstract: "报告比较交付版与参考版上的测试结果、示例输出、时间和费用。版本差异仅是进一步核查的线索。",
    generatedPrefix: "生成时间：",
    guideTitle: "阅读说明：判定口径与评测方法",
    guideHint: "点击展开或收起",
    guideHtml: `
      <div>
        <h3>一、结果判定口径</h3>
        <ul>
          <li>绿色表示同一具名测试在交付版失败、参考版通过（F2P）。Testora 另以示例输出差异（Δ）计。</li>
          <li>赭色表示同一测试在两版均失败，或 Testora 示例输出相同。两侧失败的原因可能不同。</li>
          <li>蓝灰色表示无法评分，包括无参考版、跳过、收集或夹具报错、超时和缺少结果。</li>
          <li>矩阵按差异、同败或相同、未评分的顺序显示。汇总表保留重叠的类别。是否发现了原评测的同因缺陷需另行复核。</li>
        </ul>
      </div>
      <div>
        <h3>二、参与评测的方法</h3>
        <ul>
          <li><strong>EviWeave</strong>：零大模型开销回放开发轨迹，提炼互补测试与源码证据，再结合需求说明生成针对性组合测试。</li>
          <li><strong>Testora（需求核验）</strong>：依据需求与补丁改动生成 20 段可执行示例，在改动前后版本运行并由模型逐条判别是否违背需求。</li>
          <li><strong>LLM + ACTS</strong>：先建模交互参数，借助组合测试工具 ACTS 生成两两覆盖表，再编写并修复可执行单测。</li>
          <li><strong>全轨迹续写</strong>：直接续接智能体提交前的完整对话与容器环境，要求继续补写组合测试。</li>
          <li><strong>CoverUp</strong>：以代码行与分支覆盖率为导向，迭代生成并筛选能通过当前补丁的单元测试。</li>
        </ul>
      </div>
    `,
    fBenchmark: "数据集",
    fModel: "模型",
    fMethod: "方法",
    fStatus: "运行状态",
    fSearch: "任务检索",
    searchPlaceholder: "按任务名筛选…",
    allOpt: "全部",
    reset: "重置",
    showing: (a, b) => `显示 ${a} / ${b} 条记录`,
    statusLabels: { ok: "正常完成", timeout: "运行超时", env_incompatible: "环境不兼容", api_error: "接口报错" },
    verdictLabels: {
      hit: "F2P / Δ", same: "同败 / 相同输出", alert: "未评分", miss: "无失败信号",
      timeout: "运行超时", incompat: "环境不兼容", err: "接口报错"
    },
    kpiTotal: "当前记录总数",
    kpiTotalSub: (o, t, i, e) => `完成 ${o} · 超时 ${t} · 不兼容 ${i} · 报错 ${e}`,
    kpiHit: "F2P / Δ",
    kpiHitSub: (pct, nRef) => `在 ${nRef} 次带参考版的运行中占比 ${pct}`,
    kpiHitNoRef: "当前筛选无带标准修复的任务",
    kpiUngraded: "含未评分项的运行占比",
    kpiUngradedSub: (n, sig, v) => `同败或输出相同 ${n} 次 · 总触发 ${sig}/${v}`,
    kpiCost: "累计费用与 Token",
    kpiCostSub: (tok) => `累计消耗 ${tok} Token（含全部状态）`,
    kpiTime: "单次有效运行均耗时",
    kpiTimeSub: (med, v) => `中位数 ${med} · 共 ${v} 次有效运行`,

    findNum: "核心发现",
    findTitle: "基于当前筛选切片的自动定量分析",
    findSub: "随上方筛选条件实时重算",

    fig1Num: "图 1",
    fig1Title: "按指标分面的多维对比（模型 × 方法四联子图）",
    fig1Lin: "线性刻度",
    fig1Log: "对数刻度（耗时/费用）",
    f1aTitle: "1A. F2P / Δ 占比（%）",
    f1aTitleAlert: "1A. 待测补丁触发率（%）",
    f1aMeta: "按模型分组",
    f1bTitle: "1B. 含未评分项的运行占比",
    f1bMeta: "分母为有效运行",
    f1cTitle: "1C. 单题平均耗时（分钟）",
    f1cMeta: "越低越快",
    f1dTitle: "1D. 单题平均 API 费用（美元）",
    f1dMeta: "越低越省",
    fig1Cap: "按方法与模型比较结果、未评分占比、耗时和费用。",

    fig2Num: "图 2",
    fig2Title: "分数据集结果构成对比（有参考版 vs. 待复核）",
    fig2Cap: "严格区分含官方标准修复的基准（左）与无标准修复的基准（右），按模型分组展示 100% 堆叠结果占比，避免不同核验口径混排干扰判断。",

    fig3aNum: "图 3A",
    fig3aTitle: "效率前沿：差异占比与开销",
    xCostBtn: "横轴：费用",
    xTimeBtn: "横轴：耗时",
    xLogBtn: "对数轴",
    xLinBtn: "线性轴",
    xCostAxis: "单题平均费用（美元）",
    xTimeAxis: "单题平均耗时（分钟）",
    yHitAxis: "F2P / Δ 占比（%）",
    yAlertAxis: "待测补丁触发率（%）",
    paretoLbl: "帕累托前沿",
    fig3aCap: "虚线连接非支配的帕累托最优组合（左上角最优）。默认开启对数横轴，避免低耗时/低费用模型被压缩在左侧边界；圆点大小反映平均 Token 消耗。",

    fig3bNum: "图 3B",
    fig3bTitle: "方法互补性与独占差异分析",
    compUnion: "任一方法观察到差异",
    compShared: "多方法共同观察到差异",
    compUnique: "该方法独占差异",
    overlapTitle: "两两方法差异任务重合数（括号内为 Jaccard 相似度）",
    fig3bCap: "按交付实例统计哪些方法观察到 F2P 或示例输出差异。",
    noRefComp: "当前筛选无带参考版的任务。",

    fig4aNum: "图 4A",
    fig4aTitle: "单题 Token 构成与“推理税”占比",
    tokUncached: "未缓存输入",
    tokCached: "缓存命中输入",
    tokVisible: "常规输出",
    tokReasoning: "推理思考",
    fig4aCap: "拆解单题平均 Token 消耗，并在右侧标注推理思考占全部输出 Token 的比例（推理模型往往有 90%+ 输出消耗在隐藏思维链上）。",

    fig4bNum: "图 4B",
    fig4bTitle: "耗时分布范围（Min / 中位 / P90 / Max）与吞吐",
    whiskerRange: "P10–P90 区间",
    whiskerMed: "中位数",
    whiskerMax: "最大值长尾",
    fig4bCap: "箱须图展示各组有效运行的耗时分布：横线覆盖最小到最大值，粗条为 P10–P90，实心圆点为中位数；右侧列明有效输出吞吐（Token/秒），直观揭示长尾极端耗时。",

    fig5Num: "图 5",
    fig5Title: "逐任务 × 方法检测矩阵",
    mfAll: "全部任务",
    mfHit: "仅看 F2P / Δ",
    mfUnique: "仅看独占差异",
    mfSame: "仅看同败或输出相同",
    fig5Cap: "每行对应一次交付。点击单元格查看具名测试和未评分原因。",

    tab1Num: "表 1",
    tab1Title: "分组汇总统计（数据集 × 模型 × 方法）",
    tab1Cap: "点击列标题排序。含多项测试的同一次运行可计入多列。",
    tab2Num: "表 2",
    tab2Title: "逐次运行详细记录",
    tab2Cap: "点击任意行可在右侧展开完整统计与原始 JSON。",
    matrixTaskCol: "任务（数据集 · 模型 · 语言）",
    sumCols: [
      ["benchmark", "数据集", false],
      ["model", "模型", false],
      ["method", "方法", false],
      ["n_valid", "有效 / 总数", true],
      ["avg_min", "均耗时", true],
      ["avg_tok_k", "均 Token", true],
      ["total_cost", "累计费用", true],
      ["signal_tasks", "触发失败", true],
      ["contrast_tasks", "F2P / Δ", true],
      ["ungraded_rate", "未评分占比", true],
      ["cost_per_contrast", "单次差异成本", true],
      ["same_tasks", "同败 / 相同输出", true]
    ],
    runCols: [
      ["数据集", false], ["模型", false], ["方法", false], ["任务名称", false], ["结果判定", false],
      ["耗时", true], ["总 Token", true], ["费用", true], ["失败 / 标记", true], ["F2P / 同败 / Δ / 相同 / 未评分", true]
    ],
    drawerClose: "关闭",
    drawerRawSum: "查看原始记录（JSON）",
    drawerDiagPrefix: "说明：",
    drawerKv: {
      verdict: "结果判定", status: "运行状态", dur: "耗时", cost: "API 费用",
      calls: "模型调用", inTok: "输入 / 缓存命中", outTok: "输出 / 推理思考",
      buggySig: "待测补丁（失败 / 通过）", refCheck: "标准修复核验", bytes: "生成代码大小", outDir: "结果目录"
    },
    refEligibleZero: "可核验（未触发失败）",
    refNone: "该数据集无标准修复",
    refDetail: r => `F2P ${r.n_fail_to_pass} · 同败 ${r.n_both_failed} · Δ ${r.n_diverged} · 相同输出 ${r.n_unchanged} · 未评分 ${r.n_ungraded}`,
    empty: "当前筛选条件下暂无记录。",
    chipContrast: (n, d) => `${n} F2P / Δ · ${d}`,
    chipAlert: (n, d) => `${n} 失败 · ${d}`,
    tipGold: "F2P / Δ",
    tipUngraded: "未评分占比",
    tipSame: "同败 / 相同输出",
    tipAlert: "触发失败",
    tipTime: "平均耗时",
    tipCost: "平均费用",
    tipTok: "平均 Token",
    na: "无标准修复",
    unitMinFull: " 分钟",
    unitSecFull: " 秒",
    unitMinShort: " 分",
    unitSecShort: " 秒",
    unitBytes: " 字节",
    unitCalls: " 次",
    langNames: { python: "Python", typescript: "TypeScript", javascript: "JavaScript", go: "Go", rust: "Rust" }
  },
  en: {
    eyebrow: "Analytical Evaluation Report · Combinatorial Defect Detection",
    defaultTitle: "Post-Patch Combinatorial Testing Evaluation Report",
    abstract: "This report compares named test outcomes, example output, runtime and cost. Differences between versions require further investigation.",
    generatedPrefix: "Generated ",
    guideTitle: "Reading Guide: Verification Criteria & Methods",
    guideHint: "Click to expand or collapse",
    guideHtml: `
      <div>
        <h3>1. Verification Criteria</h3>
        <ul>
          <li>Green means the same named test failed on the submission and passed on the reference (F2P). For Testora, Δ denotes a difference in normalized example output.</li>
          <li>Ochre means both calls failed, possibly for different reasons, or Testora output was unchanged.</li>
          <li>Blue means ungraded, including unavailable references, skips, collection or fixture errors, timeouts and missing results.</li>
          <li>The matrix prioritizes contrasts, then both failed or unchanged output, then ungraded items. Summary counts can overlap. Matching the benchmark failure cause requires separate review.</li>
        </ul>
      </div>
      <div>
        <h3>2. Evaluated Methods</h3>
        <ul>
          <li><strong>EviWeave</strong>: Replays trajectories with zero LLM cost, extracts complementary evidence pairs, and generates specification-grounded combinatorial tests.</li>
          <li><strong>Testora (Spec-Oracle)</strong>: Generates 20 executable examples from the spec &amp; diff, executes them before/after the patch, and classifies spec violations.</li>
          <li><strong>LLM + ACTS</strong>: Models interacting parameters, builds a 2-way covering array via NIST ACTS 3.2, and generates/repairs executable unit tests.</li>
          <li><strong>Trajectory Cont.</strong>: Resumes the coding agent's pre-submission trajectory and container state to author combinatorial tests.</li>
          <li><strong>CoverUp</strong>: Coverage-guided iterative unit test generation maximizing line and branch coverage.</li>
        </ul>
      </div>
    `,
    fBenchmark: "Benchmark",
    fModel: "Model",
    fMethod: "Method",
    fStatus: "Status",
    fSearch: "Task",
    searchPlaceholder: "Filter by task name...",
    allOpt: "All",
    reset: "Reset",
    showing: (a, b) => `Showing ${a} / ${b} runs`,
    statusLabels: { ok: "Completed", timeout: "Timed Out", env_incompatible: "Env. Unsupported", api_error: "API Error" },
    verdictLabels: {
      hit: "F2P / Δ", same: "Both failed / same output", alert: "Ungraded", miss: "No failure signal",
      timeout: "Timed Out", incompat: "Env. Unsupported", err: "API Error"
    },
    kpiTotal: "Runs in View",
    kpiTotalSub: (o, t, i, e) => `ok ${o} · timeout ${t} · unsupported ${i} · err ${e}`,
    kpiHit: "F2P / Δ",
    kpiHitSub: (pct, nRef) => `${pct} across ${nRef} reference-eligible runs`,
    kpiHitNoRef: "No reference-fix tasks in view",
    kpiUngraded: "Runs with ungraded items",
    kpiUngradedSub: (n, sig, v) => `${n} both failed / same output · ${sig}/${v} triggered`,
    kpiCost: "Total API Spend",
    kpiCostSub: (tok) => `${tok} total tokens (all statuses)`,
    kpiTime: "Mean Runtime / Run",
    kpiTimeSub: (med, v) => `Median ${med} · ${v} valid runs`,

    findNum: "Key Findings",
    findTitle: "Auto-Synthesized Quantitative Insights",
    findSub: "Recomputed live from active filters",

    fig1Num: "Figure 1.",
    fig1Title: "Metric-by-Category Small Multiples (Model × Method)",
    fig1Lin: "Linear Scale",
    fig1Log: "Log Scale (Time / Cost)",
    f1aTitle: "1A. F2P / Δ rate (%)",
    f1aTitleAlert: "1A. Submitted-Patch Trigger Rate (%)",
    f1aMeta: "Grouped by model",
    f1bTitle: "1B. Runs with ungraded items (%)",
    f1bMeta: "Share of valid runs",
    f1cTitle: "1C. Mean Runtime per Task (min)",
    f1cMeta: "Lower is faster",
    f1dTitle: "1D. Mean Cost per Task (USD)",
    f1dMeta: "Lower is cheaper",
    fig1Cap: "Compare outcomes, ungraded runs, time and cost across methods and models.",

    fig2Num: "Figure 2.",
    fig2Title: "Benchmark-Separated Outcome Composition",
    fig2Cap: "Separates benchmarks with official reference fixes (left) from unverified benchmarks (right) so distinct verification regimes are never conflated.",

    fig3aNum: "Figure 3A.",
    fig3aTitle: "Pareto Efficiency Frontier (Contrast Rate vs. Cost / Time)",
    xCostBtn: "X: Avg USD",
    xTimeBtn: "X: Avg Min",
    xLogBtn: "Log X",
    xLinBtn: "Linear X",
    xCostAxis: "Mean Cost per Valid Task (USD)",
    xTimeAxis: "Mean Runtime per Valid Task (min)",
    yHitAxis: "F2P / Δ rate (%)",
    yAlertAxis: "Submitted-Patch Trigger Rate (%)",
    paretoLbl: "Pareto Frontier",
    fig3aCap: "Dashed line traces the non-dominated Pareto frontier (upper-left optimal). Log scale prevents low-cost/fast models from collapsing against the left axis; bubble radius reflects average token volume.",

    fig3bNum: "Figure 3B.",
    fig3bTitle: "Method Complementarity & Unique Contrasts",
    compUnion: "Ensemble Union (Any Method)",
    compShared: "Shared Contrasts",
    compUnique: "Unique to This Method",
    overlapTitle: "Pairwise Task Overlap (Jaccard % in parentheses)",
    fig3bCap: "Compare the sets of submissions with F2P or divergent example output across methods.",
    noRefComp: "No tasks with a reference in this slice.",

    fig4aNum: "Figure 4A.",
    fig4aTitle: "Token Anatomy & Reasoning-Token Share",
    tokUncached: "Uncached Input",
    tokCached: "Cached Input",
    tokVisible: "Visible Output",
    tokReasoning: "Reasoning",
    fig4aCap: "Decomposes mean tokens per valid run and annotates the fraction of output tokens consumed by hidden chain-of-thought reasoning.",

    fig4bNum: "Figure 4B.",
    fig4bTitle: "Runtime Distribution (Min / Med / P90 / Max) & Throughput",
    whiskerRange: "P10–P90 Band",
    whiskerMed: "Median",
    whiskerMax: "Max Outlier",
    fig4bCap: "Whisker plot displays min-to-max runtime spread with P10–P90 band and median dot, alongside effective output throughput (tokens/sec) on the right.",

    fig5Num: "Figure 5.",
    fig5Title: "Per-Task × Method Outcome Matrix",
    mfAll: "All Tasks",
    mfHit: "F2P / Δ",
    mfUnique: "Unique Catches",
    mfSame: "Both failed / same output",
    fig5Cap: "Each row is a submission. Click a cell to inspect named outcomes and ungraded reasons.",

    tab1Num: "Table 1.",
    tab1Title: "Aggregated Summary (Benchmark × Model × Method)",
    tab1Cap: "Click a column to sort. A run with multiple tests may appear in several outcome columns.",
    tab2Num: "Table 2.",
    tab2Title: "Individual Run Details",
    tab2Cap: "Click any row to open the side inspector with full diagnostics and raw JSON.",
    matrixTaskCol: "Task (Benchmark · Model · Language)",
    sumCols: [
      ["benchmark", "Benchmark", false],
      ["model", "Model", false],
      ["method", "Method", false],
      ["n_valid", "Valid / Total", true],
      ["avg_min", "Avg Time", true],
      ["avg_tok_k", "Avg Tokens", true],
      ["total_cost", "Total USD", true],
      ["signal_tasks", "Triggered", true],
      ["contrast_tasks", "F2P / Δ", true],
      ["ungraded_rate", "Ungraded %", true],
      ["cost_per_contrast", "USD / contrast", true],
      ["same_tasks", "Both failed / same output", true]
    ],
    runCols: [
      ["Benchmark", false], ["Model", false], ["Method", false], ["Task", false], ["Outcome", false],
      ["Time", true], ["Tokens", true], ["USD", true], ["Triggers", true], ["F2P / Both / Δ / Same / Ungraded", true]
    ],
    drawerClose: "Close",
    drawerRawSum: "Show raw JSON record",
    drawerDiagPrefix: "Note: ",
    drawerKv: {
      verdict: "Outcome", status: "Status", dur: "Runtime", cost: "API Cost",
      calls: "LLM Calls", inTok: "Input / Cached", outTok: "Output / Reasoning",
      buggySig: "Submitted Patch (Fail / Pass)", refCheck: "Reference Fix Check", bytes: "Generated Size", outDir: "Output Directory"
    },
    refEligibleZero: "Eligible (0 failures)",
    refNone: "No reference fix",
    refDetail: r => `F2P ${r.n_fail_to_pass} · both failed ${r.n_both_failed} · Δ ${r.n_diverged} · same ${r.n_unchanged} · ungraded ${r.n_ungraded}`,
    empty: "No runs match the current filter.",
    chipContrast: (n, d) => `${n} contrasts · ${d}`,
    chipAlert: (n, d) => `${n} fail · ${d}`,
    tipGold: "F2P / Δ",
    tipUngraded: "Ungraded rate",
    tipSame: "Both failed / same output",
    tipAlert: "Triggered",
    tipTime: "Avg Runtime",
    tipCost: "Avg Cost",
    tipTok: "Avg Tokens",
    na: "No reference fix",
    unitMinFull: "m",
    unitSecFull: "s",
    unitMinShort: "m",
    unitSecShort: "s",
    unitBytes: " B",
    unitCalls: "",
    langNames: { python: "Python", typescript: "TypeScript", javascript: "JavaScript", go: "Go", rust: "Rust" }
  }
};

const state = {
  lang: INITIAL_LANG === "zh" ? "zh" : "en",
  benchmark: "ALL",
  model: "ALL",
  method: "ALL",
  status: "ALL",
  search: "",
  f1Scale: "linear",
  xMode: "cost",
  xScale: "log",
  matrixFilter: "all",
  sortCol: "benchmark",
  sortAsc: true
};

function t() { return I18N[state.lang]; }
function bmLabel(bm) { return BENCHMARK_NAMES[bm] || bm; }
function methodLabel(m) { return (METHOD_NAMES[state.lang] && METHOD_NAMES[state.lang][m]) || m; }
function langLabel(lg) { return (t().langNames && t().langNames[lg]) || lg || "Python"; }
function shortModel(m) { return m.replace("-flash", "").replace("-luna", ""); }
function sortMethods(arr) {
  return [...arr].sort((a, b) => {
    const ia = METHOD_ORDER.indexOf(a), ib = METHOD_ORDER.indexOf(b);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || a.localeCompare(b);
  });
}
function sortModels(arr) {
  return [...arr].sort((a, b) => {
    const ia = MODEL_ORDER.indexOf(a), ib = MODEL_ORDER.indexOf(b);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib) || a.localeCompare(b);
  });
}
function methodColor(m) {
  if (METHOD_COLORS[m]) return METHOD_COLORS[m];
  let h = 0;
  for (let i = 0; i < m.length; i++) h = (h * 31 + m.charCodeAt(i)) >>> 0;
  return FALLBACK_COLORS[h % FALLBACK_COLORS.length];
}
function esc(s) {
  return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}
function fmtTok(n) {
  if (!n) return "0";
  if (n >= 1e6) return (n / 1e6).toFixed(2) + "M";
  if (n >= 1e3) return (n / 1e3).toFixed(1) + "k";
  return String(Math.round(n));
}
function fmtDur(s, compact) {
  const L = t();
  if (!s) return "0" + (compact ? L.unitSecShort : L.unitSecFull);
  if (s >= 60) return (s / 60).toFixed(1) + (compact ? L.unitMinShort : L.unitMinFull);
  return s.toFixed(1) + (compact ? L.unitSecShort : L.unitSecFull);
}
function fmtBytes(b) {
  const L = t();
  if (!b) return "0" + L.unitBytes;
  if (b >= 1024) return (b / 1024).toFixed(1) + " KB";
  return b + L.unitBytes;
}
function quantile(sorted, q) {
  if (!sorted.length) return 0;
  const pos = (sorted.length - 1) * q;
  const base = Math.floor(pos);
  const rest = pos - base;
  return sorted[base + 1] !== undefined ? sorted[base] + rest * (sorted[base + 1] - sorted[base]) : sorted[base];
}
function localizeReason(reason) {
  if (!reason) return "";
  if (state.lang !== "zh") return reason;
  const low = reason.toLowerCase();
  if (low.includes("insufficient_balance") || low.includes("insufficient_quota") || low.includes("配额不足") || low.includes("余额不足")) {
    return "该模型账户额度不足，已自动中止该分组剩余任务（充值后使用 --resume 可断点续跑）。";
  }
  if (low.includes("python") && low.includes("3.12")) {
    return "目标容器 Python 版本与 CoverUp 依赖环境（Python 3.12）不兼容，已自动跳过。";
  }
  if (low.includes("timeout") || low.includes("exceeded") || low.includes("budget")) return "运行超过预设时间上限。";
  if (low.includes("limitsexceeded")) return "已达到最大交互步数上限。";
  return reason;
}
function classifyVerdict(r) {
  if (r.status === "api_error") return { key: "err", cls: "st-err" };
  if (r.status === "env_incompatible") return { key: "incompat", cls: "st-incompat" };
  if (r.n_fail_to_pass || r.n_diverged) return { key: "hit", cls: "st-hit" };
  if (r.n_both_failed || r.n_unchanged) return { key: "same", cls: "st-same" };
  if (r.n_ungraded) return { key: "alert", cls: "st-alert" };
  if (r.status === "timeout") return { key: "timeout", cls: "st-timeout" };
  return { key: "miss", cls: "st-miss" };
}

function showTip(e, html) {
  const tip = document.getElementById("elTooltip");
  tip.innerHTML = html;
  tip.style.display = "block";
  tip.style.left = Math.min(window.innerWidth - 320, e.clientX + 14) + "px";
  tip.style.top = Math.max(10, e.clientY - 12) + "px";
}
function hideTip() { document.getElementById("elTooltip").style.display = "none"; }

function rebuildSelect(id, values, labelFn, currentVal) {
  const el = document.getElementById(id);
  el.innerHTML = `<option value="ALL">${esc(t().allOpt)}</option>` +
    values.map(v => `<option value="${esc(v)}">${esc(labelFn(v))}</option>`).join("");
  el.value = values.includes(currentVal) ? currentVal : "ALL";
}

function syncStaticChrome() {
  const L = t();
  document.documentElement.lang = state.lang === "zh" ? "zh-CN" : "en";
  document.getElementById("btnLangZh").classList.toggle("active", state.lang === "zh");
  document.getElementById("btnLangEn").classList.toggle("active", state.lang === "en");
  const titleText = CUSTOM_TITLE && CUSTOM_TITLE[state.lang] ? CUSTOM_TITLE[state.lang] : L.defaultTitle;
  document.title = titleText;
  document.getElementById("elEyebrow").textContent = L.eyebrow;
  document.getElementById("elTitle").textContent = titleText;
  document.getElementById("elAbstract").textContent = L.abstract;
  document.getElementById("elStamp").textContent = L.generatedPrefix + GENERATED_AT;
  document.getElementById("elGuideTitle").textContent = L.guideTitle;
  document.getElementById("elGuideHint").textContent = L.guideHint;
  document.getElementById("elGuideBody").innerHTML = L.guideHtml;

  document.getElementById("lblBenchmark").textContent = L.fBenchmark;
  document.getElementById("lblModel").textContent = L.fModel;
  document.getElementById("lblMethod").textContent = L.fMethod;
  document.getElementById("lblStatus").textContent = L.fStatus;
  document.getElementById("lblSearch").textContent = L.fSearch;
  document.getElementById("fSearch").placeholder = L.searchPlaceholder;
  document.getElementById("btnReset").textContent = L.reset;

  rebuildSelect("fBenchmark", [...new Set(RAW_ROWS.map(r => r.benchmark))].sort(), bmLabel, state.benchmark);
  rebuildSelect("fModel", sortModels([...new Set(RAW_ROWS.map(r => r.model))]), x => x, state.model);
  rebuildSelect("fMethod", sortMethods([...new Set(RAW_ROWS.map(r => r.method))]), methodLabel, state.method);
  rebuildSelect("fStatus", ["ok", "timeout", "env_incompatible", "api_error"], s => L.statusLabels[s] || s, state.status);

  document.getElementById("findNum").textContent = L.findNum;
  document.getElementById("findTitle").textContent = L.findTitle;
  document.getElementById("findSub").textContent = L.findSub;

  document.getElementById("fig1Num").textContent = L.fig1Num;
  document.getElementById("fig1Title").textContent = L.fig1Title;
  document.getElementById("btnF1Lin").textContent = L.fig1Lin;
  document.getElementById("btnF1Log").textContent = L.fig1Log;
  document.getElementById("f1bTitle").textContent = L.f1bTitle;
  document.getElementById("f1bMeta").textContent = L.f1bMeta;
  document.getElementById("f1cTitle").textContent = L.f1cTitle;
  document.getElementById("f1cMeta").textContent = L.f1cMeta;
  document.getElementById("f1dTitle").textContent = L.f1dTitle;
  document.getElementById("f1dMeta").textContent = L.f1dMeta;
  document.getElementById("fig1Cap").textContent = L.fig1Cap;

  document.getElementById("fig2Num").textContent = L.fig2Num;
  document.getElementById("fig2Title").textContent = L.fig2Title;
  document.getElementById("fig2Cap").textContent = L.fig2Cap;
  document.getElementById("fig2Legend").innerHTML = `
    <span class="legend-item"><span class="sw" style="background:var(--hit)"></span>${esc(L.verdictLabels.hit)}</span>
    <span class="legend-item"><span class="sw" style="background:var(--same)"></span>${esc(L.verdictLabels.same)}</span>
    <span class="legend-item"><span class="sw" style="background:var(--alert)"></span>${esc(L.verdictLabels.alert)}</span>
    <span class="legend-item"><span class="sw" style="background:var(--miss-line)"></span>${esc(L.verdictLabels.miss)}</span>
    <span class="legend-item"><span class="sw" style="background:var(--timeout)"></span>${esc(L.verdictLabels.timeout)}</span>
    <span class="legend-item"><span class="sw" style="background:var(--incompat-ink)"></span>${esc(L.verdictLabels.incompat)}</span>
  `;

  document.getElementById("fig3aNum").textContent = L.fig3aNum;
  document.getElementById("fig3aTitle").textContent = L.fig3aTitle;
  document.getElementById("fig3aCap").textContent = L.fig3aCap;
  document.getElementById("btnXCost").textContent = L.xCostBtn;
  document.getElementById("btnXTime").textContent = L.xTimeBtn;
  document.getElementById("btnXLog").textContent = L.xLogBtn;
  document.getElementById("btnXLin").textContent = L.xLinBtn;

  document.getElementById("fig3bNum").textContent = L.fig3bNum;
  document.getElementById("fig3bTitle").textContent = L.fig3bTitle;
  document.getElementById("fig3bCap").textContent = L.fig3bCap;
  document.getElementById("fig3bLegend").innerHTML = `
    <span class="legend-item"><span class="sw" style="background:var(--hit)"></span>${esc(L.compUnique)}</span>
    <span class="legend-item"><span class="sw" style="background:#7fb3a8"></span>${esc(L.compShared)}</span>
  `;

  document.getElementById("fig4aNum").textContent = L.fig4aNum;
  document.getElementById("fig4aTitle").textContent = L.fig4aTitle;
  document.getElementById("fig4aCap").textContent = L.fig4aCap;
  document.getElementById("fig4aLegend").innerHTML = `
    <span class="legend-item"><span class="sw" style="background:#356484"></span>${esc(L.tokUncached)}</span>
    <span class="legend-item"><span class="sw" style="background:#9ebbd0"></span>${esc(L.tokCached)}</span>
    <span class="legend-item"><span class="sw" style="background:#6b4c8a"></span>${esc(L.tokVisible)}</span>
    <span class="legend-item"><span class="sw" style="background:#a65e4c"></span>${esc(L.tokReasoning)}</span>
  `;

  document.getElementById("fig4bNum").textContent = L.fig4bNum;
  document.getElementById("fig4bTitle").textContent = L.fig4bTitle;
  document.getElementById("fig4bCap").textContent = L.fig4bCap;
  document.getElementById("fig4bLegend").innerHTML = `
    <span class="legend-item"><span class="sw" style="background:#8ea6a2;height:5px"></span>${esc(L.whiskerRange)}</span>
    <span class="legend-item"><span class="sw" style="background:var(--ink);border-radius:50%"></span>${esc(L.whiskerMed)}</span>
    <span class="legend-item"><span class="sw" style="background:var(--same);height:2px"></span>${esc(L.whiskerMax)}</span>
  `;

  document.getElementById("fig5Num").textContent = L.fig5Num;
  document.getElementById("fig5Title").textContent = L.fig5Title;
  document.getElementById("fig5Cap").textContent = L.fig5Cap;
  document.getElementById("btnMfAll").textContent = L.mfAll;
  document.getElementById("btnMfHit").textContent = L.mfHit;
  document.getElementById("btnMfUnique").textContent = L.mfUnique;
  document.getElementById("btnMfSame").textContent = L.mfSame;
  document.getElementById("fig5Legend").innerHTML = [
    ["st-hit", L.verdictLabels.hit], ["st-same", L.verdictLabels.same], ["st-alert", L.verdictLabels.alert],
    ["st-miss", L.verdictLabels.miss], ["st-timeout", L.verdictLabels.timeout],
    ["st-incompat", L.verdictLabels.incompat], ["st-err", L.verdictLabels.err]
  ].map(([cls, lbl]) => `<span class="legend-item"><span class="pill-sm ${cls}">${esc(lbl)}</span></span>`).join("");

  document.getElementById("tab1Num").textContent = L.tab1Num;
  document.getElementById("tab1Title").textContent = L.tab1Title;
  document.getElementById("tab1Cap").textContent = L.tab1Cap;
  document.getElementById("elSummaryHead").innerHTML = L.sumCols.map(([col, lbl, isNum]) =>
    `<th data-col="${col}" class="${isNum ? "num" : ""}">${esc(lbl)}${state.sortCol === col ? (state.sortAsc ? " ↑" : " ↓") : ""}</th>`
  ).join("");
  document.querySelectorAll("#elSummaryHead th[data-col]").forEach(th => {
    th.addEventListener("click", () => {
      const col = th.dataset.col;
      if (state.sortCol === col) state.sortAsc = !state.sortAsc;
      else { state.sortCol = col; state.sortAsc = true; }
      syncStaticChrome();
      render();
    });
  });

  document.getElementById("tab2Num").textContent = L.tab2Num;
  document.getElementById("tab2Title").textContent = L.tab2Title;
  document.getElementById("tab2Cap").textContent = L.tab2Cap;
  document.getElementById("elRunsHead").innerHTML = L.runCols.map(([lbl, isNum]) =>
    `<th class="${isNum ? "num" : ""}">${esc(lbl)}</th>`
  ).join("");

  document.getElementById("elDrawerClose").textContent = L.drawerClose;
  document.getElementById("elDrawerRawSum").textContent = L.drawerRawSum;
}

function filteredRows() {
  return RAW_ROWS.filter(r => {
    if (state.benchmark !== "ALL" && r.benchmark !== state.benchmark) return false;
    if (state.model !== "ALL" && r.model !== state.model) return false;
    if (state.method !== "ALL" && r.method !== state.method) return false;
    if (state.status !== "ALL" && r.status !== state.status) return false;
    if (state.search && !(r.slug.toLowerCase().includes(state.search) || r.id.toLowerCase().includes(state.search))) return false;
    return true;
  });
}

function aggregate(rows, byBenchmark) {
  const map = new Map();
  for (const r of rows) {
    const k = byBenchmark ? `${r.benchmark}||${r.model}||${r.method}` : `${r.model}||${r.method}`;
    if (!map.has(k)) map.set(k, { benchmark: byBenchmark ? r.benchmark : "ALL", model: r.model, method: r.method, items: [] });
    map.get(k).items.push(r);
  }
  const out = [];
  for (const g of map.values()) {
    const items = g.items;
    const valid = items.filter(x => x.status === "ok" || x.status === "timeout");
    const n_v = valid.length;
    const refElig = valid.filter(x => x.has_gold_patch || x.gold_evaluated);
    const contrasts = valid.filter(x => classifyVerdict(x).key === "hit").length;
    const sameTasks = valid.filter(x => x.n_both_failed || x.n_unchanged).length;
    const ungraded = valid.filter(x => x.n_ungraded).length;
    const sigTasks = valid.filter(x => (x.buggy_signal_count || 0) > 0).length;
    const totCost = items.reduce((s, x) => s + (x.cost_usd || 0), 0);
    const validCost = valid.reduce((s, x) => s + (x.cost_usd || 0), 0);
    const durs = valid.map(x => x.duration_s || 0).sort((a, b) => a - b);
    const sumDur = durs.reduce((a, b) => a + b, 0);
    const avgDur = n_v ? sumDur / n_v : 0;
    const avgPrompt = n_v ? valid.reduce((s, x) => s + (x.prompt_tokens || 0), 0) / n_v : 0;
    const avgCached = n_v ? valid.reduce((s, x) => s + (x.cached_tokens || 0), 0) / n_v : 0;
    const sumComp = valid.reduce((s, x) => s + (x.completion_tokens || 0), 0);
    const avgComp = n_v ? sumComp / n_v : 0;
    const avgReas = n_v ? valid.reduce((s, x) => s + (x.reasoning_tokens || 0), 0) / n_v : 0;
    out.push({
      benchmark: g.benchmark,
      model: g.model,
      method: g.method,
      n_total: items.length,
      n_valid: n_v,
      n_ok: items.filter(x => x.status === "ok").length,
      n_timeout: items.filter(x => x.status === "timeout").length,
      n_incompat: items.filter(x => x.status === "env_incompatible").length,
      n_err: items.filter(x => x.status === "api_error").length,
      gold_eligible: refElig.length,
      contrast_tasks: contrasts,
      contrast_rate: refElig.length ? contrasts / refElig.length : null,
      ungraded_rate: n_v ? ungraded / n_v : null,
      cost_per_contrast: contrasts ? totCost / contrasts : null,
      same_tasks: sameTasks,
      ungraded_tasks: ungraded,
      signal_tasks: sigTasks,
      total_cost: totCost,
      avg_cost: n_v ? validCost / n_v : 0,
      avg_min: avgDur / 60,
      min_min: durs.length ? durs[0] / 60 : 0,
      p10_min: quantile(durs, 0.1) / 60,
      med_min: quantile(durs, 0.5) / 60,
      p90_min: quantile(durs, 0.9) / 60,
      max_min: durs.length ? durs[durs.length - 1] / 60 : 0,
      tps: sumDur > 0 ? sumComp / sumDur : 0,
      avg_prompt: avgPrompt,
      avg_cached: avgCached,
      avg_comp: avgComp,
      avg_reas: avgReas,
      reas_ratio: avgComp > 0 ? avgReas / avgComp : 0,
      avg_tok_k: (avgPrompt + avgComp) / 1000
    });
  }
  return out;
}

function renderMetrics(rows) {
  const L = t();
  const valid = rows.filter(r => r.status === "ok" || r.status === "timeout");
  const nOk = rows.filter(r => r.status === "ok").length;
  const nTo = rows.filter(r => r.status === "timeout").length;
  const nInc = rows.filter(r => r.status === "env_incompatible").length;
  const nErr = rows.filter(r => r.status === "api_error").length;
  const refElig = valid.filter(r => r.has_gold_patch || r.gold_evaluated);
  const contrasts = valid.filter(r => classifyVerdict(r).key === "hit").length;
  const sameTasks = valid.filter(r => r.n_both_failed || r.n_unchanged).length;
  const sig = valid.filter(r => (r.buggy_signal_count || 0) > 0).length;
  const totUsd = rows.reduce((s, r) => s + (r.cost_usd || 0), 0);
  const totTok = rows.reduce((s, r) => s + (r.total_tokens || 0), 0);
  const durs = valid.map(r => r.duration_s || 0).sort((a, b) => a - b);
  const avgDur = valid.length ? durs.reduce((a, b) => a + b, 0) / valid.length : 0;
  const medDur = quantile(durs, 0.5);

  const hitStr = refElig.length ? `${contrasts} / ${refElig.length}` : "—";
  const hitSub = refElig.length
    ? L.kpiHitSub(((contrasts / refElig.length) * 100).toFixed(1) + "%", refElig.length)
    : L.kpiHitNoRef;
  const ungradedStr = valid.length ? (valid.filter(r => r.n_ungraded).length * 100 / valid.length).toFixed(1) + "%" : "—";

  document.getElementById("elMetrics").innerHTML = `
    <div class="metric-cell">
      <div class="metric-k">${esc(L.kpiTotal)}</div>
      <div class="metric-v">${rows.length}</div>
      <div class="metric-sub">${esc(L.kpiTotalSub(nOk, nTo, nInc, nErr))}</div>
    </div>
    <div class="metric-cell">
      <div class="metric-k">${esc(L.kpiHit)}</div>
      <div class="metric-v hit">${hitStr}</div>
      <div class="metric-sub">${esc(hitSub)}</div>
    </div>
    <div class="metric-cell">
      <div class="metric-k">${esc(L.kpiUngraded)}</div>
      <div class="metric-v same">${ungradedStr}</div>
      <div class="metric-sub">${esc(L.kpiUngradedSub(sameTasks, sig, valid.length))}</div>
    </div>
    <div class="metric-cell">
      <div class="metric-k">${esc(L.kpiCost)}</div>
      <div class="metric-v">$${totUsd.toFixed(2)}</div>
      <div class="metric-sub">${esc(L.kpiCostSub(fmtTok(totTok)))}</div>
    </div>
    <div class="metric-cell">
      <div class="metric-k">${esc(L.kpiTime)}</div>
      <div class="metric-v">${esc(fmtDur(avgDur, false))}</div>
      <div class="metric-sub">${esc(L.kpiTimeSub(fmtDur(medDur, true), valid.length))}</div>
    </div>
  `;
}

function renderFindings(rows) {
  const el = document.getElementById("elFindingsGrid");
  const valid = rows.filter(r => r.status === "ok" || r.status === "timeout");
  if (!valid.length) { el.innerHTML = `<div class="empty">${esc(t().empty)}</div>`; return; }

  const isZh = state.lang === "zh";
  const cards = [];

  // Compare methods only where a reference is available, otherwise report trigger rates.
  const refRows = valid.filter(r => r.has_gold_patch || r.gold_evaluated);
  const byMethod = new Map();
  for (const r of (refRows.length ? refRows : valid)) {
    if (!byMethod.has(r.method)) byMethod.set(r.method, { m: r.method, n: 0, hit: 0, same: 0, sig: 0, cost: 0 });
    const o = byMethod.get(r.method);
    o.n++;
    o.cost += r.cost_usd || 0;
    const vk = classifyVerdict(r).key;
    if (vk === "hit") o.hit++;
    if (vk === "same") o.same++;
    if ((r.buggy_signal_count || 0) > 0) o.sig++;
  }
  const mList = [...byMethod.values()];
  if (refRows.length && mList.length) {
    mList.sort((a, b) => (b.hit / b.n) - (a.hit / a.n));
    const best = mList[0];
    cards.push({
      cls: "",
      tag: isZh ? "发现 1 · 版本对照" : "Finding 1 · Reference comparisons",
      head: `${methodLabel(best.m)} · F2P / Δ ${best.hit}/${best.n} (${(best.hit / best.n * 100).toFixed(1)}%)`,
      body: isZh ? "差异需与原评测失败原因逐项核对。" : "Check each difference against the benchmark failure cause."
    });
  } else if (mList.length) {
    mList.sort((a, b) => (b.sig / b.n) - (a.sig / a.n));
    const best = mList[0];
    cards.push({
      cls: "accent-alert",
      tag: isZh ? "发现 1 · 待测补丁触发率" : "Finding 1 · Trigger Rate",
      head: isZh
        ? `${methodLabel(best.m)} 触发率最高（${(best.sig / best.n * 100).toFixed(1)}%）`
        : `${methodLabel(best.m)} triggers most alerts (${(best.sig / best.n * 100).toFixed(1)}%)`,
      body: isZh
        ? `在当前无标准修复切片中共触发 <strong>${best.sig}/${best.n}</strong> 题失败信号，建议结合人工抽检或官方测试进一步核验真伪。`
        : `Triggered failures on <strong>${best.sig}/${best.n}</strong> tasks in this unverified benchmark slice.`
    });
  }

  // Finding 2: Complementarity & Unique catches across methods
  if (refRows.length) {
    const taskHits = new Map();
    const allTasks = new Set();
    for (const r of refRows) {
      allTasks.add(r.id);
      if (classifyVerdict(r).key === "hit") {
        if (!taskHits.has(r.id)) taskHits.set(r.id, new Set());
        taskHits.get(r.id).add(r.method);
      }
    }
    const unionCount = taskHits.size;
    const uniqueCount = [...taskHits.values()].filter(s => s.size === 1).length;
    const bestSingle = Math.max(0, ...mList.map(m => m.hit));
    const gain = unionCount - bestSingle;
    cards.push({
      cls: "accent-alert",
      tag: isZh ? "发现 2 · 方法互补性" : "Finding 2 · Complementarity",
      head: isZh
        ? `多方法联合观察到差异 ${unionCount}/${allTasks.size} 题，${uniqueCount} 题仅一种方法观察到差异`
        : `Contrasts in ${unionCount}/${allTasks.size} tasks, ${uniqueCount} unique to one method`,
      body: isZh
        ? `比单一方法最多观察到差异的任务数多 ${gain} 题。`
        : `${gain} additional tasks compared with the largest single-method count.`
    });
  }

  // Finding 3: Contrast rate by model
  if (refRows.length) {
    const byMod = new Map();
    for (const r of refRows) {
      if (!byMod.has(r.model)) byMod.set(r.model, { tasks: new Set(), hits: new Set() });
      byMod.get(r.model).tasks.add(r.id);
      if (classifyVerdict(r).key === "hit") byMod.get(r.model).hits.add(r.id);
    }
    if (byMod.size >= 2) {
      cards.push({
        cls: "accent-same",
        tag: isZh ? "发现 3 · 模型差异" : "Finding 3 · Contrasts by model",
        head: isZh ? "各模型交付中的 F2P / Δ" : "F2P / Δ by model",
        body: [...byMod].map(([model, counts]) => `${esc(model)} ${counts.hits.size}/${counts.tasks.size}`).join(" · ")
      });
    }
  }

  // Finding 4: Reasoning Tax & Speed Gap
  const byModPerf = new Map();
  for (const r of valid) {
    if (!byModPerf.has(r.model)) byModPerf.set(r.model, { n: 0, dur: 0, comp: 0, reas: 0, cost: 0 });
    const o = byModPerf.get(r.model);
    o.n++; o.dur += r.duration_s || 0; o.comp += r.completion_tokens || 0; o.reas += r.reasoning_tokens || 0; o.cost += r.cost_usd || 0;
  }
  const perfs = [...byModPerf.entries()].map(([m, o]) => ({
    m, avgMin: o.dur / o.n / 60, reasPct: o.comp ? (o.reas / o.comp * 100) : 0, avgCost: o.cost / o.n
  }));
  if (perfs.length >= 2) {
    perfs.sort((a, b) => a.avgMin - b.avgMin);
    const fast = perfs[0], slow = perfs[perfs.length - 1];
    const ratio = fast.avgMin > 0 ? (slow.avgMin / fast.avgMin).toFixed(1) : "—";
    cards.push({
      cls: "accent-time",
      tag: isZh ? "发现 4 · 推理税与耗时差距" : "Finding 4 · Reasoning Tax & Latency",
      head: isZh
        ? `${slow.m} 均耗时为 ${fast.m} 的 ${ratio}×（推理占输出 ${slow.reasPct.toFixed(0)}%）`
        : `${slow.m} runs ${ratio}× slower than ${fast.m} (${slow.reasPct.toFixed(0)}% reasoning tokens)`,
      body: isZh
        ? `<strong>${fast.m}</strong> 均耗时 <strong>${fast.avgMin.toFixed(1)} 分</strong>（均费 $${fast.avgCost.toFixed(3)}），而 <strong>${slow.m}</strong> 均耗时达 <strong>${slow.avgMin.toFixed(1)} 分</strong>，其中 <strong>${slow.reasPct.toFixed(1)}%</strong> 的输出消耗在隐藏思维链上。`
        : `<strong>${fast.m}</strong> averages <strong>${fast.avgMin.toFixed(1)}m</strong> ($${fast.avgCost.toFixed(3)}/task) vs. <strong>${slow.m}</strong> at <strong>${slow.avgMin.toFixed(1)}m</strong>, with <strong>${slow.reasPct.toFixed(1)}%</strong> of output spent on chain-of-thought.`
    });
  } else if (perfs.length === 1) {
    const p = perfs[0];
    cards.push({
      cls: "accent-time",
      tag: isZh ? "发现 · 推理开销结构" : "Finding · Reasoning Overhead",
      head: isZh ? `${p.m} 推理思考占全部输出 ${p.reasPct.toFixed(1)}%` : `${p.m} spends ${p.reasPct.toFixed(1)}% of output on reasoning`,
      body: isZh
        ? `单题平均耗时 <strong>${p.avgMin.toFixed(1)} 分钟</strong>，单题平均费用 <strong>$${p.avgCost.toFixed(4)}</strong>。`
        : `Mean runtime <strong>${p.avgMin.toFixed(1)}m</strong> and mean API cost <strong>$${p.avgCost.toFixed(4)}</strong> per valid run.`
    });
  }

  el.innerHTML = cards.map(c => `
    <div class="finding-card ${c.cls}">
      <div class="finding-tag">${esc(c.tag)}</div>
      <div class="finding-headline">${esc(c.head)}</div>
      <div class="finding-body">${c.body}</div>
    </div>
  `).join("");
}

function drawGroupedBarSvg(svgId, models, methods, getVal, opts) {
  const svg = document.getElementById(svgId);
  if (!models.length || !methods.length) { svg.innerHTML = ""; return; }
  const W = 560, H = 225, Lpad = 48, Rpad = 14, Tpad = 20, Bpad = 36;
  const pw = W - Lpad - Rpad, ph = H - Tpad - Bpad;

  const vals = [];
  for (const mod of models) {
    for (const met of methods) {
      const v = getVal(mod, met);
      if (v !== null && v !== undefined && Number.isFinite(v)) vals.push(v);
    }
  }
  const useLog = Boolean(opts.allowLog && state.f1Scale === "log");
  const posVals = vals.filter(v => v > 0);
  const minPos = posVals.length ? Math.min(...posVals) : 0.001;
  const maxVal = opts.fixedMax ? opts.fixedMax : Math.max(opts.minFloor || 0.01, ...(vals.length ? vals : [1])) * 1.18;
  const logMin = useLog ? Math.log10(minPos * 0.5) : 0;
  const logMax = useLog ? Math.log10(Math.max(maxVal, minPos * 10)) : 1;

  const yPos = v => {
    if (v === null || v === undefined || !Number.isFinite(v) || v <= 0) return Tpad + ph;
    if (useLog) {
      const frac = Math.max(0, Math.min(1, (Math.log10(v) - logMin) / Math.max(0.1, logMax - logMin)));
      return Tpad + ph - frac * ph;
    }
    return Tpad + ph - (Math.min(maxVal, v) / maxVal) * ph;
  };

  const parts = [];
  const ticks = 4;
  for (let i = 0; i <= ticks; i++) {
    const gy = Tpad + (ph * i) / ticks;
    let tv;
    if (useLog) {
      tv = Math.pow(10, logMax - ((logMax - logMin) * i) / ticks);
    } else {
      tv = (maxVal * (ticks - i)) / ticks;
    }
    parts.push(`<line x1="${Lpad}" y1="${gy.toFixed(1)}" x2="${W - Rpad}" y2="${gy.toFixed(1)}" stroke="#e1e7e4" stroke-dasharray="2,3"/>`);
    parts.push(`<text x="${Lpad - 6}" y="${(gy + 3.5).toFixed(1)}" text-anchor="end" font-size="9.5" fill="#586966">${esc(opts.fmtTick(tv))}</text>`);
  }
  parts.push(`<line x1="${Lpad}" y1="${Tpad}" x2="${Lpad}" y2="${H - Bpad}" stroke="#233330" stroke-width="1.1"/>`);
  parts.push(`<line x1="${Lpad}" y1="${H - Bpad}" x2="${W - Rpad}" y2="${H - Bpad}" stroke="#233330" stroke-width="1.1"/>`);

  const groupW = pw / models.length;
  const innerPad = Math.min(18, groupW * 0.14);
  const barGap = 4;
  const barW = Math.max(8, Math.min(34, (groupW - innerPad * 2 - barGap * (methods.length - 1)) / methods.length));
  const totalBarsW = barW * methods.length + barGap * (methods.length - 1);

  const barMeta = [];
  models.forEach((mod, mi) => {
    const gx0 = Lpad + mi * groupW + (groupW - totalBarsW) / 2;
    const gxMid = Lpad + (mi + 0.5) * groupW;
    parts.push(`<text x="${gxMid.toFixed(1)}" y="${H - 12}" text-anchor="middle" font-size="11" font-weight="600" fill="#1b2826">${esc(mod)}</text>`);
    methods.forEach((met, ki) => {
      const v = getVal(mod, met);
      const bx = gx0 + ki * (barW + barGap);
      const col = methodColor(met);
      if (v === null || v === undefined) {
        parts.push(`<text x="${(bx + barW / 2).toFixed(1)}" y="${H - Bpad - 4}" text-anchor="middle" font-size="9" fill="#9aa8a5">—</text>`);
        return;
      }
      const by = yPos(v);
      const bh = Math.max(v > 0 ? 2 : 0, (Tpad + ph) - by);
      const idx = barMeta.length;
      barMeta.push({ mod, met, v });
      parts.push(`<rect class="gb-bar" data-idx="${idx}" x="${bx.toFixed(1)}" y="${by.toFixed(1)}" width="${barW.toFixed(1)}" height="${bh.toFixed(1)}" fill="${col}" fill-opacity="0.88" style="cursor:pointer"/>`);
      const lbl = opts.fmtBar(v);
      parts.push(`<text x="${(bx + barW / 2).toFixed(1)}" y="${Math.max(Tpad - 4, by - 4).toFixed(1)}" text-anchor="middle" font-size="9" font-family="var(--mono)" fill="#1b2826">${esc(lbl)}</text>`);
    });
  });

  svg.innerHTML = parts.join("");
  svg.querySelectorAll("rect.gb-bar").forEach(el => {
    const m = barMeta[Number(el.dataset.idx)];
    el.addEventListener("mouseenter", e => {
      showTip(e, `<strong>${esc(methodLabel(m.met))}</strong> &middot; ${esc(m.mod)}<br/>${esc(opts.tipLabel)}：<b>${esc(opts.fmtTip(m.v))}</b>`);
    });
    el.addEventListener("mousemove", e => showTip(e, document.getElementById("elTooltip").innerHTML));
    el.addEventListener("mouseleave", hideTip);
  });
}

function renderSmallMultiples(rows) {
  const L = t();
  const valid = rows.filter(r => r.status === "ok" || r.status === "timeout");
  const models = sortModels([...new Set(valid.map(r => r.model))]);
  const methods = sortMethods([...new Set(valid.map(r => r.method))]);
  document.getElementById("fig1MethodLegend").innerHTML = methods.map(m =>
    `<span class="legend-item"><span class="sw" style="background:${methodColor(m)}"></span>${esc(methodLabel(m))}</span>`
  ).join("");

  const groups = aggregate(rows, false);
  const byMM = new Map(groups.map(g => [`${g.model}||${g.method}`, g]));
  const hasRef = groups.some(g => g.gold_eligible > 0);
  document.getElementById("f1aTitle").textContent = hasRef ? L.f1aTitle : L.f1aTitleAlert;
  document.getElementById("f1aMeta").textContent = L.f1aMeta;

  drawGroupedBarSvg("svgF1A", models, methods, (mod, met) => {
    const g = byMM.get(`${mod}||${met}`);
    if (!g || !g.n_valid) return null;
    if (hasRef) return g.gold_eligible ? g.contrast_rate * 100 : null;
    return (g.signal_tasks / g.n_valid) * 100;
  }, {
    fixedMax: 100, allowLog: false, tipLabel: hasRef ? L.tipGold : L.tipAlert,
    fmtTick: v => `${v.toFixed(0)}%`, fmtBar: v => `${v.toFixed(0)}%`, fmtTip: v => `${v.toFixed(1)}%`
  });

  drawGroupedBarSvg("svgF1B", models, methods, (mod, met) => {
    const g = byMM.get(`${mod}||${met}`);
    if (!g || g.ungraded_rate === null) return null;
    return g.ungraded_rate * 100;
  }, {
    fixedMax: 100, allowLog: false, tipLabel: L.tipUngraded,
    fmtTick: v => `${v.toFixed(0)}%`, fmtBar: v => `${v.toFixed(0)}%`, fmtTip: v => `${v.toFixed(1)}%`
  });

  drawGroupedBarSvg("svgF1C", models, methods, (mod, met) => {
    const g = byMM.get(`${mod}||${met}`);
    return g && g.n_valid ? g.avg_min : null;
  }, {
    minFloor: 1, allowLog: true, tipLabel: L.tipTime,
    fmtTick: v => v >= 10 ? `${v.toFixed(0)}m` : `${v.toFixed(1)}m`,
    fmtBar: v => v >= 10 ? `${v.toFixed(0)}m` : `${v.toFixed(1)}m`,
    fmtTip: v => fmtDur(v * 60, false)
  });

  drawGroupedBarSvg("svgF1D", models, methods, (mod, met) => {
    const g = byMM.get(`${mod}||${met}`);
    return g && g.n_valid ? g.avg_cost : null;
  }, {
    minFloor: 0.01, allowLog: true, tipLabel: L.tipCost,
    fmtTick: v => v >= 0.1 ? `$${v.toFixed(2)}` : `$${v.toFixed(3)}`,
    fmtBar: v => v >= 0.1 ? `$${v.toFixed(2)}` : `$${v.toFixed(3)}`,
    fmtTip: v => `$${v.toFixed(4)}`
  });
}

function renderBenchmarkFacets(rows) {
  const L = t();
  const wrap = document.getElementById("elBenchmarkFacets");
  const bms = [...new Set(rows.map(r => r.benchmark))].sort();
  if (!bms.length) { wrap.innerHTML = `<div class="empty">${esc(L.empty)}</div>`; return; }

  wrap.style.gridTemplateColumns = bms.length === 1 ? "1fr" : "1fr 1fr";
  wrap.innerHTML = bms.map(bm => {
    const bRows = rows.filter(r => r.benchmark === bm);
    const models = sortModels([...new Set(bRows.map(r => r.model))]);
    const hasRef = bRows.some(r => r.has_gold_patch || r.gold_evaluated);
    const subTag = hasRef
      ? (state.lang === "zh" ? "有参考版" : "With reference")
      : (state.lang === "zh" ? "无标准修复 · 触发信号与兼容性" : "Unverified Alerts & Compatibility");

    let inner = "";
    for (const mod of models) {
      const mRows = bRows.filter(r => r.model === mod);
      const methods = sortMethods([...new Set(mRows.map(r => r.method))]);
      const nTasks = new Set(mRows.map(r => r.slug)).size;
      inner += `<div class="bar-group-hdr">${esc(mod)} · ${nTasks} ${state.lang === "zh" ? "题" : "tasks"}</div>`;
      for (const met of methods) {
        const items = mRows.filter(r => r.method === met && r.status !== "api_error");
        const n = Math.max(1, items.length);
        const cHit = items.filter(x => classifyVerdict(x).key === "hit").length;
        const cSame = items.filter(x => classifyVerdict(x).key === "same").length;
        const cAlert = items.filter(x => classifyVerdict(x).key === "alert").length;
        const signals = items.filter(x => x.buggy_signal_count).length;
        const cTo = items.filter(x => classifyVerdict(x).key === "timeout").length;
        const cInc = items.filter(x => classifyVerdict(x).key === "incompat").length;
        const validN = items.filter(x => x.status === "ok" || x.status === "timeout").length;
        const rightLbl = hasRef
          ? `${cHit}/${validN} (${validN ? Math.round(cHit / validN * 100) : 0}%)`
          : `${signals}/${validN} (${validN ? Math.round(signals / validN * 100) : 0}%)`;
        inner += `
          <div class="bar-row">
            <div class="bar-lbl"><span style="color:${methodColor(met)}">&#9632;</span> ${esc(methodLabel(met))}</div>
            <div class="bar-track">
              ${cHit ? `<div class="bar-seg" style="width:${(cHit/n*100).toFixed(1)}%;background:var(--hit)">${cHit}</div>` : ""}
              ${cSame ? `<div class="bar-seg" style="width:${(cSame/n*100).toFixed(1)}%;background:var(--same)">${cSame}</div>` : ""}
              ${cAlert ? `<div class="bar-seg" style="width:${(cAlert/n*100).toFixed(1)}%;background:var(--alert)">${cAlert}</div>` : ""}
              ${cTo ? `<div class="bar-seg" style="width:${(cTo/n*100).toFixed(1)}%;background:var(--timeout)">${cTo}</div>` : ""}
              ${cInc ? `<div class="bar-seg" style="width:${(cInc/n*100).toFixed(1)}%;background:var(--incompat-ink)">${cInc}</div>` : ""}
            </div>
            <div class="bar-num">${esc(rightLbl)}</div>
          </div>
        `;
      }
    }
    return `
      <div class="sub-card">
        <div class="sub-head"><h3 class="sub-title">${esc(bmLabel(bm))}</h3><span class="sub-meta">${esc(subTag)}</span></div>
        <div class="bars">${inner}</div>
      </div>
    `;
  }).join("");
}

function renderScatter(rows) {
  const L = t();
  const groups = aggregate(rows, false).filter(g => g.n_valid > 0);
  const svg = document.getElementById("elScatterSvg");
  const legend = document.getElementById("elScatterLegend");
  const methods = sortMethods([...new Set(groups.map(g => g.method))]);
  legend.innerHTML = methods.map(m =>
    `<span class="legend-item"><span class="sw" style="background:${methodColor(m)};border-radius:50%"></span>${esc(methodLabel(m))}</span>`
  ).join("") + `<span class="legend-item"><span class="sw" style="border-top:2px dashed var(--hit);height:0;width:14px"></span>${esc(L.paretoLbl)}</span>`;
  if (!groups.length) { svg.innerHTML = ""; return; }

  const useRefY = groups.some(g => g.gold_eligible > 0);
  const pts = groups.map(g => ({
    ...g,
    x: Math.max(0.0005, state.xMode === "cost" ? g.avg_cost : g.avg_min),
    y: useRefY
      ? (g.gold_eligible ? g.contrast_rate * 100 : 0)
      : (g.n_valid ? (g.signal_tasks / g.n_valid) * 100 : 0)
  }));

  const useLog = state.xScale === "log";
  const minX = Math.min(...pts.map(p => p.x));
  const maxX = Math.max(0.01, ...pts.map(p => p.x)) * (useLog ? 1.5 : 1.14);
  const logMinX = Math.log10(minX * 0.65);
  const logMaxX = Math.log10(maxX);
  const maxY = Math.min(100, Math.max(20, ...pts.map(p => p.y)) * 1.18);

  const W = 600, H = 295, Lpad = 54, Rpad = 22, Tpad = 18, Bpad = 42;
  const pw = W - Lpad - Rpad, ph = H - Tpad - Bpad;
  const sx = x => useLog
    ? Lpad + ((Math.log10(x) - logMinX) / Math.max(0.2, logMaxX - logMinX)) * pw
    : Lpad + (x / maxX) * pw;
  const sy = y => Tpad + ph - (Math.min(maxY, y) / maxY) * ph;

  const parts = [];
  for (let i = 0; i <= 4; i++) {
    const gy = Tpad + (ph * i) / 4;
    const yv = (maxY * (4 - i)) / 4;
    parts.push(`<line x1="${Lpad}" y1="${gy}" x2="${W - Rpad}" y2="${gy}" stroke="#e3e8e5" stroke-dasharray="2,3"/>`);
    parts.push(`<text x="${Lpad - 8}" y="${gy + 4}" text-anchor="end" font-size="10" fill="#586966">${yv.toFixed(0)}%</text>`);
  }
  for (let i = 0; i <= 4; i++) {
    const gx = Lpad + (pw * i) / 4;
    const xv = useLog ? Math.pow(10, logMinX + ((logMaxX - logMinX) * i) / 4) : (maxX * i) / 4;
    const lbl = state.xMode === "cost" ? (xv >= 0.1 ? `$${xv.toFixed(2)}` : `$${xv.toFixed(3)}`) : `${xv >= 10 ? xv.toFixed(0) : xv.toFixed(1)}${L.unitMinShort}`;
    parts.push(`<line x1="${gx}" y1="${Tpad}" x2="${gx}" y2="${H - Bpad}" stroke="#eef2f0"/>`);
    parts.push(`<text x="${gx}" y="${H - Bpad + 15}" text-anchor="middle" font-size="10" fill="#586966">${esc(lbl)}</text>`);
  }
  parts.push(`<line x1="${Lpad}" y1="${Tpad}" x2="${Lpad}" y2="${H - Bpad}" stroke="#233330" stroke-width="1.2"/>`);
  parts.push(`<line x1="${Lpad}" y1="${H - Bpad}" x2="${W - Rpad}" y2="${H - Bpad}" stroke="#233330" stroke-width="1.2"/>`);
  parts.push(`<text x="${Lpad + pw / 2}" y="${H - 6}" text-anchor="middle" font-size="11" fill="#1b2826">${esc(state.xMode === "cost" ? L.xCostAxis : L.xTimeAxis)}</text>`);
  parts.push(`<text x="15" y="${Tpad + ph / 2}" text-anchor="middle" font-size="11" fill="#1b2826" transform="rotate(-90 15 ${Tpad + ph / 2})">${esc(useRefY ? L.yHitAxis : L.yAlertAxis)}</text>`);

  // Compute Pareto frontier (non-dominated: lower X, higher Y)
  const sortedForPareto = [...pts].sort((a, b) => a.x - b.x || b.y - a.y);
  const frontier = [];
  let bestY = -1;
  for (const p of sortedForPareto) {
    if (p.y > bestY) { frontier.push(p); bestY = p.y; }
  }
  if (frontier.length >= 2) {
    const d = frontier.map((p, i) => `${i === 0 ? "M" : "L"}${sx(p.x).toFixed(1)},${sy(p.y).toFixed(1)}`).join(" ");
    parts.push(`<path d="${d}" fill="none" stroke="var(--hit)" stroke-width="1.6" stroke-dasharray="4,3" opacity="0.75"/>`);
  }

  pts.forEach((p, idx) => {
    const cx = sx(p.x).toFixed(1);
    const cy = sy(p.y).toFixed(1);
    const rad = Math.max(5.5, Math.min(13, 4.5 + Math.sqrt(Math.max(1, p.avg_tok_k)) * 0.22)).toFixed(1);
    const col = methodColor(p.method);
    parts.push(`<circle class="pt" data-idx="${idx}" cx="${cx}" cy="${cy}" r="${rad}" fill="${col}" fill-opacity="0.84" stroke="#fff" stroke-width="1.5" style="cursor:pointer"/>`);
    parts.push(`<text x="${cx}" y="${(Number(cy) - Number(rad) - 3).toFixed(1)}" text-anchor="middle" font-size="9.5" fill="#1b2826">${esc(shortModel(p.model))}</text>`);
  });

  svg.innerHTML = parts.join("");
  svg.querySelectorAll("circle.pt").forEach(c => {
    const p = pts[Number(c.dataset.idx)];
    c.addEventListener("mouseenter", e => {
      showTip(e, `
        <strong>${esc(methodLabel(p.method))}</strong> &middot; ${esc(p.model)}<br/>
        ${esc(L.tipGold)}：<b>${p.gold_eligible ? `${p.contrast_tasks}/${p.gold_eligible} (${(p.contrast_rate*100).toFixed(1)}%)` : esc(L.na)}</b><br/>
        ${esc(L.tipUngraded)}：<b>${p.ungraded_rate !== null ? (p.ungraded_rate*100).toFixed(1) + "%" : "—"}</b> &middot; ${esc(L.tipSame)}：<b>${p.same_tasks}</b><br/>
        ${esc(L.tipTime)}：<b>${esc(fmtDur(p.avg_min * 60, false))}</b> &middot; ${esc(L.tipCost)}：<b>$${p.avg_cost.toFixed(4)}</b><br/>
        ${esc(L.tipTok)}：<b>${fmtTok(p.avg_tok_k * 1000)}</b>
      `);
    });
    c.addEventListener("mousemove", e => showTip(e, document.getElementById("elTooltip").innerHTML));
    c.addEventListener("mouseleave", hideTip);
  });
}

function renderComplementarity(rows) {
  const L = t();
  const barsEl = document.getElementById("elCompBars");
  const ovEl = document.getElementById("elOverlapWrap");
  const refValid = rows.filter(r => (r.status === "ok" || r.status === "timeout") && (r.has_gold_patch || r.gold_evaluated));
  if (!refValid.length) {
    barsEl.innerHTML = `<div class="empty">${esc(L.noRefComp)}</div>`;
    ovEl.innerHTML = "";
    return;
  }

  const methods = sortMethods([...new Set(refValid.map(r => r.method))]);
  const allTasks = new Set(refValid.map(r => r.id));
  const hitByMethod = new Map(methods.map(m => [m, new Set()]));
  const methodsByTask = new Map();
  for (const r of refValid) {
    if (classifyVerdict(r).key === "hit") {
      hitByMethod.get(r.method).add(r.id);
      if (!methodsByTask.has(r.id)) methodsByTask.set(r.id, new Set());
      methodsByTask.get(r.id).add(r.method);
    }
  }
  const unionSet = new Set(methodsByTask.keys());
  const maxN = Math.max(1, allTasks.size);

  let html = `
    <div class="bar-row" style="margin-bottom:4px;padding-bottom:6px;border-bottom:1px dashed var(--rule);">
      <div class="bar-lbl" style="font-weight:700;color:var(--hit)">${esc(L.compUnion)}</div>
      <div class="bar-track">
        <div class="bar-seg" style="width:${(unionSet.size/maxN*100).toFixed(1)}%;background:var(--rule-strong)">${unionSet.size}</div>
      </div>
      <div class="bar-num" style="font-weight:700">${unionSet.size}/${allTasks.size} (${(unionSet.size/maxN*100).toFixed(0)}%)</div>
    </div>
  `;
  for (const m of methods) {
    const s = hitByMethod.get(m);
    let uniq = 0, shared = 0;
    for (const tid of s) {
      if (methodsByTask.get(tid).size === 1) uniq++;
      else shared++;
    }
    html += `
      <div class="bar-row">
        <div class="bar-lbl"><span style="color:${methodColor(m)}">&#9632;</span> ${esc(methodLabel(m))}</div>
        <div class="bar-track">
          ${uniq ? `<div class="bar-seg" style="width:${(uniq/maxN*100).toFixed(1)}%;background:var(--hit)">${uniq}</div>` : ""}
          ${shared ? `<div class="bar-seg" style="width:${(shared/maxN*100).toFixed(1)}%;background:#7fb3a8">${shared}</div>` : ""}
        </div>
        <div class="bar-num">${s.size} (${uniq} ${state.lang === "zh" ? "独占" : "uniq"})</div>
      </div>
    `;
  }
  barsEl.innerHTML = html;

  // Pairwise overlap matrix (only methods with >=1 hit or all if <=5)
  let tbl = `<div class="overlap-title">${esc(L.overlapTitle)}</div><table class="overlap-tbl"><thead><tr><th></th>`;
  for (const m of methods) tbl += `<th>${esc(methodLabel(m))}</th>`;
  tbl += `</tr></thead><tbody>`;
  for (const m1 of methods) {
    tbl += `<tr><td class="row-lbl">${esc(methodLabel(m1))}</td>`;
    const s1 = hitByMethod.get(m1);
    for (const m2 of methods) {
      const s2 = hitByMethod.get(m2);
      const inter = [...s1].filter(x => s2.has(x)).length;
      const uni = new Set([...s1, ...s2]).size;
      const jac = uni ? Math.round((inter / uni) * 100) : 0;
      const bg = m1 === m2 ? "var(--subtle)" : (inter > 0 ? `rgba(23,102,94,${Math.min(0.32, 0.08 + jac / 300).toFixed(2)})` : "transparent");
      tbl += `<td style="background:${bg}">${m1 === m2 ? `<strong>${s1.size}</strong>` : `${inter} <span style="color:var(--muted);font-size:10px">(${jac}%)</span>`}</td>`;
    }
    tbl += `</tr>`;
  }
  tbl += `</tbody></table>`;
  ovEl.innerHTML = tbl;
}

function renderTokenBars(rows) {
  const L = t();
  const groups = aggregate(rows, false).filter(g => g.n_valid > 0).sort((a, b) => b.avg_tok_k - a.avg_tok_k);
  const el = document.getElementById("elTokenBars");
  if (!groups.length) { el.innerHTML = `<div class="empty">${esc(L.empty)}</div>`; return; }
  const maxTok = Math.max(1, ...groups.map(g => g.avg_prompt + g.avg_comp));

  el.innerHTML = groups.map(g => {
    const uncP = Math.max(0, g.avg_prompt - g.avg_cached);
    const cacP = Math.max(0, g.avg_cached);
    const visC = Math.max(0, g.avg_comp - g.avg_reas);
    const reaC = Math.max(0, g.avg_reas);
    const w = v => ((v / maxTok) * 100).toFixed(2);
    const rPct = (g.reas_ratio * 100).toFixed(0);
    return `
      <div class="bar-row">
        <div class="bar-lbl">${esc(methodLabel(g.method))}<small>${esc(g.model)}</small></div>
        <div class="bar-track">
          <div class="bar-seg" style="width:${w(uncP)}%;background:#356484"></div>
          <div class="bar-seg" style="width:${w(cacP)}%;background:#9ebbd0"></div>
          <div class="bar-seg" style="width:${w(visC)}%;background:#6b4c8a"></div>
          <div class="bar-seg" style="width:${w(reaC)}%;background:#a65e4c"></div>
        </div>
        <div class="bar-num">${fmtTok(g.avg_prompt + g.avg_comp)} · <span style="color:#a65e4c">${rPct}%</span></div>
      </div>
    `;
  }).join("");
}

function renderWhiskers(rows) {
  const L = t();
  const svg = document.getElementById("elWhiskerSvg");
  const groups = aggregate(rows, false).filter(g => g.n_valid > 0).sort((a, b) => b.med_min - a.med_min);
  if (!groups.length) { svg.innerHTML = ""; return; }

  const rowH = 26, Tpad = 14, Bpad = 30, Lpad = 158, Rpad = 92;
  const W = 600, H = Math.max(180, Tpad + Bpad + groups.length * rowH);
  svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
  const pw = W - Lpad - Rpad;
  const maxMin = Math.max(5, ...groups.map(g => g.max_min)) * 1.06;
  const sx = v => Lpad + (Math.min(maxMin, v) / maxMin) * pw;

  const parts = [];
  for (let i = 0; i <= 4; i++) {
    const xv = (maxMin * i) / 4;
    const gx = sx(xv);
    parts.push(`<line x1="${gx.toFixed(1)}" y1="${Tpad}" x2="${gx.toFixed(1)}" y2="${H - Bpad}" stroke="#e6ece9" stroke-dasharray="2,3"/>`);
    parts.push(`<text x="${gx.toFixed(1)}" y="${H - 10}" text-anchor="middle" font-size="9.5" fill="#586966">${xv.toFixed(0)}${esc(L.unitMinShort)}</text>`);
  }
  parts.push(`<line x1="${Lpad}" y1="${Tpad}" x2="${Lpad}" y2="${H - Bpad}" stroke="#233330" stroke-width="1"/>`);

  groups.forEach((g, i) => {
    const cy = Tpad + i * rowH + rowH / 2;
    const col = methodColor(g.method);
    const xMin = sx(g.min_min), x10 = sx(g.p10_min), xMed = sx(g.med_min), x90 = sx(g.p90_min), xMax = sx(g.max_min);
    parts.push(`<text x="${Lpad - 8}" y="${(cy - 1).toFixed(1)}" text-anchor="end" font-size="10.5" fill="#1b2826">${esc(methodLabel(g.method))}</text>`);
    parts.push(`<text x="${Lpad - 8}" y="${(cy + 9.5).toFixed(1)}" text-anchor="end" font-size="9" font-family="var(--mono)" fill="#6b7976">${esc(shortModel(g.model))}</text>`);
    // Min to Max hairline
    parts.push(`<line x1="${xMin.toFixed(1)}" y1="${cy.toFixed(1)}" x2="${xMax.toFixed(1)}" y2="${cy.toFixed(1)}" stroke="#b8c4c0" stroke-width="1.4"/>`);
    // Max cap
    parts.push(`<line x1="${xMax.toFixed(1)}" y1="${(cy - 4).toFixed(1)}" x2="${xMax.toFixed(1)}" y2="${(cy + 4).toFixed(1)}" stroke="var(--same)" stroke-width="1.6"/>`);
    // P10 to P90 band
    parts.push(`<line x1="${x10.toFixed(1)}" y1="${cy.toFixed(1)}" x2="${Math.max(x10 + 2, x90).toFixed(1)}" y2="${cy.toFixed(1)}" stroke="${col}" stroke-width="5.5" stroke-linecap="round" opacity="0.72"/>`);
    // Median dot
    parts.push(`<circle cx="${xMed.toFixed(1)}" cy="${cy.toFixed(1)}" r="3.8" fill="var(--ink)" stroke="#fff" stroke-width="1"/>`);
    // Right text: med + tok/s
    parts.push(`<text x="${W - Rpad + 8}" y="${(cy + 3.5).toFixed(1)}" font-size="9.5" font-family="var(--mono)" fill="#1b2826">${g.med_min.toFixed(1)}m · ${g.tps.toFixed(0)}t/s</text>`);
  });

  svg.innerHTML = parts.join("");
}

function renderMatrix(rows) {
  const L = t();
  const wrap = document.getElementById("elMatrixWrap");
  if (!rows.length) { wrap.innerHTML = `<div class="empty">${esc(L.empty)}</div>`; return; }
  const methods = sortMethods([...new Set(rows.map(r => r.method))]);
  const taskMap = new Map();
  for (const r of rows) {
    if (!taskMap.has(r.id)) taskMap.set(r.id, { id: r.id, benchmark: r.benchmark, model: r.model, slug: r.slug, language: r.language, byMethod: {} });
    taskMap.get(r.id).byMethod[r.method] = r;
  }
  let tasks = [...taskMap.values()].sort((a, b) =>
    a.benchmark.localeCompare(b.benchmark) || a.model.localeCompare(b.model) || a.slug.localeCompare(b.slug)
  );

  if (state.matrixFilter !== "all") {
    tasks = tasks.filter(tk => {
      const vals = Object.values(tk.byMethod);
      const hits = vals.filter(r => classifyVerdict(r).key === "hit").length;
      const sameCount = vals.filter(r => r.n_both_failed || r.n_unchanged).length;
      if (state.matrixFilter === "hit") return hits > 0;
      if (state.matrixFilter === "unique") return hits === 1;
      if (state.matrixFilter === "same") return sameCount > 0;
      return true;
    });
  }
  if (!tasks.length) { wrap.innerHTML = `<div class="empty">${esc(L.empty)}</div>`; return; }

  let html = `<table class="matrix"><thead><tr><th>${esc(L.matrixTaskCol)} (${tasks.length})</th>`;
  for (const m of methods) html += `<th style="text-align:center">${esc(methodLabel(m))}</th>`;
  html += `</tr></thead><tbody>`;

  for (const tk of tasks) {
    html += `<tr><td class="task-col"><div class="task-name">${esc(tk.slug)}</div><div class="task-sub">${esc(bmLabel(tk.benchmark))} &middot; ${esc(tk.model)} &middot; ${esc(langLabel(tk.language))}</div></td>`;
    for (const m of methods) {
      const r = tk.byMethod[m];
      if (!r) { html += `<td style="text-align:center;color:var(--faint)">&mdash;</td>`; continue; }
      const v = classifyVerdict(r);
      const lbl = L.verdictLabels[v.key];
      const durStr = fmtDur(r.duration_s, true);
      const sub = (v.key === "incompat" || v.key === "err")
        ? durStr
        : (v.key === "hit" ? L.chipContrast(r.n_fail_to_pass + r.n_diverged, durStr)
           : (r.buggy_signal_count ? L.chipAlert(r.buggy_signal_count, durStr) : durStr));
      html += `<td style="text-align:center"><span class="cell-chip ${v.cls}" data-key="${esc(r.id)}||${esc(r.method)}">${esc(lbl)}<small>${esc(sub)}</small></span></td>`;
    }
    html += `</tr>`;
  }
  html += `</tbody></table>`;
  wrap.innerHTML = html;

  const lookup = new Map(rows.map(r => [`${r.id}||${r.method}`, r]));
  wrap.querySelectorAll(".cell-chip").forEach(chip => {
    chip.addEventListener("click", () => {
      const r = lookup.get(chip.dataset.key);
      if (r) openDrawer(r);
    });
  });
}

function renderSummaryTable(rows) {
  const summary = aggregate(rows, true);
  summary.sort((a, b) => {
    const va = a[state.sortCol], vb = b[state.sortCol];
    const na = va === null || va === undefined ? -1 : va;
    const nb = vb === null || vb === undefined ? -1 : vb;
    const cmp = typeof na === "number" && typeof nb === "number" ? na - nb : String(na).localeCompare(String(nb));
    return state.sortAsc ? cmp : -cmp;
  });
  const tbody = document.querySelector("#elSummaryTable tbody");
  tbody.innerHTML = summary.map(s => {
    const hitCell = s.gold_eligible
      ? `<strong>${s.contrast_tasks}/${s.gold_eligible}</strong> (${(s.contrast_rate * 100).toFixed(0)}%)`
      : "&mdash;";
    const ungradedCell = s.ungraded_rate !== null ? `${(s.ungraded_rate * 100).toFixed(0)}%` : "&mdash;";
    const cpbCell = s.cost_per_contrast !== null ? `$${s.cost_per_contrast.toFixed(2)}` : "&mdash;";
    const sameCell = s.gold_eligible ? String(s.same_tasks) : "&mdash;";
    return `
      <tr>
        <td>${esc(bmLabel(s.benchmark))}</td>
        <td class="mono">${esc(s.model)}</td>
        <td style="font-weight:600;color:${methodColor(s.method)}">${esc(methodLabel(s.method))}</td>
        <td class="num">${s.n_valid}/${s.n_total}</td>
        <td class="num">${esc(fmtDur(s.avg_min * 60, true))}</td>
        <td class="num">${s.avg_tok_k.toFixed(1)}k</td>
        <td class="num">$${s.total_cost.toFixed(2)}</td>
        <td class="num">${s.signal_tasks}/${s.n_valid}</td>
        <td class="num">${hitCell}</td>
        <td class="num">${ungradedCell}</td>
        <td class="num">${cpbCell}</td>
        <td class="num">${sameCell}</td>
      </tr>
    `;
  }).join("");
}

function renderRunsTable(rows) {
  const L = t();
  const tbody = document.querySelector("#elRunsTable tbody");
  tbody.innerHTML = rows.map((r, i) => {
    const v = classifyVerdict(r);
    const refStr = r.gold_evaluated || r.n_ungraded
      ? [r.n_fail_to_pass, r.n_both_failed, r.n_diverged, r.n_unchanged, r.n_ungraded].join(" / ")
      : "&mdash;";
    return `
      <tr data-ridx="${i}">
        <td>${esc(bmLabel(r.benchmark))}</td>
        <td class="mono">${esc(r.model)}</td>
        <td>${esc(methodLabel(r.method))}</td>
        <td class="mono">${esc(r.slug)}</td>
        <td><span class="pill-sm ${v.cls}">${esc(L.verdictLabels[v.key])}</span></td>
        <td class="num">${esc(fmtDur(r.duration_s, true))}</td>
        <td class="num">${fmtTok(r.total_tokens)}</td>
        <td class="num">$${(r.cost_usd || 0).toFixed(4)}</td>
        <td class="num">${r.buggy_signal_count || 0}</td>
        <td class="num">${refStr}</td>
      </tr>
    `;
  }).join("");
  tbody.querySelectorAll("tr").forEach(tr => {
    tr.addEventListener("click", () => openDrawer(rows[Number(tr.dataset.ridx)]));
  });
}

function openDrawer(r) {
  const L = t();
  const v = classifyVerdict(r);
  document.getElementById("elDrawerTitle").textContent = `${methodLabel(r.method)} — ${r.slug}`;
  document.getElementById("elDrawerSub").textContent = `${bmLabel(r.benchmark)} · ${r.model} · ${langLabel(r.language)}`;
  const refText = r.gold_evaluated || r.n_ungraded
    ? L.refDetail(r)
    : (r.has_gold_patch ? L.refEligibleZero : L.refNone);
  const kvs = [
    [L.drawerKv.verdict, L.verdictLabels[v.key]],
    [L.drawerKv.status, L.statusLabels[r.status] || r.status],
    [L.drawerKv.dur, fmtDur(r.duration_s, false)],
    [L.drawerKv.cost, "$" + (r.cost_usd || 0).toFixed(6)],
    [L.drawerKv.calls, String(r.calls || 0) + L.unitCalls],
    [L.drawerKv.inTok, `${fmtTok(r.prompt_tokens)} / ${fmtTok(r.cached_tokens)}`],
    [L.drawerKv.outTok, `${fmtTok(r.completion_tokens)} / ${fmtTok(r.reasoning_tokens)}`],
    [L.drawerKv.buggySig, `${r.buggy_signal_count || 0} / ${r.buggy_passed_count || 0}`],
    [L.drawerKv.refCheck, refText],
    [L.drawerKv.bytes, fmtBytes(r.generated_artifact_bytes || 0)],
    [L.drawerKv.outDir, r.artifact_dir || "—"]
  ];
  document.getElementById("elDrawerKv").innerHTML = kvs.map(([k, val]) =>
    `<div class="kv"><label>${esc(k)}</label><div>${esc(val)}</div></div>`
  ).join("");
  const diag = document.getElementById("elDrawerDiag");
  if (r.reason) {
    diag.style.display = "block";
    diag.textContent = L.drawerDiagPrefix + localizeReason(r.reason);
  } else {
    diag.style.display = "none";
  }
  document.getElementById("elDrawerJson").textContent = JSON.stringify(r, null, 2);
  document.getElementById("elDrawerBg").classList.add("open");
}

function render() {
  const rows = filteredRows();
  document.getElementById("elFilterCount").textContent = t().showing(rows.length, RAW_ROWS.length);
  renderMetrics(rows);
  renderFindings(rows);
  renderSmallMultiples(rows);
  renderBenchmarkFacets(rows);
  renderScatter(rows);
  renderComplementarity(rows);
  renderTokenBars(rows);
  renderWhiskers(rows);
  renderMatrix(rows);
  renderSummaryTable(rows);
  renderRunsTable(rows);
}

function bindToggleGroup(containerId, attr, onChange) {
  const box = document.getElementById(containerId);
  box.querySelectorAll("button").forEach(btn => {
    btn.addEventListener("click", () => {
      box.querySelectorAll("button").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      onChange(btn.dataset[attr]);
      render();
    });
  });
}

function bindEvents() {
  document.getElementById("btnLangZh").addEventListener("click", () => { state.lang = "zh"; syncStaticChrome(); render(); });
  document.getElementById("btnLangEn").addEventListener("click", () => { state.lang = "en"; syncStaticChrome(); render(); });
  document.getElementById("fBenchmark").addEventListener("change", e => { state.benchmark = e.target.value; render(); });
  document.getElementById("fModel").addEventListener("change", e => { state.model = e.target.value; render(); });
  document.getElementById("fMethod").addEventListener("change", e => { state.method = e.target.value; render(); });
  document.getElementById("fStatus").addEventListener("change", e => { state.status = e.target.value; render(); });
  document.getElementById("fSearch").addEventListener("input", e => { state.search = e.target.value.trim().toLowerCase(); render(); });
  document.getElementById("btnReset").addEventListener("click", () => {
    state.benchmark = state.model = state.method = state.status = "ALL";
    state.search = "";
    document.getElementById("fSearch").value = "";
    syncStaticChrome();
    render();
  });

  bindToggleGroup("togFig1Scale", "scale", v => { state.f1Scale = v; });
  bindToggleGroup("togXMode", "xmode", v => { state.xMode = v; });
  bindToggleGroup("togXScale", "xscale", v => { state.xScale = v; });
  bindToggleGroup("togMatrixFilter", "mfilter", v => { state.matrixFilter = v; });

  const bg = document.getElementById("elDrawerBg");
  document.getElementById("elDrawerClose").addEventListener("click", () => bg.classList.remove("open"));
  bg.addEventListener("click", e => { if (e.target === bg) bg.classList.remove("open"); });
  document.addEventListener("keydown", e => { if (e.key === "Escape") bg.classList.remove("open"); });
}

bindEvents();
syncStaticChrome();
render();
</script>
</body>
</html>
"""


def write_html_report(
    rows: list[dict[str, Any]],
    path: Path,
    *,
    lang: str = "en",
    title_en: str = "Post-Patch Combinatorial Testing Evaluation Report",
    title_zh: str = "补丁组合缺陷检测评测报告",
) -> None:
    """Write a standalone, minimalist academic HTML report (`lang` = 'en' or 'zh'; includes live toggle)."""
    if lang not in ("en", "zh"):
        raise ValueError(f"Unsupported report language: {lang!r} (expected 'en' or 'zh')")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    page_title = title_zh if lang == "zh" else title_en
    html = (
        _HTML_TEMPLATE
        .replace("__HTML_LANG__", "zh-CN" if lang == "zh" else "en")
        .replace("__PAGE_TITLE__", page_title)
        .replace("__ROWS_JSON__", _safe_json_for_script(rows))
        .replace("__INITIAL_LANG__", json.dumps(lang))
        .replace("__CUSTOM_TITLE__", _safe_json_for_script({"en": title_en, "zh": title_zh}))
        .replace("__GENERATED_AT__", json.dumps(now))
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(html, encoding="utf-8")
    os.replace(tmp, path)
