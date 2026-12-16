# EviWeave 原型架构

本仓库实现 EviWeave 学术原型，分为三个清晰边界层：

1. **独立轨迹重放与容器执行层（`eviweave.replay`、`eviweave.execution`、`eviweave.artifacts`、`eviweave.llm`）**
   - `eviweave.replay` 仅依赖 Python 标准库、Docker 和 Git，可独立导入和运行（`python -m eviweave.replay`）。
   - `eviweave.execution` 提供持久化 `CheckpointContainerPool`、`run_in_checkpoint` 与只读单飞缓存 `BaseRepoReader`。
   - `eviweave.llm` 为单一 LLM 调用入口（无隐式重试，完整落盘请求/响应/HTTP 耗时收据）。

2. **上游证据采集与组合材料选择层（`eviweave.__main__`、`collection.py`、`material_combinations.py`）**
   - `collect` / `history` / `baseline`：保存历史版本、执行记录与可回读材料。
   - `combinations`（入口 `material_combinations.write_combinations`）：从历史轨迹与版本化源码中提取互补的 `(A, B)` 候选对与源码连接，作为下游构造的语义线索。
   - [Top10 条件覆盖](../../research/condition_selection_20261214/README.md)由 `validation_sessions.py` 恢复验证命令中的实际输入，`condition_sources.py` 从提交态提取可连接的声明，`condition_selection.py` 在十对总预算中选择补充现有输入或读数的证据。评测判据与人工复核保留在算法包外。
   - [验证用法补充](../../research/usage_closure_20261214/README.md)由 `usage_closure.py` 在同一十对内选择可核对的变化或读取方式，保留连接依据与源码版本。默认只用轨迹和仓库。显式传入 `--cited-examples` 时，`cited_examples.py` 可从原始源码共同引用的离线页面提取一个 B。静态建议与实际执行、正确性判断分开记录。

   - [按观察路径生成可执行组合](../../research/ecgc_intervention_20261215/README.md)的入口为 `combination_guidance.rank_manifest(manifest, ask=None)`。材料来自 `material_combinations.validation_candidates`。`event_flow.py` 追踪写入、直接依赖和对象身份，`execution_evidence.py` 记录脚本或文件的历史进程，`script_observations.py` 按打印调用源码范围归属输出。进程成功不能证明具体分支已执行。
   - `behavior_paths.Contrast` 将保持项、对照、输入变化、消费顺序和读数放在同一条路径上。`operand_paths.py`、`consumer_paths.py` 和 `exit_windows.py` 分析输入、上下文与异常出口。`interventions.py` 在前后操作间转移有来源的字段，提取可区分的决策位置。`path_selection.py` 合并重复实验，优先覆盖不同决策，最多十条。
   - [组合位置和观察时机](../../research/ecgc_guidance_20261215/README.md)沿用同一条路径。`operand_paths.py` 在同一接收者上保留配置后的操作与嵌套消费，`structural_inputs.py` 在有名称的输入内部定位可对齐的序列项，`observation_windows.py` 将已有读数移至原执行日程中更早的检查点。候选必须给出变化的来源与读数。程序只提供可验证的假设，字段对结果的实际影响仍需执行确认。
   - `activation.py` 从宿主的词法作用域恢复每行初始化、共享与局部声明、JSX 和注册依赖。作者只接收必要的执行说明、两段原文与具名变化。辅助用法提供独立读数时，指引还给出其调用出处。参考版本和评测失败仅进入独立评估。
   - [扩展程序分析与指引补全](../../research/ecgc_completion_20261215/README.md)在 `combination_guidance.program_workspace` 将程序分析的可用材料与模型展示预算分开。轨迹用法、生产回调及同一工厂和调用输入的客户进入路径索引。`value_routes` 恢复值的内层位置与回调返回后的消费，`event_routes` 处理注册相对状态写入的次序，`exit_windows` 保留异常出口的读数。共用 `Contrast` 和十个名额。激活顺序由 `activation` 交付，作者使用 `relation_probe.OBSERVE`。独立的单对实验沿用 `pair_guidance`。
   - [程序路径排序与契约绑定](../../research/ecgc_paths_20261216/README.md)先固定可从两段用法恢复的观察路径。`structural_recurrence` 对齐局部回指和样本的重复投影，`callback_types` 在有交付快照和 TypeScript 编译器时排除新增的回调类型冲突，`native_results` 提取 Go 与 Rust 的局部返回分量。类型未知保留标记。排序轮流访问不同的消费位置，同一位置优先尚未尝试的输入坐标。
   - [联合条件与路径核验](../../research/ecgc_joint_20261216/README.md)奠定了按证据集合包含关系分层和消费位置轮转的排序。[观察路径与干预](../../research/ecgc_routes_20261216/README.md)沿同一读数保留消费历史、对象版本线索和退出条件。`role_materials` 在 46,000 字符的卡片预算内先保住可执行宿主，再补供体。静态边和任务说明另计。每条指引可以引用一个宿主和最多两个独立来源。
   - [从观察点逆向枚举与核验](../../research/ecgc_reverse_20261216/README.md)由 `Uses` 统一管理源码坐标、语法树、控制流和作用域。局部实参、接收者、版本与消费边进入 `consumption_paths`。回调、配置、异常出口等专门分析可登记有来源的隐式观察。所有程序候选通过 `ReverseIndex` 绑定一条路径。同一次联合读取所需的条件由 `JointConditions` 比较。结构性移植、声明绑定与事件顺序仍有专门的可行性规则。
   - `path_selection.select` 以 `joint` 保存观察来源、变化位置和内容、消费、历史、守卫、保持的实参及观察时机。相同干预合并来源，另一层按公开问题选择代表。证据集合按包含关系分层，再按效果、操作数和上下文轮转。`prepare` 冻结问题，`ask` 至多调用一次。`open_paths` 绑定具体改动和观察，无法证明的连接保留为提案。模型抄录的原操作数须在指定实参内唯一定位。对排版差异按原语言的语法树比对，保留字面量和有意义的分隔符，使用源码原文与 UTF-8 范围记录变化。程序与模型共用实验身份、代表选择与 Top10，已展示的受保护实验保留，无效及重复补全计入预算。旧提示、原回放方式和旧补全格式保留在 `experiments/behavioral_masking/ecgc_20261215`。
   - `writer_input(..., witness=True)` 为选中指引生成无断言测试。`path_trace.trace_requirements(path)` 在编写前冻结义务，`instrument_rows(reply, destination, required)` 记录实际执行，`assess_delivery` 核验可支持的实参、结果来源、字段投影、迭代与退出时机。未能核实非局部消费时不计到达。到达不说明契约正确、命中缺陷或应该改补丁。Oracle 与 Review 独立。


