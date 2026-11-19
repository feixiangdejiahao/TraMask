# EviWeave 算法演示

[打开中文版](index.html) · [Open the English version](index.en.html)

全流程图使用 SuperJSON 案例。旧测试检查没有权限时是否省略堆栈。新测试希望在同一段堆栈上同时检查路径缩短和 Node 内部帧过滤。沿主按钮或左右方向键逐步浏览，也可以直接点击流程图中的节点。

| 页面 | 图中展示的决策 |
| --- | --- |
| [01 收集证据](index.html#talk-recover) | 时间轴跟踪已删除的临时测试 A，以及后来写入、单独运行并随提交保留的测试 B。 |
| [02 确定证据 A](index.html#talk-host) | 根据编写和执行记录确定 A，再把需求和补丁指向的调用归到对应验证用例。[English](index.en.html#talk-host) |
| [03 切片与角色](index.html#talk-slice) | 围绕调用向前找设置和输入，向后找返回值的用途。保留源码后，用四色标注设置、输入、操作和观察，并定义这些角色如何一起构成一次操作用法。 |
| [04 寻找证据 B](index.html#talk-pair) | 从 A 的实际调用和观察出发。点选历史用例可核对同一调用和用法差异，点选源码中的两处 `stack` 写入可比较它们到达哪个返回结果。最后并列展示两份 B 的切片范围，并提供两个其他轨迹的实验例子。 |
| [05 形成组合](index.html#talk-compose) | 两类配对都展示 B 提供的条件、它们接到 A 的位置、同一次调用要检查的结果。完整切片用四色区分角色，用虚线定位对齐位置和可组合条件。点开观察时点可对照回调内与调用返回后的检查。「可能的测试」保留 A、测试草稿、B 三列，可切换两份 B 及其提供的条件。 |
| [06 筛选证据组合](index.html#talk-rank) | 用 A、B 的 SuperJSON.serialize 调用解释一条用法和一条对照。逐轮界面展示实际选中的两对证据，也可跟踪同一个待选组合如何随已有覆盖重算得分。精简评分复算的第 8、10 对分别提供了目标缺口所需的证据。[English](index.en.html#talk-rank) |
| [07 实验结果](index.html#talk-results) | 从恢复证据到入选组合逐步呈现 88 条轨迹的每案平均值和总数。流程图可切到 SuperJSON 单案，下方显示前 1、5、10 对的缺口覆盖与耗时分布。[English](index.en.html#talk-results) |

算法页可以展开与当前画面对应的 algorithm2e 伪代码并下载 LaTeX 源文件。原来的 `#step-1.1` 至 `#step-8.5` 仍可直接打开。中英文 HTML 均可单文件离线使用。

时间轴上的 B 是提交保留的 `registerErrorStackProcessor runs after serialization steps`。这条测试与 A 形成过同 API 候选。精简评分复算中，第 8 对把同一份 A 与跨 API 搜索得到的源码 B 配对。要判断两项堆栈处理能否共同生效，还需生成断言并运行新测试。[S070 逐轮得分记录](../../results/behavioral_masking/20261119_pre_oracle_evidence_search_n88_r01/cohort/cases/S070/native/cases/S070/control_ranking.json.gz) · [排序精简复算](../../results/behavioral_masking/20261119_declaration_ranking_effects_n88_r01/cap_control.json)

07 对应 88 条轨迹的最终全量结果。流程图的 A 是符合资格的 Agent 验证证据。入口按 A 内由 issue、补丁名称或源码调用链定位到的调用位置计数。B 按基础搜索中能与至少一个 A 配对的不同证据计数。同一个 B 可以出现在多组候选中。基础搜索和补充检索的候选按完整 A+B 去重。平均值为总数除以 88，包含零入选组合的轨迹。[逐案阶段数据](../../results/behavioral_masking/20261119_pre_oracle_presentation_counts_n88_r02/stage_counts.json)

第 06 页展示 SuperJSON 的排序复算，源码声明候选每条最多十对。第 07 页的全量运行将符合声明匹配条件的源码组合全部交给最终选择，共有 1,023 个不同候选，最终入选 848 对。按最新的证据补审，现行排序的前 1、5、10 对分别为 132 个缺口中的 38、102、125 个提供充分证据。[全量运行方法](../source_dependency_search_20261119/README.md) · [最新逐缺口结果](../../results/behavioral_masking/20261119_validation_scenario_ranking_n88_r01/per_gap.csv)

两份 HTML 均内嵌步骤数量、缺口核验和逐任务耗时。计数程序使用冻结的最终源码重算匹配端点，并核对实际运行记录中的程序顺序、配对编号和入选名次。耗时来自全量运行与回调规则复核后的三条重跑，平均 52.43 秒，中位数 19.56 秒。复算结果写入新的输出文件。[计数程序](study_counts.py) · [最终逐任务耗时](../../results/behavioral_masking/20261119_setup_receipt_refinement_n3_r02/per_case.csv)

```sh
.venv/bin/python research/eviweave_journey_20261116/study_counts.py \
  results/behavioral_masking/20261119_source_dependency_generalization_n88_r02 \
  results/behavioral_masking/20261119_setup_receipt_refinement_n3_r02 \
  /tmp/eviweave-study-counts.json \
  --reviewed-pairs results/behavioral_masking/20261119_validation_scenario_ranking_n88_r01/known_proofs.json
```

## 2026-11-16 历史演示

- [原中文版](s070.20261116.zh.html) 与 [原英文版](s070.20261116.en.html)：S070 SuperJSON 的 12 阶段交互演示，可通过页面右上角切换语言。英文版包含正文、图内标签、动画说明、证据弹窗和模型输入示例；原始源码与实验记录保留原文。
- 顺序为：问题 → 官方失败对照 → 组合缺口 → 历史材料恢复 → 真实实现流程 → 行为切片 → 检索 B → 角色对齐 → 提取修改 → 组合骨架 → 排序 → 模型输入。官方失败对照位于 02，排序位于 11。
- 04 展示 A/B 的文件存在区间和删除后的历史保留；时间轴与源码联动，横轴为真实步号 s3–s79。11 用真实排序记录展示关系增量、目标间收益递减、两种视图的排名融合，以及前 k 包的显示截取。
- 05 用四步围绕 A 展示：收集验证程序 → 提取任务线索 → 连接源码中的配置与操作 → 形成组合候选。主页面只展示帮助理解算法的源码与关系图；函数名、源码范围、去重规则、完整计数与运行排名放入“查看实现与运行记录”。
- 本页 A 已被真实流程恢复并保留，操作索引匹配到 51 份补充材料，但未入该次全任务的前 20 包。06–11 固定 A 和两个历史文件展开局部示例。原先的 `frames → 类型 → 字段 → 七个测试 → A` 页面预选链已删除。新增内嵌记录保留真实候选标识、源码范围、检索结果与前 20 包；原有 `s070Evidence` 不变。
- [文件整理案例 s050.html](s050.html)：本次旁支的六屏汇报版，展示从临时验证脚本到组合材料的全过程。
- [S050 数据来源与复现说明](S050.md)：真实源码、参数提取记录、候选排名及演示范围。

三个 HTML 都可离线打开。中英文版分别通过 12 页、45 个动画状态、182 项候选/轮次收益分解及 6 档预算检查；内嵌原始证据逐字保留。本次未完成浏览器截图复核。S050 页面保持独立。
