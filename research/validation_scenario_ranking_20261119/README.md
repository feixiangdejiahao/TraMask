# 按组合后的验证场景排序

现行验证用法排序已经支持一个核心思路。每增加一对证据，要看它提供了哪些前面几对尚未提供的验证用法。在同一候选池里，把通用候选改成按证据长度排序，前 5 对可支持的已核验缺口从 **102 降到 62**，前 10 对则从 **125 变为 126**。验证用法更容易把充分组合提到前面。[现行排序的单项消融](../../results/behavioral_masking/20261119_validation_scenario_ranking_n88_r01/baseline_ablation.json)

## 两种方法在数什么

现行方法会记录 A 已有的用法，也会比较 A 和 B 在同一操作上的整组上下文。整组上下文已经包含输入、准备步骤和观察，所以两个条件一起出现的信息可以进入计分。它还计入有源码支撑的连接。最终选十对时，定向检索找到的组合按 A 所在的测试分组，和通用候选一起入选。[上下文比较](../../src/eviweave/uniform_material_selection.py#L904) · [计分项](../../src/eviweave/uniform_material_selection.py#L996) · [选择十对](../../src/eviweave/material_rank_fusion.py#L7)

新方法先把 B 提供的条件或观察接到 A 的具体位置。用接好后的操作、共同生效的条件、观察对象和观察阶段组成一条验证场景。若两份不同来源的 B 都能让同一个 SuperJSON 实例启用栈输出，并在同一次 `serialize` 后读取 `res.json.stack`，它们支持同一场景。每轮选择能增加最多场景的一对。若同一份 B 可以接到两个位置，分别产生不同的场景，两对都可以得分。得分相同时优先选证据较短的一对。[场景提取](../../src/eviweave/validation_scenarios.py#L122) · [选择算法](../../src/eviweave/validation_scenarios.py#L202)

## 固定候选的排序实验

88 条轨迹共 1,023 对候选。80 条轨迹有按原口径评估的缺口，共 132 项。表格数值是在该名额下，有至少一对已核验充分证据的缺口数。排序完成后才读核验记录。同一缺口接受任一充分组合。整池已有充分性证据的缺口共 126 项。[逐缺口结果](../../results/behavioral_masking/20261119_validation_scenario_ranking_n88_r01/per_gap.csv) · [已核验组合](../../results/behavioral_masking/20261119_validation_scenario_ranking_n88_r01/known_proofs.json)

| 选择规则 | 前 1 对 | 前 5 对 | 前 10 对 |
|---|---:|---:|---:|
| 现行验证用法及最终选择 | **38** | **102** | **125** |
| 用相同的提取结果，按改动前和改动后的一组对照计分 | 13 | 50 | 115 |
| 改按组合后场景计分 | 12 | 50 | 115 |
| 组合后场景计分，扣除历史执行推定已覆盖的场景 | 12 | 49 | 115 |
| 上一行同分时沿用现行优先级 | 16 | 91 | 123 |
| 扣除历史场景，并限制同一 B 只用一次 | 12 | 50 | 116 |

第二、三行只改变一条评分记录的定义，两行都采用同一个提取器和选择公式。按结果计分使前 1 对能支持的缺口数从 13 降到 12，前 5 和前 10 的数量相同。现行完整方法和这两行的差距也来自提取能力。新方法的场景投影平均每条轨迹 1.12 秒，中位数 0.44 秒，计时包括加载归档、恢复操作和识别历史场景。计时和覆盖均从固定候选开始。[完整结果与时间](../../results/behavioral_masking/20261119_validation_scenario_ranking_n88_r01/summary.json)

## 哪些充分证据失去优先级

1. **场景提取漏了可用组合。** 308/1,023 对候选得到至少一条场景。126 个已找到充分组合的缺口中，33 个至少有一对充分组合得到了场景分数。一对证据得到分数，表示能够提取某种场景，场景仍可能偏离该缺口。在纯场景排序前十失去已核验支持的 11 个缺口中，现行方法选出的充分组合均没有得到场景分数。
2. **SuperJSON 的 S070/G3 展示了缺少的连接。** A 里有临时测试、输入栈和观察 `serialize` 结果的位置，B 的源码片段提供路径缩短和内部帧过滤。两项设置要由同一次序列化应用到同一段堆栈。投影器能描述较直接的参数替换，却没能从这个跨模块调用提取两项设置共同生效的场景。两对已有充分性证明的组合均失去了场景评分。[原材料核验](../../results/behavioral_masking/20261117_deterministic_defect_repair_n88_r01/joint_behavioral_independent_validation_r02/report.md) · [本轮 S070 的排序和场景数](../../results/behavioral_masking/20261119_validation_scenario_ranking_n88_r01/cases/S070.json)
3. **相同的静态用途还不足以扣除历史覆盖。** 历史检查从原始 Mocha 记录确认了 18 个具名测试版本通过，再静态推定其中的 62 条场景。其中一对 Testem 的证据被扣成零分。这里的场景记录了配置或 Reporter 对象被谁消费，缺少最终 TeamCity 输出的检查。直接扣分会把配置对象用法和最终行为等同。这一扣分的总体效果很小，前五少支持 1 项，前十相同。[S081 的排序和场景数](../../results/behavioral_masking/20261119_validation_scenario_ranking_n88_r01/cases/S081.json)

对最接近现行结果的变体，检查了三个原充分组合退出前十的缺口。S072 确认另一对证据也充分。A 的 Error 经同一个实例往返，B 给出 `includeCauses: 'direct'` 对应分支和带 `cause` 的 Error 构造。把构造嵌套一次即可准备所需的输入链。这一证据在现行为第 4 对，在对照为第 10 对，双方都计入。S070 和 S081 暂未在这组变体的前十找到充分替代。这些数字以已核验组合为准，其他候选的充分性仍可能改变覆盖数。[逐对补审](../../results/behavioral_masking/20261119_validation_scenario_ranking_n88_r01/reviewed_replacements.json)

论文可以把当前排序解释为在有限名额内覆盖多种有证据支撑的历史验证用法。按最终场景合并等价组合是一个更直接的目标。本轮实测显示，当前提取器尚不能用这个目标给各种跨操作组合统一计分。

## 复算

结果目录中的 `pairs/` 保存确切的 A、B 正文和源码附件位置。提取时的 1,023 个组合身份、候选名单和最终前十与归档一致。场景投影读取归档中的源码版本和已有运行记录，结果写入新目录。

```sh
R=results/behavioral_masking
ARCHIVE="$R/20261119_source_dependency_generalization_n88_r02"
STUDY=research/validation_scenario_ranking_20261119
RUN="$R/20261119_validation_scenario_ranking_n88_r01"
WORK=$(mktemp -d)

.venv/bin/python -B "$STUDY/project_and_rank.py" \
  "$ARCHIVE" "$RUN/pairs" "$WORK/cases" --workers 8
.venv/bin/python -B "$STUDY/score.py" "$ARCHIVE" "$WORK/cases" \
  "$R/20261119_remaining_nominations_n7_r02/review.json" \
  "$R/20261119_selection_criterion_n88_r01/reviewed_pairs.json" "$WORK/evaluation" \
  --audit "$RUN/reviewed_replacements.json"
```

`collect_pairs.py` 可用原实验的依赖环境重新提取这些输入。单项消融复用[上一轮的选择规则](../selection_criterion_20261119/study.py#L55)，使用本轮所有已核验组合计分。