3. **下游三阶段盲测管线（`probe.py`、`contracts.py`、`agent_tools.py`、`agentic_construct.py`、`oracle.py`、`review.py`）**
   - **`probe.py`**：跨语言（Python + JS/TS）零断言原子探针包装（`wrap_stage3_atomic_test`）、公开 API 与测试导入准入守卫（`has_patch_private_imports`、`check_probe_import_guard`）、观测解析与单事件准入（`parse_graft_observations`、`select_probe_event`），以及 setup 错误分类（`is_stage3_setup_error`）。
   - **`contracts.py`**：JSON 强类型深比较（`typed_equal`）、路径取值（`extract_path`）、机械契约校验（`validate_contract`）与单事件契约求值（`evaluate_contract`，含多子串缺失/命中明细）。
   - **`agent_tools.py`**：标准可引用工具输出截断（`truncate_tool_output`：单行 `2,000` 字符、单次 `16,000` 字符）、共享 `base_commit` 只读工具定义与执行器（`BASE_READ_TOOLS`、`execute_base_tool_call`），以及 JSON 回复解析（`parse_json_reply`）。
   - **`agentic_construct.py`（Step 1：构造）**：严格锚定最终 `delivered`（+ `base`），按需拉取完整生产 diff 与仓库源码，实测准入零断言原子组合测试，并输出经 `base_commit` 校验的盲态线索 `base_safe_files`。
   - 构造输入沿用上游组合的原始排名和片段。全局构造可同时比较多对用法。单对实验由 `run_local_edits` 调用同一执行器，每次只展示一对，按实际准入顺序保留探针，同时保存原始组合排名。补充实验只读取前序构造的交付侧记录。历史验证中的断言、补丁注释和模型意图均不能作为下游判错依据。
   - [十个探针实验](../../research/construct_budget_20261212/README.md)在原生执行前将轨迹中的候选组合按可区分的行为排序。每个名额只准提交一个原生测试，拒绝和执行失败都不补位。准备版使用同一导入守卫和包装器静态检查草稿。历史观察、候选选择、静态准备均不接触评测或参考版本。
   - [低成本构造](../../research/construct_lean_20261212/README.md)保持主问题与组合来源，执行前一次性提取同目录的交付测试、基线调用和实现片段。模型在现有用法上改变指定的输入关系，不再主动浏览仓库。只有导入守卫或包装器静态拒绝才允许一次修订，原生执行后不再调用模型。配对版只用每份交付一次生成的配对输入，去除逐名额的额外变体。
   - [R13 归档基线](../../research/construct_transfer_20261212/README.md)沿用 `contrast_design.axis_input` 提取需求维度，串联用法、激活条件与分配。原始提示和输入见冻结记录。
   - [R13 加 P0 的两组复跑](../../research/construct_r13_p0_20261213/README.md)在 `paired_transfer.py` 中保留按上游配对提出用法的规划方式。`experiment_input.pair_context` 将整对片段和逐项检索的初始化交给写程序模型，沿用全表编号。固定规划与重新规划分开评估。
   - [联合设计实验](../../research/construct_joint_20261213/README.md)在 `joint_contrast.py` 中把组合、具体输入和公开读数放在同一条建议里。选择后原文随名额传递，实际配对和历史步骤保持原编号，模型假设不计为轨迹证据。盲态规划、生成调度、计时和离线复核位于[实验目录](../../experiments/behavioral_masking/construct_joint_20261213/README.md)。[P3](../../research/construct_joint_20261213/execution.md)在原生执行前检查本地导入和包装，复用名额内已有的静态修正机会。
   - [默认思考强度实验](../../research/construct_default_20261213/README.md)在 `witness.py` 中给轨迹、独立调用和实现条件统一编号，选题直接引用关键前提、具体输入和观察，写程序时不再按词重合度重新分配实现条件。[实验调度](../../experiments/behavioral_masking/construct_default_20261213/README.md)按交付连续执行并测量规划到冻结的耗时，冻结后单独回放与评分。
   - [静态关系与联合规划试验](../../research/construct_links_20261213/README.md)在 `linked_trace.py` 中压缩上游静态匹配依据，联合分析需求、检查历史和实现条件，再复用默认版选题。仅用于规划对照。[实验入口](../../experiments/behavioral_masking/construct_links_20261213/README.md)按有向材料标识恢复历史匹配与排序依据。
   - [静态关系引导构造](../../research/construct_guided_20261213/README.md)由 `validation_use.context_differences` 保留选中用法的上下文变化。`linked_trace.py` 联合查找有区分力的调用、输入对照和读数，`experiment_input.py` 按配对与检查块编号投递实际摘录。[实验入口](../../experiments/behavioral_masking/construct_guided_20261213/README.md)使用 `--linked`。单次直接分配十项的变体仅用于规划对照。
   - [证据干预与精简](../../research/construct_intervention_20261213/README.md)在 `check_history.py` 中关联进程与版本。`transfer.py` 构建稳定片段表，配对只干预用法提取。决策模型选择用法编号，代码回查来源。`experiment_input.py` 将摘录和公共运行样例投影到各名额。`agentic_construct.py` 负责零断言程序的生成与冻结。行级报告用于追踪执行阶段，不能直接判错。六组对照、计费、回放与归因见[实验入口](../../experiments/behavioral_masking/construct_intervention_20261213/README.md)。
   - **`oracle.py`（Step 2：盲测预执行 Oracle）**：严格锚定 `base_commit` 只读工具，零补丁/零运行输出可见性下推理可机械校验的冻结契约。
   - **`review.py`（Step 3：三原则存在量词审校 Gate）**：严格锚定 `base_commit` 只读工具 + `base_anchor` 基线实测，逐条审计失败契约的存在量词见证（`∃ I* ⊨ S`）。

