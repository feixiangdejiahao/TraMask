# EviWeave 现行证据组合流程

`python -m eviweave combinations` 可从已验证提交状态的 replay 清单恢复 Agent 验证程序、历史输入和仓库源码，查找 A+B 候选并选出每条轨迹的前十对。命令行输出包含每对证据的源码位置，以及入选证据实际引用的消费上下文。[使用说明](../../src/eviweave/README.md)

## 88 条轨迹的复跑结果

| 每条轨迹保留的组合数 | 获得充分证据的缺口 |
| --- | ---: |
| 前 1 对 | 38 / 132 |
| 前 5 对 | 102 / 132 |
| 前 10 对 | 125 / 132 |

从 replay 清单重跑得到 1,023 对候选和 848 对入选组合。132 类缺口的覆盖状态和首次获得充分证据的名次都与归档一致。85 条轨迹的入选证据及顺序相同。S004 和 S005 的入选端点相同，恢复记录有差异。S066 的第 9、10 对更换了验证证据 A，当前恢复把旧版本的工厂内测试视为模板。使用完全相同的恢复输入时，88 条的候选、名次和入选材料均与归档逐项一致。[逐缺口复跑对照](../../results/behavioral_masking/20261119_eviweave_integration_n88_r01/per_gap.csv) · [固定输入复核](../../results/behavioral_masking/20261119_eviweave_integration_n88_r01/frozen_input_check.json)

从已有 replay 清单读入到写出证据，每条轨迹中位耗时 26.72 秒，平均 59.68 秒。[逐条耗时及输出核验](../../results/behavioral_masking/20261119_eviweave_integration_n88_r01/per_case.json)

## 核验口径

首先在与原实验完全相同的恢复输入上比较候选名单、最终名次和入选证据正文。随后从 88 条原 replay 清单重新恢复材料并走完整入口。模型和人工标签不参与候选生成或排序。得到名次后，用已核验的任一充分组合计算缺口覆盖。[现行排序的缺口核验](../../results/behavioral_masking/20261119_validation_scenario_ranking_n88_r01/known_proofs.json)

同一份证据在两次恢复中可以被分配不同的本地载体编号。比较充分性时，忽略这两个编号字段，要求源码身份、正文、范围、附件和执行引用一致。逐缺口表同时记录按完整标识匹配的名次，便于区分编号变化和实际证据变化。

## 独立审查

独立 Codex 审查覆盖功能、维护成本、效率和实验输出。主线核对后修复了三类问题。

- 保留不可解码文件的原始引用和失败原因。Go 包名被局部变量遮蔽时，按词法绑定判断实际调用的对象。Go 字符串解码失败后仍处理同一轨迹中的其他证据。
- 共享保存入选证据引用的执行上下文和所需源码片段。恢复先读版本目录再按需读取正文，排序复用已经建立的端口表示。
- 通用评分、定向检索和恢复逻辑统一由包内实现。旧批处理脚本负责选择输入、调度和保存实验文件。根目录声明 TypeScript 版本，Go 字符串解码器随源码提供。

EviWeave 测试套件共 2,451 项通过。

## 复算

```sh
R=results/behavioral_masking
A="$R/20261119_source_dependency_generalization_n88_r02"
P="$R/20261119_validation_scenario_ranking_n88_r01"
S=research/eviweave_integration_20261119
WORK=$(mktemp -d)

.venv/bin/python -B "$S/rerun.py" "$A" "$WORK/replay" \
  --reviewed-pairs "$P/known_proofs.json" --workers 14
.venv/bin/python -B "$S/compare.py" "$A" "$WORK/replay" "$P" "$WORK/report"
.venv/bin/python -B "$S/rerun.py" "$A" "$WORK/recovered" \
  --recovered --reviewed-pairs "$P/known_proofs.json" --workers 14
```

运行 TypeScript 分支所需的编译器可由 `npm install` 安装，或通过 `--typescript` 指定。原 replay 输入由已归档实验提供。复算输出写入新目录，每条任务的时间从读取 replay 清单到写出入选证据为止。
