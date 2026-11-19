# 用什么标准从证据组合里选十对

固定最新 88 条轨迹的 1,023 个候选。重新核验候选后，现行方法的前十仍为 **125/132**。一种对照能覆盖 **126/132**，但前五只有 99 项，现行为 101 项。选足十对时的材料覆盖和尽早交出充分组合，需要分别衡量。[全量排序对照](../../results/behavioral_masking/20261119_selection_criterion_n88_r01/summary.json)

## 候选从哪里来

一对证据由 Agent 为任务留下的验证证据 A 和能补充该验证的证据 B 组成。先以同一操作、参数或源码读写关系查找可配对的 B，这是**通用检索**。通用检索按组合能多提供哪些验证用法选出 840 对候选。其中 276 对的 B 是源码声明、调用方或回调实现，其余包含仓库测试、临时脚本和实际输入。[通用检索入口](../../scripts/search_material_portfolio.py#L59) · [证据种类统计](../../results/behavioral_masking/20261119_selection_criterion_n88_r01/summary.json)

**定向检索**利用特定的代码或执行关系提出另 183 对候选。其中 102 对来自 JavaScript 或 TypeScript 的源码声明匹配。例如，SuperJSON 历史测试 A 观察 `serialize` 返回的 `json.stack`，编译器绑定的调用和字段访问可以定位到提供这个值的仓库源码 B。「源码组合」在原演示中指的正是这条定向检索的输出。其他定向检索也可以找到历史测试或实际输入。检索来源和 B 的材料类型是两个维度。[声明匹配实现](../../scripts/search_javascript_materials.py#L95) · [SuperJSON 候选的来源](../../results/behavioral_masking/20261119_source_dependency_generalization_n88_r02/cohort/cases/S070/portfolio/cases/S070/rankings.json)

历史测试的具名运行记录用于核实提取到的测试版本及其准备代码，也可以帮助确定一条回调配对该使用哪版 A。这是历史证据的恢复和归属。S083 的覆盖增益归到这一步。[S083 的版本核验](../source_dependency_search_20261119/README.md#为什么单独增加源码候选仍然不够)

## 现在有两个决定

通用检索根据新增验证用法产生一张候选名单。两种字段表示共用同一个覆盖增量准则，再合并名次。最终选择保留这张名单的次序，将定向检索提出的候选按 A 所在的验证程序分组。先比较各组第一对，再比较各组第二对。同轮优先选源码与附件总字节数较少的组合，每个 B 最多入选一次。因此，最终这一步有验证用法、按测试分组和材料大小三个不同依据。源码声明候选直接参选，当前选择器使用它的分组顺序。[基础计分函数](../../src/eviweave/uniform_material_selection.py#L1084) · [最终选择器](../../src/eviweave/material_rank_fusion.py#L7)

## 固定候选池的八种取法

| 最终选择规则 | 前 1 | 前 5 | 前 10 |
|---|---:|---:|---:|
| 现行选法，按同一套补审证据计分 | 38 | **101** | 125 |
| 只把通用候选的队列改为短证据在前 | 9 | 61 | **126** |
| 固定上一行选中的十对，恢复现行顺序 | 34 | 99 | **126** |
| 定向候选合成一组，组内短证据在前 | 38 | 95 | 121 |
| 保持现行顺序，允许同一 B 多次入选 | 38 | 100 | 122 |
| 所有候选均按验证程序分组，组内短证据在前 | 9 | 55 | 118 |
| 所有候选按字节数从短到长 | 9 | 44 | 116 |
| 通用候选优先占满名额 | 29 | 70 | 90 |

上表的数值是在 132 个缺口中，至少一对入选证据已经核验充分的项数。算法先选名单，再读取核验证明。88 条轨迹中 58 条的所有候选已经入选，只有 30 条的候选数超过十对。整池已有充分性证明的缺口共 126 项。其余替代候选的未知充分性仍可能提高表里的数值。[各轨迹的候选数](../../results/behavioral_masking/20261119_selection_criterion_n88_r01/candidate_counts.json) · [逐缺口结果](../../results/behavioral_masking/20261119_selection_criterion_n88_r01/per_gap.csv)

按长度重排通用队列，把原来排在十对之外的 S023/G3 提到了第 9 位。这个对照一度看起来会丢掉 S030/G1 和 S081/G4。重新读实际入选的 A+B 并在提交版上接通两对证据后，确认两项都保留。S030 的 B 提供畸形 multipart 输入，A 提供流式读取及同一个 Response 的状态检查。S081 的 B 提供不会立即执行的定时器替身，A 提供中止后的测试结束事件和输出观察。新证明也计入现行选法，S030 原本的第 1 对现在获得确认，因此现行前一名从先前的 37 修订为 38。[两对材料及五项要求](../../results/behavioral_masking/20261119_selection_criterion_n88_r01/reviewed_pairs.json) · [执行观察及源码摘要](../../results/behavioral_masking/20261119_selection_criterion_n88_r01/observations/summary.json)

SuperJSON 解释了为什么限制重复 B 在现有算法中有用。允许重复时，前六对都使用同一个短 B。它们主要提供类型标记或过滤类名的证据，挤掉了能观察同一段堆栈上路径缩短与内部帧过滤的组合。B 的身份只能识别材料重复。一份 B 附着到两个不同的操作或消费位置时，两个组合仍可能提供独立的行为证据。[SuperJSON 两种名单](../../results/behavioral_masking/20261119_selection_criterion_n88_r01/orders.json)

## 用一种行为依据比较所有组合

候选的价值应由它能补出的**具体行为对照**来衡量。一个对照需要记录三件事。A 的哪次操作及结果是目标，B 提供了哪项不同的条件或观察，以及源码中哪条连接说明这项差异作用在 A 的同一个输入、对象或结果上。例如，SuperJSON 的目标是 `serialize` 返回的 `json.stack`。路径缩短和内部帧过滤必须处理同一段堆栈，输出里才有机会区分这两项效果。多个测试提供这一对照时只增加一次覆盖。同一 B 能接到不同的操作和观察并提供不同对照时，可以各自贡献覆盖。

可以让通用检索和定向检索交出相同结构的对照及源码位置，由一个增量覆盖规则选十对。每轮优先加入能提供尚未覆盖的对照的组合，证据大小用来处理增量相同的情况。现有的代码字段支持还不齐全，定向候选目前主要以来源、A/B 身份、测试分组和字节数进入最终选择。这个共同的行为表示仍需在同一候选池上单独验证。当前实验支持保留验证用法作为较早名次的依据，也显示十对的成员选择还有可测量的改进空间。

## 复算

下面的命令复用已核验的两对替代证据，输出到新目录。评估记录只参与打分。

```sh
R=results/behavioral_masking
.venv/bin/python -B research/selection_criterion_20261119/study.py \
  "$R/20261119_source_dependency_generalization_n88_r02" \
  "$R/20261119_remaining_nominations_n7_r02/review.json" \
  /tmp/eviweave-selection-criterion-repeat \
  --additional-reviews "$R/20261119_selection_criterion_n88_r01/reviewed_pairs.json"
```