## 目录结构

```text
src/eviweave/
  __main__.py             collect / history / targets / slice / compare / align / combinations / baseline 命令行
  artifacts.py            JSON 读写与内容标识
  execution.py            CheckpointContainerPool、run_in_checkpoint 与只读 BaseRepoReader
  llm.py                  单一 LLM 调用客户端（无隐式重试，统一收据落盘）
  replay/                 完全独立的轨迹重放（stdlib + Docker + Git）
    __main__.py / core.py / trajectory.py / container.py / command_guest.py / state.py / state_guest.py
  probe.py                原子探针包装、公开 API/测试导入守卫、观测解析、单事件选择与 setup 错误判定
  contracts.py            强类型契约校验与单事件求值
  agent_tools.py          标准工具截断、共享 base_commit 只读工具与 JSON 回复解析
  agentic_construct.py    Step 1：按需拉取源码 + 实测准入的零断言组合测试构造
  usage_projection.py     对齐排名、片段与执行引用，提取调用附近的导入、初始化和用例
  check_history.py        恢复开发者运行过的验证程序片段，包括未留在提交中的版本
  context_material.py     从上游匹配投影参数变化、候选消费位置和实际调用
  grounded_neighbors.py   离线诊断时查找共享调用行的仓库用例，不改变主方法的配对或名额
  grounded_uses.py        从静态操作和读数位置取回调用上下文，合并重复证据
  grounded.py             给有明确编辑的关系预留名额，为其余公开效果补全最小对照，绑定作者输入
  contrast_design.py      组织互补输入和观察，排序十项待检验的问题，检索对应的上游用例
  verification_history.py 取相邻验证版本的改动形态和任务模型作出选择时共同出现的源码符号
  oracle.py               Step 2：严格盲态 base_commit 预执行契约推理
  review.py               Step 3：三原则存在量词审校 Gate
  collection.py / blobs.py / trace_guest.py / python_cache_guest.py / trajectory.py / history.py / baseline.py
  material_combinations.py / recover_materials.py / program_search.py / validation_use.py / ...
  guest_evidence/         Go 宿主内嵌语言证据检索
  semantic_selection/     上游跨语言关系选择

research/v6_host_graft_20261206/
  case_inputs.py                区分构造期的交付版输入与冻结后的双侧运行证据
  p0_regression.py              Step 0 (P0) 0-LLM 基线回归检测与重建基线收据落盘
  evaluation.py                 按原契约序号配对双侧结果，分别汇总全部确认、主项和 P0
  rescore_v121.py               从归档原始请求、响应及执行收据重算 v12.1
  adjudicate.py                 绑定人工同因证据，按交付实例和缺陷去重
  exp_runtime.py                隔离执行、同一脚本的基线观察复用与模型调用记账
  run_zero_llm_graft_exp.py     端到端三阶段实验驱动（P0 -> Step 1 -> Step 2 -> Step 3 -> 冻结后 reference 评测）
  run_minimal_oracle_replay.py  冻结构造集上的 Step 2 回放（显式指定 --construct-dir）
  run_slim_review_replay.py     Oracle 报警上的 Step 3 离线重放入口（支持 base_anchor 复用）
```

## 实验与冻结记录边界

- 算法实现严格留在 `src/eviweave/`；批量调度、数据选择、P0 基线回归编排与冻结后 `reference` 评测留在 `research/v6_host_graft_20261206/`。
- `results/` 下的历史冻结实验目录保持只读不改写；每次新实验写入新的独立输出目录。

下游探针使用独立可写容器，只读 Git 查询可共享。Oracle 看不到交付事件、参考事件和构造者填写的推断性说明。主流程只在冻结后运行参考端。离线回放从同一目录绑定候选、脚本及两侧原生事件，由实验层向模型投影对应输入。这个约束针对模型可见内容，历史元数据文件本身包含双侧信息。

同一谓词的交付失败与参考通过只表明执行差异。逐条人工归因及其与 benchmark 同因的证据放在算法包外，参见[评分说明](../../research/scoring_fixes_20261212/README.md)。构造阶段的分预算实验由 [construct_projection_20261212](../../experiments/behavioral_masking/construct_projection_20261212) 按批次分别生成、冻结、双侧回放和核验，详见[实验记录](../../research/construct_projection_20261212/README.md)。
