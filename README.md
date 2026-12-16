# EviWeave

EviWeave 是用于研究软件工程智能体历史执行证据、测试组合与行为差异的学术原型。算法见 [src/eviweave](src/eviweave/README.md)，模块边界见 [架构说明](src/eviweave/ARCHITECTURE.md)。[评测框架](eval_harness/README.md) 负责构建任务清单和调度模型。

## 安装

在 Linux x86-64 上准备 Python 3.12、Git、Docker、Node.js、npm、Go 和 C 编译器。进程观测测试需要允许父进程通过 ptrace 观察自己的子进程。运行 DeepSWE 需要对应的镜像及 Docker 访问权限。

```bash
git clone --single-branch --branch eviweave https://github.com/feixiangdejiahao/TraMask.git eviweave
cd eviweave
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.lock.txt
python -m pip check
npm install --ignore-scripts --no-package-lock
export PYTHONPATH="$PWD/src:$PWD"
export DEEPSWE_TASKS="$PWD/data/deep-swe/tasks"
python -m eviweave --help
python -m eval_harness --help
python -m pytest -q tests/test_eviweave_replay.py
```

后续命令从项目根目录运行。新终端需重新激活虚拟环境并设置上面的两个环境变量。仅使用独立回放器时，Python 标准库、Git 和 Docker 即可。

## 恢复实验输入

公开分支不包含原始任务、轨迹、模型补丁、实验结果和凭据。将授权获得的私有迁移目录放在项目旁边的 `transfer/`，在全新副本中执行一次以下命令。解包前确认校验通过。保留已有实验目录，新实验使用独立输出路径。

```bash
(cd ../transfer && sha256sum -c SHA256SUMS) && tar --keep-old-files -xzf ../transfer/deepswe-private.tar.gz
```

归档包含 113 个 DeepSWE 任务、98 份历史回放输入、三组模型的评测输入和容器复用测试所需的历史记录。文件清单见私有目录的 `files.txt`。完整历史研究档案及第三方 baseline 环境需另行准备。

## 验收

以下命令不会调用模型。全量测试中的容器复用检查依赖私有数据及对应的 DeepSWE 镜像。真实回放会执行历史命令并在本机创建 Docker 检查点。

```bash
python -m pytest -q
p=results/external_benchmarks/deepswe_gpt6_luna_20261127
python -m eval_harness build-manifest \
  --benchmark deepswe --model gpt-6-luna --languages python \
  --trials-json "$p/trials.json" --tasks-dir "$DEEPSWE_TASKS" \
  --artifacts-root "$p/trial-artifacts" --out results/runs/manifest.jsonl
wc -l results/runs/manifest.jsonl

case_id=tomlkit-toml-table-converters__Wnjtigh
python -m eviweave.replay --case-id "$case_id" \
  --input-directory "results/benchmark_datasets/deepswe_replay_inputs_20261025/$case_id" \
  --out results/runs/replay_r01
```

本次输入对应 11 条 Python 实例。示例回放执行 109 个动作，预期 `state_validation_passed` 为 `true`。该字段验证提交状态一致性，不代表任务测试通过。

## 在线评测

将服务器已有的配置放在项目根目录的 `.env` 或在该处创建指向配置的符号链接。按 [模型配置](eval_harness/configs/models.yaml) 核对所选通道的变量、代理与并发数。例如 XMCP 使用 `xmcp_base_url` 和 `xmcp_api_key`，DeepSeek 使用 `deepseek_base_url` 和 `deepseek_api_key`。OpenAI 通道默认使用本地代理，请按服务器实际配置检查端口。以下命令会产生 API 费用。

```bash
python -m eval_harness run --manifest results/runs/manifest.jsonl \
  --methods eviweave --out-dir results/runs/online_r01
```

近期实验入口包括 [轨迹提取](experiments/behavioral_masking/observation_ranking_20261214/trials.py) 和 [GLM 队列构建](experiments/behavioral_masking/ecgc_all_20261215/glm.py)。部分分析脚本需要另行生成的中间产物。不要把私有数据目录或模型返回内容加入公开提交。
