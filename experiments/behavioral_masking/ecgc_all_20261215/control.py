"""Use the same semantic setting as the transfer run on the 17 archived inputs."""

import argparse
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from eviweave import llm
from eviweave.artifacts import read_json, write_json
from experiments.behavioral_masking.construct_default_20261213.xmcp import XmcpGate
from experiments.behavioral_masking.ecgc_20261215.transcript import ACCEPTANCE, bind

ROOT = Path("results/behavioral_masking")
PANEL = ROOT / "20261215_ecgc_panel_r10"
QUERIES = ROOT / "20261215_ecgc_semantic_r03"
PRIOR = ROOT / "20261215_distinctions_xmcp_r01/requests.json"


def run(sid):
    msgs = read_json(QUERIES / sid / "request.json")["messages"]
    assert msgs[0]["content"] == ACCEPTANCE
    directory = out / sid
    marker = llm.request_window.set(gate.request)
    try:
        result = llm.complete(
            ACCEPTANCE,
            msgs[1]["content"],
            directory,
            root=Path.cwd(),
            model=llm.MODEL,
            reasoning_effort="none",
        )
    except httpx.HTTPStatusError as exc:
        return sid, str(exc.response.status_code)
    except ValueError as exc:
        if not (directory / "response.json").exists():
            raise
        return sid, str(exc)[:125]
    finally:
        llm.request_window.reset(marker)
    if not isinstance(result, dict) or not isinstance(result.get("selected"), list):
        return sid, "invalid_schema"
    draft = bind(read_json(PANEL / sid / "workspace.json"), result)
    write_json(directory / "choices.json", draft)
    return sid, "ok"


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    out = p.parse_args().out
    out.mkdir()
    gate = XmcpGate(maximum=5, initial=4, interval=2, now=time.monotonic)
    with ThreadPoolExecutor(5) as pool:
        status = dict(pool.map(run, read_json(PRIOR)))
    write_json(out / "receipt.json", status)
    write_json(
        out / "sources.json",
        {sid: str(out) for sid, code in status.items() if code == "ok"},
    )
