"""Schedule one continuous Construct job per delivery, sharing the existing caps."""

import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from pathlib import Path

import httpx

from eviweave import (
    anchored_transfer,
    contrast_table,
    linked_trace,
    llm,
    observed_transfer,
    static_variations,
    validation_use,
    witness,
)
from eviweave.artifacts import read_json, write_json
from eviweave.transfer import malformed_uses
from experiments.behavioral_masking.construct_budget_20261212.plan import CASES
from experiments.behavioral_masking.construct_links_20261213 import pilot
from experiments.behavioral_masking.construct_projection_20261212.disclosure import (
    redact,
)
from experiments.behavioral_masking.construct_projection_20261212.run import send
from experiments.behavioral_masking.construct_transfer_20261212.plan import (
    paired_inputs,
)
from research.v6_host_graft_20261206.case_inputs import ROOT
from research.v6_host_graft_20261206.exp_runtime import run_in_slot


class Trial:
    """Time starts at dispatch, before inventory or any LLM work for this case."""

    def __init__(
        self,
        started,
        out,
        checks,
        *,
        method,
        model=llm.MODEL,
        reuse_views=None,
        combinations=None,
    ):
        self.started = started
        self.out = out
        self.checks = checks
        self.method = method
        self.grounded = method in {
            "grounded",
            "grounded_minimal",
            "grounded_reuse",
            "grounded_suite",
            "grounded_challenge",
            "grounded_transfer",
        }
        self.cross = self.grounded or method in {"cross_a", "cross_b", "cross_c"}
        self.contrasts = method in {"contrast", "interleave"}
        self.linked = method not in {"witness", "anchored", "observed", "live"}
        self.planner = {
            "anchored": anchored_transfer,
            "observed": observed_transfer,
            "live": observed_transfer,
        }.get(method, witness)
        self.limits = (
            {"plan": 54, "llm": 64, "docker": 16, "cases": 22}
            if method == "anchored"
            else {"plan": 20, "llm": 24, "docker": 16, "cases": 6}
        )
        if self.cross or method in {"observed", "live"}:
            self.limits = {"plan": 64, "llm": 64, "docker": 16, "cases": 37}
        if self.cross:
            if not self.grounded:
                self.limits = {"plan": 32, "llm": 32, "docker": 8, "cases": 37}
            stages = []
        elif self.contrasts:
            stages = list(contrast_table.VIEWS)
        elif self.linked:
            stages = ["trace"]
        else:
            stages = ["trace", "factors", "decisions"]
        if method != "interleave":
            stages.append("design")
        if method == "grounded_challenge":
            stages.append("challenge")
        self.meta = {
            "model": model,
            "arm": "real",
            "method": method,
            "stages": stages,
            "cases": CASES,
            "checks": str(checks),
            "workers": self.limits["plan"],
            "limits": self.limits,
            "failures": {},
        }
        if self.contrasts or method in {"observed", "live", "grounded_challenge"}:
            self.meta["rejected_views"] = {}
        if self.contrasts:
            self.meta["grouped_inputs"] = True
        self.combinations = combinations
        if combinations is not None:
            self.meta["combinations"] = str(combinations.resolve())
        self.reuse_views = reuse_views
        if reuse_views:
            if method != "interleave" or not (reuse_views / "freeze.txt").is_file():
                raise ValueError("interleave requires a frozen source to reuse views")
            source = read_json(reuse_views / "plan/plan.json")
            if source["method"] != "contrast":
                raise ValueError("only contrast discovery can be reused")
            self.meta["reused_from"] = str(reuse_views)
            self.meta["rejected_views"] = source["rejected_views"]
        self.xmcp = model == llm.XMCP_FLASH
        if self.xmcp:
            from experiments.behavioral_masking.construct_default_20261213 import xmcp

            llm._resolve_endpoint_and_key(ROOT, model)
            maximum = int(os.environ.get("EVIWEAVE_XMCP_MAX_INFLIGHT", "8"))
            initial = int(
                os.environ.get("EVIWEAVE_XMCP_INITIAL_INFLIGHT", min(4, maximum))
            )
            interval = float(os.environ.get("EVIWEAVE_XMCP_INTERVAL", "1"))
            self.llm = xmcp.XmcpGate(
                maximum, self.now, initial=initial, interval=interval
            )
            self.limits["llm"] = maximum
            self.meta["xmcp"] = {"initial": initial, "interval": interval}
        else:
            self.llm = threading.Semaphore(self.limits["llm"])
        self.docker = threading.Semaphore(self.limits["docker"])
        self.windows = {"plan": [], "gen": [], "docker": []}
        self.times = {}
        out.mkdir(parents=True)
        write_json(out / "plan.json", self.meta)
        modules = [witness, llm]
        if self.xmcp:
            modules.append(xmcp)
        if self.cross:
            from eviweave import context_material, cross_context
            from experiments.behavioral_masking.construct_cross_20261213 import inputs

            modules.extend([cross_context, context_material, observed_transfer, inputs])
            if self.grounded:
                from eviweave import grounded, grounded_uses

                modules.extend(
                    [grounded, grounded_uses, anchored_transfer, static_variations]
                )
                if method == "grounded_suite":
                    from eviweave import observation_table, trajectory_suite

                    modules.extend([observation_table, trajectory_suite])
                if combinations is not None:
                    from eviweave import operation_contexts

                    modules.append(operation_contexts)
                    if method in {"grounded_reuse", "grounded_suite"}:
                        from eviweave import usage_closure, usage_variants

                        modules.extend([usage_closure, usage_variants])
        if method in {"observed", "live"}:
            modules.extend([observed_transfer, linked_trace, validation_use])
        if method in {"anchored", "observed", "live"}:
            modules.extend([anchored_transfer, static_variations, pilot])
        if self.linked:
            modules.extend([linked_trace, validation_use, pilot])
        if self.contrasts:
            modules.extend([contrast_table, static_variations])
        for path in (Path(__file__), *(Path(m.__file__) for m in modules)):
            shutil.copyfile(path, out / path.name)

    def now(self):
        return time.monotonic() - self.started

    @contextmanager
    def window(self, kind, record=None):
        gate = self.docker if kind == "docker" else self.llm
        with gate.request(record) if record is not None else gate as admitted:
            start = admitted if record is not None else self.now()
            try:
                yield
            finally:
                self.windows[kind].append([start, self.now()])

    def timed(self, kind, call, *args, **kwargs):
        if self.xmcp and kind != "docker":
            token = llm.request_window.set(partial(self.window, kind))
            try:
                return call(*args, **kwargs)
            finally:
                llm.request_window.reset(token)
        with self.window(kind):
            return call(*args, **kwargs)

    def chat(self, messages, tools, directory, tag):
        return self.timed(
            "gen", send, messages, tools, directory, tag, model=self.meta["model"]
        )

    def execute(self, slot, code, dest):
        return self.timed("docker", run_in_slot, slot, "delivered", code, dest, None)

    def ask(self, dst, stage, prompt):
        system, message = prompt
        folder = dst / stage
        try:
            answer = self.timed(
                "plan",
                llm.complete,
                system,
                redact(message),
                folder,
                root=ROOT,
                model=self.meta["model"],
                timeout=540,
            )
        except httpx.HTTPError as exc:
            return None, f"{type(exc).__name__} {str(exc)[:160]}"
        except ValueError as exc:
            if not (folder / "response.json").exists():
                raise
            return None, str(exc)[:200]
        if self.contrasts and stage != "design":
            return answer, contrast_table.malformed(answer)
        if stage == "trace":
            return answer, malformed_uses(answer)
        field = "gates" if stage == "decisions" else "selected"
        if not isinstance(answer.get(field), list) or not answer[field]:
            return None, f"missing or empty {field}"
        if self.method in {"observed", "live"}:
            if stage == "factors" and any(
                not isinstance(r, dict) or not isinstance(r.get("contrast"), str)
                for r in answer[field]
            ):
                return None, "missing caller contrast"
            if stage == "decisions" and any(
                not isinstance(r, str) for r in answer[field]
            ):
                return None, "invalid decision text"
        return answer, None

    def copy_views(self, sid, checkpoint):
        """Copy only the blinded discovery prefix, even if design later failed."""
        src = self.reuse_views / "plan/cases" / sid
        dst = self.out / "cases" / sid
        evidence = read_json(src / "evidence.json")
        if read_json(src / "checkpoint.json") != checkpoint:
            raise ValueError(f"{sid}: delivery differs from frozen discovery")
        if evidence["checks"] != read_json(self.checks / f"{sid}.json")["text"]:
            raise ValueError(f"{sid}: history differs from frozen discovery")
        dst.mkdir(parents=True)
        for name in ("checkpoint.json", "evidence.json"):
            shutil.copyfile(src / name, dst / name)
        for view in contrast_table.VIEWS:
            shutil.copytree(src / view, dst / view)
        rejected = self.meta["rejected_views"].get(sid, {})
        if rejected.keys() == set(contrast_table.VIEWS):
            return evidence, None, rejected
        shutil.copyfile(src / "suggestions.json", dst / "suggestions.json")
        return evidence, read_json(dst / "suggestions.json"), {}

    def discover(self, pool, sid, task, pairs, checkpoint, paths, times):
        dst = self.out / "cases" / sid
        evidence = {
            "pairs": paired_inputs(pairs, "real"),
            "checks": read_json(self.checks / f"{sid}.json")["text"],
        }
        if self.linked:
            evidence["check_blocks"] = linked_trace.history_blocks(evidence["checks"])
            hints = (
                static_variations.variations
                if self.contrasts
                else linked_trace.path_hints
            )
            evidence["hints"] = {
                rank: hints(doc["code_connections"], support, matches)
                for rank, doc, _, support, matches in pilot.sources(sid, pairs)
                if "input_scope" not in doc
            }
            views = (
                contrast_table.viewpoints(task, evidence, paths)
                if self.contrasts
                else {"trace": linked_trace.trace_input(task, evidence, paths)}
            )
        else:
            if self.method in {"observed", "live"}:
                evidence["check_blocks"] = linked_trace.history_blocks(
                    evidence["checks"]
                )
                evidence.update(
                    observed_transfer.project(
                        pilot.sources(sid, pairs, align_carriers=True), task["issue"]
                    )
                )
            if self.method == "anchored":
                evidence.update(
                    anchored_transfer.project(
                        pilot.sources(sid, pairs, align_carriers=True)
                    )
                )
            views = self.planner.viewpoints(task, evidence, paths)
        write_json(dst / "checkpoint.json", checkpoint)
        write_json(dst / "evidence.json", evidence)
        jobs = {k: pool.submit(self.ask, dst, k, p) for k, p in views.items()}
        answers = {k: job.result() for k, job in jobs.items()}
        times["views_ready"] = self.now()
        errors = {k: error for k, (_, error) in answers.items() if error}
        if self.contrasts or self.method in {"observed", "live"}:
            if errors:
                self.meta["rejected_views"][sid] = errors
            union = (
                contrast_table.candidates
                if self.contrasts
                else observed_transfer.candidates
            )
            table = union(
                {k: a for k, (a, error) in answers.items() if not error}, evidence
            )
            return evidence, table, {} if table else errors
        if errors:
            return evidence, None, errors
        if self.linked:
            table = linked_trace.suggestions(answers["trace"][0], evidence)
        else:
            table = self.planner.candidates(
                {k: a for k, (a, _) in answers.items()}, evidence
            )
        return evidence, table, {}

    def plan(
        self, pool, sid, task, pairs, checkpoint, paths, times, *, destination=None
    ):
        dst = self.out / "cases" / sid
        if self.cross:
            from eviweave import cross_context
            from experiments.behavioral_masking.construct_cross_20261213.inputs import (
                combination_inputs,
                inputs,
            )

            if self.combinations is not None:
                evidence = combination_inputs(
                    sid,
                    task["issue"],
                    pairs,
                    self.checks,
                    self.combinations,
                    self.method,
                )
            else:
                evidence = inputs(sid, pairs, self.method, self.checks)
            write_json(dst / "checkpoint.json", checkpoint)
            if self.method == "grounded_suite":
                from eviweave import trajectory_suite as planner

                prompt = planner.design_input(task, evidence, destination, paths)
            elif self.grounded:
                from eviweave import grounded as planner

                if len(evidence["changes"]) == 10:
                    write_json(dst / "evidence.json", evidence)
                    times["views_ready"] = self.now()
                    write_json(
                        dst / "selection.json", planner.fixed_experiments(evidence)
                    )
                    return
                prompt = planner.design_input(task, evidence)
            else:
                planner = cross_context
                prompt = planner.design_input(task["issue"], evidence)
            write_json(dst / "evidence.json", evidence)
            times["views_ready"] = self.now()
            reply, error = self.ask(dst, "design", prompt)
            if error:
                self.meta["failures"][sid] = {"stage": "design", "reason": error}
                selection = (
                    planner.fixed_experiments(evidence)
                    if self.grounded and self.method != "grounded_suite"
                    else []
                )
                selection.append({"rank": len(selection) + 1, "invalid": error})
            else:
                selection = planner.experiments(
                    reply, destination if self.method == "grounded_suite" else evidence
                )
                if self.method == "grounded_challenge":
                    prompt = planner.challenge_input(task, selection, evidence)
                    if prompt is not None:
                        supplement, rejected = self.ask(dst, "challenge", prompt)
                        if not rejected:
                            selection, rejected = planner.add_inputs(
                                selection, evidence, supplement
                            )
                        if rejected:
                            self.meta["rejected_views"][sid] = {"challenge": rejected}
            write_json(dst / "selection.json", selection)
            return
        if self.reuse_views:
            evidence, table, errors = self.copy_views(sid, checkpoint)
            times["views_ready"] = self.now()
        else:
            evidence, table, errors = self.discover(
                pool, sid, task, pairs, checkpoint, paths, times
            )
        if not errors and self.method == "interleave":
            groups = [{"basis": [i]} for i in range(1, min(len(table), 10) + 1)]
            if not self.reuse_views:
                write_json(dst / "suggestions.json", table)
            write_json(
                dst / "selection.json",
                contrast_table.experiments(table, evidence, groups),
            )
            return
        if not errors:
            if self.contrasts:
                prompt = contrast_table.choose_input(task, table)
            elif self.linked:
                prompt = linked_trace.choose_input(task, table)
            elif self.method == "live":
                prompt = observed_transfer.live_input(task, table)
            else:
                prompt = self.planner.choose_input(task, table)
            write_json(dst / "suggestions.json", table)
            reply, error = pool.submit(self.ask, dst, "design", prompt).result()
            if error:
                errors["design"] = error
        if errors:
            self.meta["failures"][sid] = {"stage": next(iter(errors)), "reason": errors}
            selection = [
                {"rank": k, "invalid": f"plan rejected: {errors}"} for k in range(1, 11)
            ]
        elif self.contrasts:
            selection = contrast_table.experiments(table, evidence, reply["selected"])
        else:
            selection = self.planner.experiments(reply, evidence, table)
        write_json(dst / "selection.json", selection)

    def dispatch(self, work):
        self.setup = self.now()
        with (
            ThreadPoolExecutor(self.limits["plan"]) as planners,
            ThreadPoolExecutor(self.limits["cases"]) as deliveries,
        ):

            def one(sid):
                times = {"start": self.now()}
                work(planners, sid, times)
                times["frozen"] = self.now()
                self.times[sid] = times
                print(
                    "frozen",
                    sid,
                    round(times["frozen"] - times["start"], 2),
                    "wall",
                    round(self.now(), 2),
                    flush=True,
                )

            list(deliveries.map(one, CASES))
        if self.xmcp:
            self.meta["xmcp"]["events"] = self.llm.events
        write_json(self.out / "plan.json", self.meta)
        write_json(self.out / "summary.json", {"failures": self.meta["failures"]})

    def finish(self, gen):
        write_json(
            gen / "timing.json",
            {
                "setup": self.setup,
                "elapsed": self.now(),
                "cases": self.times,
                "windows": self.windows,
            },
        )
