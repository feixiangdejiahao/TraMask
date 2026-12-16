"""Core immutable data contracts parsed once at the harness boundary."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
import threading
from typing import Any


@dataclass(frozen=True)
class ChannelSpec:
    name: str
    max_concurrency: int
    api_key: str
    base_url: str | None
    proxy: str | None
    timeout_s: int
    max_retries: int
    semaphore: threading.Semaphore | None = field(default=None, compare=False, repr=False, hash=False)


@dataclass(frozen=True)
class EndpointSpec:
    name: str
    channel: ChannelSpec
    model_id: str
    api_type: str  # "responses" | "chat"
    priority: int = 0
    max_concurrency: int | None = None
    semaphore: threading.Semaphore | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True)
class ModelSpec:
    name: str
    channel: str
    api_type: str  # "responses" | "chat"
    model_id: str
    supports_function_calling: bool
    input_usd_per_1m: float
    cached_input_usd_per_1m: float
    output_usd_per_1m: float
    max_tokens: int | None = None
    endpoints: tuple[EndpointSpec, ...] = ()

    def compute_cost_usd(self, usage: TokenUsage) -> float:
        uncached_in = max(0, usage.prompt_tokens - usage.cached_tokens)
        return round(
            (
                uncached_in * self.input_usd_per_1m
                + usage.cached_tokens * self.cached_input_usd_per_1m
                + usage.completion_tokens * self.output_usd_per_1m
            )
            / 1_000_000.0,
            6,
        )


@dataclass(frozen=True)
class TaskInstance:
    id: str
    benchmark: str  # "deepswe" | "roadmapbench" | "nl2repobench"
    model: str
    slug: str
    language: str  # "python" | "typescript" | "javascript" | "go" | "rust"
    trial_name: str
    image: str
    task_dir: Path
    instruction_path: Path
    patch_path: Path
    trajectory_path: Path
    gold_patch_path: Path | None = None
    patch_sha256: str = ""
    workdir: str = "/app"
    workspace_tar_path: Path | None = None
    test_commands: tuple[str, ...] = ()
    test_files: tuple[str, ...] = ()
    expected_cases: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "benchmark": self.benchmark,
            "model": self.model,
            "slug": self.slug,
            "language": self.language,
            "trial_name": self.trial_name,
            "image": self.image,
            "task_dir": str(self.task_dir),
            "instruction_path": str(self.instruction_path),
            "patch_path": str(self.patch_path),
            "trajectory_path": str(self.trajectory_path),
            "gold_patch_path": str(self.gold_patch_path) if self.gold_patch_path else None,
            "patch_sha256": self.patch_sha256,
            "workdir": self.workdir,
            "workspace_tar_path": str(self.workspace_tar_path) if self.workspace_tar_path else None,
            "test_commands": list(self.test_commands),
            "test_files": list(self.test_files),
            "expected_cases": self.expected_cases,
        }

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> TaskInstance:
        return cls(
            id=row["id"],
            benchmark=row["benchmark"],
            model=row["model"],
            slug=row["slug"],
            language=row["language"],
            trial_name=row["trial_name"],
            image=row["image"],
            task_dir=Path(row["task_dir"]),
            instruction_path=Path(row["instruction_path"]),
            patch_path=Path(row["patch_path"]),
            trajectory_path=Path(row["trajectory_path"]),
            gold_patch_path=Path(row["gold_patch_path"]) if row.get("gold_patch_path") else None,
            patch_sha256=row.get("patch_sha256", ""),
            workdir=row.get("workdir", "/app"),
            workspace_tar_path=Path(row["workspace_tar_path"]) if row.get("workspace_tar_path") else None,
            test_commands=tuple(row.get("test_commands") or ()),
            test_files=tuple(row.get("test_files") or ()),
            expected_cases=int(row.get("expected_cases") or 0),
        )


@dataclass
class TokenUsage:
    calls: int = 0
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0

    def add(self, other: TokenUsage) -> None:
        self.calls += other.calls
        self.prompt_tokens += other.prompt_tokens
        self.cached_tokens += other.cached_tokens
        self.completion_tokens += other.completion_tokens
        self.reasoning_tokens += other.reasoning_tokens

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def to_dict(self) -> dict[str, int]:
        return asdict(self)


@dataclass
class GoldEvalResult:
    """Observed outcomes on the same generated tests, without a semantic bug label."""

    evaluated: bool = False
    fail_to_pass_items: list[str] = field(default_factory=list)
    both_failed_items: list[str] = field(default_factory=list)
    diverged_items: list[str] = field(default_factory=list)
    unchanged_items: list[str] = field(default_factory=list)
    ungraded_items: dict[str, str] = field(default_factory=dict)
    gold_rc: int | None = None
    reference_pytest: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class MethodResult:
    """Flat, uniform record written to results.jsonl for every (instance, method) run."""

    id: str
    benchmark: str
    model: str
    slug: str
    language: str
    method: str
    status: str  # "ok" | "timeout" | "env_incompatible" | "api_error"
    duration_s: float
    token_usage: TokenUsage
    cost_usd: float
    buggy_signal_count: int = 0  # failing pytest count or flagged spec-violation count
    buggy_passed_count: int = 0
    generated_artifact_bytes: int = 0
    has_gold_patch: bool = False
    gold_eval: GoldEvalResult = field(default_factory=GoldEvalResult)
    reason: str = ""
    artifact_dir: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def to_flat_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "benchmark": self.benchmark,
            "model": self.model,
            "slug": self.slug,
            "language": self.language,
            "method": self.method,
            "status": self.status,
            "duration_s": round(self.duration_s, 2),
            "calls": self.token_usage.calls,
            "prompt_tokens": self.token_usage.prompt_tokens,
            "cached_tokens": self.token_usage.cached_tokens,
            "completion_tokens": self.token_usage.completion_tokens,
            "reasoning_tokens": self.token_usage.reasoning_tokens,
            "total_tokens": self.token_usage.total_tokens,
            "cost_usd": round(self.cost_usd, 6),
            "buggy_signal_count": self.buggy_signal_count,
            "buggy_passed_count": self.buggy_passed_count,
            "generated_artifact_bytes": self.generated_artifact_bytes,
            "has_gold_patch": self.has_gold_patch,
            "gold_evaluated": self.gold_eval.evaluated,
            "n_fail_to_pass": len(self.gold_eval.fail_to_pass_items),
            "n_both_failed": len(self.gold_eval.both_failed_items),
            "n_diverged": len(self.gold_eval.diverged_items),
            "n_unchanged": len(self.gold_eval.unchanged_items),
            "n_ungraded": len(self.gold_eval.ungraded_items),
            "gold_eval": self.gold_eval.to_dict(),
            "gold_rc": self.gold_eval.gold_rc,
            "reason": self.reason,
            "artifact_dir": self.artifact_dir,
            "details": self.details,
        }
