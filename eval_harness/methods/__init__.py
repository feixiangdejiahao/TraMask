"""Method runners implementing the uniform (TaskInstance, ModelSpec, ChannelSpec, cfg, out_dir) -> MethodResult contract."""

from eval_harness.methods.baselines import (
    run_coverup,
    run_llm_acts,
    run_testora_spec_oracle,
    run_traj_comb_prompt,
)
from eval_harness.methods.eviweave_method import run_eviweave
from eval_harness.methods.tdd_agent_method import run_tdd_agent

METHOD_REGISTRY = {
    "eviweave": run_eviweave,
    "testora_spec_oracle": run_testora_spec_oracle,
    "traj_comb_prompt": run_traj_comb_prompt,
    "llm_acts": run_llm_acts,
    "coverup": run_coverup,
    "tdd_agent": run_tdd_agent,
}

__all__ = ["METHOD_REGISTRY"]
