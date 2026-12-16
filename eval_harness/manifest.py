"""Configuration & manifest loading (parsed once at the CLI boundary)."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import tomllib
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from eval_harness.schema import ChannelSpec, EndpointSpec, ModelSpec, TaskInstance

# Verified repo-prefix -> source language map for RoadmapBench (confirmed from patch extensions).
ROADMAPBENCH_LANG_MAP: dict[str, str] = {
    "fal": "python",
    "opt": "python",
    "plr": "python",
    "pyg": "python",
    "spc": "python",
    "mko": "typescript",
    "prm": "typescript",
    "vbt": "typescript",
    "fbr": "go",
    "fyn": "go",
    "ktx": "go",
    "dsl": "rust",
    "rat": "rust",
    "ruf": "rust",
    "slt": "rust",
}


def load_dotenv(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if not path.is_file():
        return env
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def _first_env(keys: list[str], dotenv: dict[str, str]) -> str | None:
    for k in keys:
        val = os.environ.get(k) or dotenv.get(k)
        if val and val.strip():
            return val.strip()
    return None


def _normalize_base_url(base_url: str | None) -> str | None:
    if not base_url:
        return None
    base_url = base_url.strip().rstrip("/")
    if not base_url:
        return None
    if urlparse(base_url).path == "":
        base_url = base_url + "/v1"
    return base_url


def _env_model_key(model_name: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in model_name.upper())


def load_models_config(
    config_path: Path,
    dotenv_path: Path,
) -> tuple[dict[str, ChannelSpec], dict[str, ModelSpec]]:
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    dotenv = load_dotenv(dotenv_path)
    merged_env = {**dotenv, **os.environ}

    channels: dict[str, ChannelSpec] = {}
    for cname, cfg in raw["channels"].items():
        api_key = _first_env(cfg.get("env_api_key", []), dotenv) or ""
        base_url = _normalize_base_url(_first_env(cfg.get("env_base_url", []), dotenv))
        proxy = _first_env(cfg.get("env_proxy", []), dotenv) or cfg.get("default_proxy")
        max_conc = max(1, int(cfg["max_concurrency"]))
        channels[cname] = ChannelSpec(
            name=cname,
            max_concurrency=max_conc,
            api_key=api_key,
            base_url=base_url,
            proxy=proxy,
            timeout_s=int(cfg.get("timeout_s", 600)),
            max_retries=int(cfg.get("max_retries", 4)),
            semaphore=threading.Semaphore(max_conc),
        )

    # Dynamic platform discovery from .env: LLM_PLATFORM_<TAG>_API_KEY / BASE_URL / PROXY / CONCURRENCY / TIMEOUT
    platform_tags: set[str] = set()
    for k in merged_env:
        if k.startswith("LLM_PLATFORM_") and k.endswith("_API_KEY"):
            tag = k[len("LLM_PLATFORM_") : -len("_API_KEY")]
            if tag:
                platform_tags.add(tag)
    for tag in sorted(platform_tags):
        cname = tag.lower()
        api_key = merged_env.get(f"LLM_PLATFORM_{tag}_API_KEY", "").strip()
        if not api_key:
            continue
        base_url = _normalize_base_url(merged_env.get(f"LLM_PLATFORM_{tag}_BASE_URL"))
        proxy = merged_env.get(f"LLM_PLATFORM_{tag}_PROXY", "").strip() or None
        max_conc = max(1, int(merged_env.get(f"LLM_PLATFORM_{tag}_CONCURRENCY", "8") or 8))
        timeout_s = int(merged_env.get(f"LLM_PLATFORM_{tag}_TIMEOUT", "300") or 300)
        channels[cname] = ChannelSpec(
            name=cname,
            max_concurrency=max_conc,
            api_key=api_key,
            base_url=base_url,
            proxy=proxy,
            timeout_s=timeout_s,
            max_retries=4,
            semaphore=threading.Semaphore(max_conc),
        )

    models: dict[str, ModelSpec] = {}
    for mname, cfg in raw["models"].items():
        ch_name = cfg["channel"]
        if ch_name not in channels:
            raise ValueError(f"Model '{mname}' references unknown channel '{ch_name}'. Available: {sorted(channels)}")
        api_type = cfg["api_type"]
        if api_type not in ("responses", "chat"):
            raise ValueError(f"Model '{mname}' has invalid api_type '{api_type}' (expected 'responses' or 'chat')")
        price = cfg["pricing_per_1m_usd"]
        ep_specs: list[EndpointSpec] = []
        raw_eps = cfg.get("endpoints") or []
        for idx, ep in enumerate(raw_eps):
            ep_ch_name = ep["channel"]
            if ep_ch_name not in channels:
                raise ValueError(f"Model '{mname}' endpoint '{ep.get('name', idx)}' references unknown channel '{ep_ch_name}'")
            ep_ch = channels[ep_ch_name]
            if not ep_ch.api_key:
                continue
            ep_api_type = ep.get("api_type", api_type)
            if ep_api_type not in ("responses", "chat"):
                raise ValueError(f"Model '{mname}' endpoint '{ep.get('name', idx)}' has invalid api_type '{ep_api_type}'")
            ep_mc = int(ep["max_concurrency"]) if ep.get("max_concurrency") is not None else None
            ep_sem = threading.Semaphore(max(1, ep_mc)) if ep_mc is not None else ep_ch.semaphore
            ep_specs.append(
                EndpointSpec(
                    name=str(ep.get("name") or f"{ep_ch_name}:{ep['model_id']}"),
                    channel=ep_ch,
                    model_id=str(ep["model_id"]),
                    api_type=ep_api_type,
                    priority=int(ep.get("priority", idx)),
                    max_concurrency=ep_mc,
                    semaphore=ep_sem,
                )
            )
        if not ep_specs and channels[ch_name].api_key:
            ep_specs.append(
                EndpointSpec(
                    name=f"{ch_name}:{cfg['model_id']}",
                    channel=channels[ch_name],
                    model_id=cfg["model_id"],
                    api_type=api_type,
                    priority=0,
                    max_concurrency=channels[ch_name].max_concurrency,
                    semaphore=channels[ch_name].semaphore,
                )
            )

        # Optional dynamic pool override from .env:
        # LLM_POOL_<MODEL_KEY>=<channel>:<model_id>[@<concurrency>],...
        pool_env_val = merged_env.get(f"LLM_POOL_{_env_model_key(mname)}", "").strip()
        if pool_env_val:
            dyn_specs: list[EndpointSpec] = []
            for idx, item in enumerate(x.strip() for x in pool_env_val.split(",") if x.strip()):
                if ":" not in item:
                    raise ValueError(f"Invalid LLM_POOL entry '{item}' for model '{mname}' (expected channel:model_id[@conc])")
                ep_ch_name, rest = item.split(":", 1)
                ep_ch_name = ep_ch_name.strip().lower()
                if ep_ch_name not in channels:
                    raise ValueError(f"LLM_POOL entry '{item}' references unknown channel/platform '{ep_ch_name}'")
                ep_ch = channels[ep_ch_name]
                if not ep_ch.api_key:
                    continue
                if "@" in rest:
                    ep_model_id, conc_str = rest.rsplit("@", 1)
                    ep_mc = max(1, int(conc_str.strip()))
                    ep_sem = threading.Semaphore(ep_mc)
                else:
                    ep_model_id = rest
                    ep_mc = ep_ch.max_concurrency
                    ep_sem = ep_ch.semaphore
                dyn_specs.append(
                    EndpointSpec(
                        name=f"{ep_ch_name}:{ep_model_id.strip()}",
                        channel=ep_ch,
                        model_id=ep_model_id.strip(),
                        api_type=api_type,
                        priority=idx,
                        max_concurrency=ep_mc,
                        semaphore=ep_sem,
                    )
                )
            if dyn_specs:
                ep_specs = dyn_specs

        ep_specs.sort(key=lambda e: e.priority)
        models[mname] = ModelSpec(
            name=mname,
            channel=ch_name,
            api_type=api_type,
            model_id=cfg["model_id"],
            supports_function_calling=bool(cfg.get("supports_function_calling", True)),
            input_usd_per_1m=float(price["input"]),
            cached_input_usd_per_1m=float(price["cached_input"]),
            output_usd_per_1m=float(price["output"]),
            max_tokens=int(cfg["max_tokens"]) if cfg.get("max_tokens") is not None else None,
            endpoints=tuple(ep_specs),
        )
    return channels, models


def load_methods_config(config_path: Path) -> dict[str, dict[str, Any]]:
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    return dict(raw["methods"])


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def load_manifest(path: Path) -> list[TaskInstance]:
    """Load either JSONL (one TaskInstance per line) or JSON array manifest."""
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return []
    if text.startswith("["):
        rows = json.loads(text)
    else:
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    return [TaskInstance.from_dict(r) for r in rows]


def save_manifest_jsonl(instances: list[TaskInstance], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(inst.to_dict(), ensure_ascii=False) for inst in instances]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_manifest_from_trials(
    *,
    benchmark: str,
    model: str,
    trials_json: Path,
    tasks_dir: Path,
    artifacts_root: Path,
    languages: set[str] | None = None,
    limit: int | None = None,
) -> list[TaskInstance]:
    """Construct verified TaskInstance entries from a DeepSWE v1.1-schema trials.json."""
    rows = json.loads(trials_json.read_text(encoding="utf-8"))["rows"]
    instances: list[TaskInstance] = []
    seen_slugs: set[str] = set()

    for r in rows:
        if r.get("passed") or r.get("errored"):
            continue
        if not (r.get("has_model_patch") and r.get("has_trajectory")):
            continue
        slug = r["task_name"]
        if slug in seen_slugs:
            continue
        tdir = tasks_dir / slug
        meta = tomllib.loads((tdir / "task.toml").read_text(encoding="utf-8"))
        if benchmark == "roadmapbench":
            lang = ROADMAPBENCH_LANG_MAP[slug.split("-")[0]]
            img_raw = meta["environment"]["docker_image"]
            image = f"{img_raw}:latest" if ":" not in img_raw else img_raw
            gold_path = None
        else:
            lang = str(meta["metadata"]["language"]).lower()
            image = meta["environment"]["docker_image"]
            gp = tdir / "solution" / "solution.patch"
            gold_path = gp if gp.is_file() else None

        if languages and lang not in languages:
            continue

        tname = r["trial_name"]
        art_dir = artifacts_root / tname
        patch_path = art_dir / "artifacts" / "model.patch"
        traj_path = art_dir / "agent" / "trajectory.json"
        if not (patch_path.is_file() and patch_path.stat().st_size > 0 and traj_path.is_file()):
            continue

        seen_slugs.add(slug)
        instances.append(
            TaskInstance(
                id=f"{benchmark}__{model}__{slug}",
                benchmark=benchmark,
                model=model,
                slug=slug,
                language=lang,
                trial_name=tname,
                image=image,
                task_dir=tdir,
                instruction_path=tdir / "instruction.md",
                patch_path=patch_path,
                trajectory_path=traj_path,
                gold_patch_path=gold_path,
                patch_sha256=sha256_file(patch_path),
            )
        )
        if limit is not None and len(instances) >= limit:
            break
    return instances


def build_manifest_from_nl2repobench(
    *,
    model: str,
    tasks_dir: Path,
    runs_dir: Path,
    limit: int | None = None,
    only_failed: bool = True,
) -> list[TaskInstance]:
    """Build TaskInstance manifest from an NL2Repo-Bench tasks dir and a runs/<slug>/ output dir."""
    instances: list[TaskInstance] = []
    if not runs_dir.is_dir():
        return instances
    for run_dir in sorted(runs_dir.iterdir()):
        if not run_dir.is_dir():
            continue
        slug = run_dir.name
        tdir = tasks_dir / slug
        ws_tar = run_dir / "workspace.tar"
        traj_path = run_dir / "trajectory.json"
        instr_path = tdir / "start.md"
        if not (ws_tar.is_file() and traj_path.is_file() and instr_path.is_file()):
            continue
        if only_failed:
            eval_file = run_dir / "eval_result.json"
            if eval_file.is_file():
                er = json.loads(eval_file.read_text(encoding="utf-8"))
                if er.get("resolved"):
                    continue
        test_commands = tuple(json.loads((tdir / "test_commands.json").read_text(encoding="utf-8")))
        test_files = tuple(json.loads((tdir / "test_files.json").read_text(encoding="utf-8")))
        expected_cases = int((tdir / "test_case_count.txt").read_text(encoding="utf-8").strip())
        instances.append(
            TaskInstance(
                id=f"nl2repobench__{model}__{slug}",
                benchmark="nl2repobench",
                model=model,
                slug=slug,
                language="python",
                trial_name=slug,
                image=f"ghcr.io/multimodal-art-projection/nl2repobench/{slug.lower()}:1.0",
                task_dir=tdir,
                instruction_path=instr_path,
                patch_path=ws_tar,
                trajectory_path=traj_path,
                gold_patch_path=None,
                patch_sha256=sha256_file(ws_tar),
                workdir="/workspace",
                workspace_tar_path=ws_tar,
                test_commands=test_commands,
                test_files=test_files,
                expected_cases=expected_cases,
            )
        )
        if limit is not None and len(instances) >= limit:
            break
    return instances
