# EviWeave 原型架构

本方案对应[设计稿的步骤 A–L](../../research/eviweave_design_review_20261030/README.md)。当前 A/B/D/F/G 与行为比较已连接：A 保存历史版本及实际输入输出，B 提供可回读材料，D 选择匹配点，F 在对应历史执行环境中恢复依赖，G 为同一源码图补充角色、条件和可能的状态关系；`compare` 从正式切片直接构建聚类查询，`align` 对具体成员进行端口对齐与差异提取。局部编辑和有限约束连接仍为 Pilot API，后续组合测试生成尚未接通。

## 当前代码

`combinations` 从 A 的清单恢复材料。`recover_materials` 先建立版本目录，验证载体识别和源码选择分别按需打开正文。`program_search` 把相同操作及源码连接交给 `validation_use`，用同一增量覆盖准则比较两种字段表示。`material_combinations` 加入通过具体供给或观察关系找到的补充候选，再按验证程序分配最终名额。实验的队列调度、表格汇总与人工核验均由包外的研究脚本完成。

```text
eviweave/
  __main__.py             collect / history / targets / slice / compare / align / combinations / baseline 命令行
  recover_materials.py   从清单恢复验证程序、选定源码正文和实际执行归属
  validation_use.py      共享配对域上的源位置端口与字段接入评分
  material_combinations.py  基础与定向检索的证据选择、最终名次和原文输出
  javascript_combinations.py  通过 TypeScript 绑定关联临时测试及提交源码
  guest_evidence/        Go 宿主中的内嵌语言输入、绑定和观察
  artifacts.py            JSON 读写、内容标识
  replay/                 可独立运行的轨迹重放
    __main__.py           python -m eviweave.replay
    core.py               原始输入 → 按序执行 → checkpoint → 提交状态比较
    trajectory.py         ATIF 工具调用、观测与提交边界
    container.py          Docker 会话、命令执行、复制、checkpoint
    command_guest.py      容器内运行命令，记录输出、返回码、超时
    state.py              提交状态比较的宿主侧入口
    state_guest.py        独立构建 base + patch，比较 HEAD / index / 文件
  collection.py           步骤 A：版本、历史执行关联、当前测试清单
  blobs.py                内容寻址分块、版本回读与采集间共享
  trace_guest.py          容器内系统调用观察：实际文件版本、进程、管道、输入输出
  python_cache_guest.py   在原 Python 环境中比较保存的源码与普通/pytest 字节码
  trajectory.py           历史材料、执行动作、版本状态及输入输出依赖闭包
  history.py              A 材料读取、B 三字段记录及原文回读
  source_text.py          Python 声明编码与其他 UTF-8 源码的解码
  targets.py              步骤 D：A/B 适配、编写来源、入口输出和源码回读
  anchors.py              D 共用的语法解析、名称与位置匹配
  retrieval.py            D 选择：历史范围、来源过滤、helper 与同源码依赖连接
  pre_slice.py            D 共用语法支持：来源绑定、helper、案例范围与模板标识
  pre_slice_queries.py    D 共用查询：issue/Patch 角色、词频和编写来源保护
  evidence.py             F：单一源码版本的 CFG、定义/对象状态依赖和局部切片
  slice_frontier.py       F：调用/源码输入端口、依赖末端、验证测试分组及源码语法保留
  material_entries.py     F：独立材料入口、成员附件及按执行共享的实际 IO 连接
  slicing.py              F：历史版本绑定、跨文件/helper/hook 切片及 D→F 批量入口
  slice_behavior.py       F→G：共享行为索引、条件性调用/效果绑定、执行材料候选及无损图存储
  behavior.py             G：表达式端口、定义版本、共享单元、条件/顺序与显式和可能的读写
  regions.py              G Pilot：精确语法区域、语句集合及内嵌Go/JSON坐标
  relations.py            G Pilot：定义→操作→结果/观察的局部关系
  alignment.py            H Pilot：按角色查询候选、语法差异及显式未解关系
  relational_alignment.py H Pilot：同操作输入端口对应、切片内关系差异及共享候选域
  alignment_templates.py  H Pilot：调用归一化、报告句柄投影及保留具体成员的参数模板
  port_admission.py       H Pilot：端口依赖见证、字段角色、消费者状态及参数关系准入
  behavior_deltas.py      H Pilot：固定准入后的端口局部差异、参数域与最小编辑模式
  behavior_clusters.py    H Pilot：公共骨架、相关条件行、数量谓词基和依赖关联查询
  cluster_binding.py      H Pilot：具体成员与原文回取、联合条件支持、切片内事实和待补上下文
  relation_edits.py       H Pilot：端口局部修改请求、共享接入表示、联合成员支持和有限代表选择
  validation_programs.py D/F Pilot：具名验证程序、可见依赖、hook 与 fixture 的原版本恢复
  source_recovery.py     B/F：实际读取的文件版本、可执行产物及其生产源码；原文池与独立测试发现范围分离
  source_task_entries.py D/H：Patch callable 与有源码绑定的调用路径；不以 issue 单词替代调用关系
  execution_input_ports.py H：无调用输入的实际消费者端口、具名测试附件和执行收据；源码与执行 JSON 分开
  program_search.py      H Pilot：程序条件投影、共同关系条件及预算内具体材料对选择
  program_bindings.py    H Pilot：Go、JS/TS 的词法变量归属；操作遍历仍使用函数范围
  program_source_facts.py H Pilot：操作输入中配置字段、JSX 属性和分支返回值的原位置条件
  program_relations.py   H Pilot：操作输入、观察、阶段及输入程序关系的有出处投影
  bound_region_grafts.py H Pilot 消融：保持已绑定值、公开根及观察的单参数消费上下文接入
  scope_region_grafts.py H Pilot 消融：已有词法作用域与局部消费位置的接入
  bound_supply_admission.py H 独立诊断：源码证明的首调用 formal 绑定恒等与类型未证的上下文 after-view
  embedded_root_ownership.py H Pilot 消融：嵌入输入的首消费位置归属；保留完整原投影
  material_rank_fusion.py  汇总同一验证用法准则的两种字段表示，按验证程序分配前十席位
  go_dispatch_registry.py  从索引赋值、函数声明和形参恢复 Go 注册表中的客体操作
  historical_condition_transfer.py  用同构造器、同操作的历史对照找到被丢弃返回槽的读取
  state_transition_pairs.py  将实际提交、订阅或回调产生的值与后序操作按来源连接
  callable_result_edits.py  在绑定到同一工厂的处理函数之间查找输入和具体观察差异
  embedded_input_dependency.py  将嵌入程序中的具名依赖连接到同一宿主输入端口与结果观察
  operand_relations.py  在验证程序之间识别单次回调修改和同参数的存在／缺失对照
  observed_consumer_differences.py  从 Go 调用方已消费的集合元素或模板函数表追到同一返回值的另一项可观察读取
  test_double_shapes.py   用模拟对象与真实实现的字段位置差异查找互补材料
  normalized_literal_transfer.py  沿已绑定的同一接口，把观察到的拼写转换与 patch 的字面量比较相连
  sibling_default_calls.py  比较同一接收者在同一输入上的两种构造，定位尚未使用的默认参数
  receiver_exits.py       关联正常路径的接收者状态观察与同一方法的异常消费位置
  input_example_pairs.py  在同一消费者形参的历史输入中查找分处两端的 issue 示例
  program_ranking.py     H Pilot：公开 issue/Patch 引导的联合条件覆盖与具体有向材料选择
  uniform_material_selection.py H Pilot：统一操作端口关系投影与具体材料包预算
  uniform_search.py      H Pilot：输入供给关系、源码调用与端口评分的连接
  source_declaration_links.py H Pilot：Go 模块身份、具名调用者及其声明依赖；import 常量声明附件
  python_source_links.py H Pilot：Python 导入与提交源码声明、被调用函数体和显式本地调用路径
  python_consumer_ports.py H：文件／stdin 输入经具名消费者到结果观察的有来源端口；共享 PythonSourceIndex
  source_return_ports.py H：从具体 Go 调用的返回槽恢复接收者消费声明、内嵌输入及共享返回值图
  go_call_sites.py       F/H：复用源码绑定的泛型调用描述、原始/闭合坐标与静态类型参数
  material_behavior.py  F→H：原版本共享图、材料所属事实与边界、H 原坐标及 helper 实参／形参引用
  returned_consumer_proposals.py H：将 B 实际提供的接收者／返回依赖接到 A 的具名返回槽；主搜索及两个选择视图复用
  source_return_shapes.py H：返回路径、局部绑定、外部声明及类型条件的共用正规化
  returned_value_projection.py H：已供应 factory/map/callable 的返回值、参数与捕获关系到具体消费者端口
  source_adapter_roots.py H Pilot 消融：沿已有源码路径将 adapter 归到实际调用拥有的公开根；默认搜索未接入
  source_rust_links.py   F/H Pilot：Rust 编译单元内 helper 闭包及公共调用端口
  rust_source_port_adapter.py H Pilot：将具名 Rust 调用路径挂回已有公开输入端口
  source_parameter_relations.py H Pilot：精确 Go Patch 状态中的参数转发、共同判断位置与输入偏移关系
  callback_material_closure.py H 表示 Pilot：已有 Go callback 输入关系的捕获变量、显式载体、读取位置和循环阶段；不推断生产激活
  go_fixture_bindings.py H 表示 Pilot：只读匿名 Go struct-slice 的逐行字段来源；动态值、写入和逃逸另存未解边界
  fixture_profiles.py   H 表示 Pilot：在原操作坐标上，用同一fixture行的字段来源替换循环聚合条件
  go_map_snapshots.py    H 表示 Pilot：原始Go读取位置之前的显式map键赋值、未知效果和历史来源
  input_contexts.py     H 表示 Pilot：闭合JSX输入树、原版本导入身份及真实父节点/子位置
  input_context_selection.py H Pilot：保留A输入子树的具体上下文接入，复用原CP关系身份
  context_graft_domain.py H 检索 Pilot：沿有来源的同名义子位置补充不同renderer间的材料对
  field_owner_roots.py  H 选择消融：按实际API/input-slot归并字段根，保留全部条件与字段来源别名
  material_opportunities.py H Pilot：源码中的单程序组合机会、关系多样性及统一材料包预算
  callback_source_relations.py H Pilot：验证程序的全局注入与提交源码中的回调、状态 guard、事件观察的具名连接
  comparison.py           正式 F 输入、行为索引复用、类级查询、具体成员对齐与差异输出
  value_recipes.py        H Pilot：保留字段键的值替换、闭合字面量来源归组
  local_edits.py          I/J Pilot：省略参数/准备字段及共同值独立分配的两个规则
  composition.py          I/J Pilot：有限关系行的约束连接与按需展开
  planning.py             切片接口特征、完整工作集排序、计划引用/顺序检查及组合提示
  snapshot_runner.py      replay 过程中读取测试、fixture、配置
  shell.py                heredoc、写文件、内联脚本与 runner 的语法识别
  invocations.py          调用范围、具名结果与测试定义的对应
  test_units.py           各语言测试的名称、位置、版本与 runner 类型
  execution.py            从 checkpoint 运行构建与测试命令
  baseline.py             将执行结果归属到选定测试
  issue_filter.py         B/C 筛选 pilot：原始历史窗口、词法候选和语义排序提示
  llm.py                  单次 DeepSeek 请求，保留原始响应和实际用量
```

依赖方向如下。箭头表示调用；replay 只调用传入的采集回调，不导入 collection。

```mermaid
flowchart TD
    CLI[CLI] --> C[collection：步骤 A]
    CLI --> B[baseline：原测试基线]
    CLI --> H[history：步骤 B]
    CLI --> T[targets：步骤 D]
    CLI --> F[slicing：步骤 F]
    CLI --> K[comparison：对齐、差异与聚类]
    K --> F
    K --> KC[behavior_clusters：类与成员]
    K --> KD[behavior_deltas：按端口地址比较]
    K --> KA[port_admission / relational_alignment]
    C --> R[replay：原轨迹执行]
    C --> P[shell / invocations / test_units]
    C --> O[trace_guest：容器内 IO 观察]
    C --> J[trajectory：历史版本与动作]
    F --> T
    F --> J
    F --> V2[evidence：局部依赖]
    B --> P
    B --> E[execution：checkpoint 上执行]
    E --> D[replay.container / state_guest]
    R --> D
    C --> A[artifacts：JSON 与内容版本]
    B --> A
    H --> A
    T --> H
    T --> P
    T --> V[retrieval：入口选择]
    V --> S[anchors / pre_slice：语法位置与范围]
    V --> Q[pre_slice_queries：查询与来源保护]
    T --> W[shell / invocations：命令内源码]
    H --> X[source_text：源码解码]
    P --> X
    R --> A
```

`replay` 仅依赖 Python 标准库、Docker、Git。直接复制整个 `eviweave/` 包后即可使用 `python -m eviweave.replay`，不会导入测试语法解析器、旧 Pilot 或模型 SDK。采集器使用 tree-sitter 等现有依赖。

`uniform_search.prepare_port_sources` 默认采用 `validation_input_roots='consumer'`，显式 `'internal'` 保留输入源码 root 投影用于对照。`validation_input` 内部操作仍保存为 `static_input_program_template`，原文、analysis 和端口事实保持可回读。固定端 A 只能通过真实 consumer 的端口贡献行为；输入源码中的 native 调用不能反向借 B 的任务根。B 的静态模板仍可给真实 A 操作供应条件，表示未来重绑定的材料，不表示 B 已执行。

这个边界同时约束各个 native 入口：输入源码不独立发起源码声明／callback／返回值恢复，不获得 native task entries，不产生 native 共享状态计划；`source_definition`、`source_caller`、`state_guard_observation` 重锚定也不能用 B 或附件的根授权输入内部的 A-call。完整原始连接保留为来源或 unrooted 记录。实际 recorded-file／Python source-bound consumer 行随后单独合并。consumer 到任务行为的语义仍须验证；一次 repository-linked 文件读取本身不能证明任务相关性。旧绕过的来源见[13 案消融](../../results/behavioral_masking/20261117_deterministic_defect_repair_n88_r01/validation_input_roots_n13_r01/report.md)，S059 的真实消费与反向借根证据见[独立诊断](../../results/behavioral_masking/20261117_deterministic_defect_repair_n88_r01/upstream_connection_independent_diagnosis_r01/report.md)。源码编辑字符串被误当嵌入程序的边界仍待另行修复。

`source_recovery.observed_source_uses` 区分打开观察与字节生产。首次观察既有 executable 不取得内容 producer；打开或属性观察中内容未变时沿原版本追溯。移动以及有完整范围的复制沿具名 source material 继承来源，零字节且目标未变的复制保留原来源。缺少移动前身、复制范围或只能证明部分复制时，原事件、版本和原因保留为 unknown；不把当前进程读过的配置当成 executable 的构建源码。`executable_content_transfers` 保存实际继承链；真正 write 即使产生相同字节也保留生成事件，其进程读取关系仍是来源近似，不是动态 taint 证明。

`program_search.search_program_pairs` 在提供 `observed_executions` 时，默认通过 `execution_input_materials(..., consumer_source_context=True)` 为实际具名 Go consumer 附入潜在源码上下文。具名 unit 仍由实际 `-test.run` 与 executable producer 源码版本绑定；闭包仅在 producer 的 captured snapshot 内复用声明、调用、实参及依赖解析，跟随跨包 helper、引用类型/常量/全局声明和 callback 内的静态依赖。它不改变原 primary、解析源码、普通端口事实、候选域或动态执行证明；registry/interface/外部 pkgload 等未解关系保存 raw 与 reason，不补入任意 init 或同名方法。低层 `consumer_source_context=False` 保留 receipt-only 材料消融，正式入口不增加配置层。三案固定 consumer roots 的独立材料评估见[源码上下文对照](../../results/behavioral_masking/20261117_deterministic_defect_repair_n88_r01/consumer_source_context_n3_r01/evaluation_on_r02/evaluation/reviews_independent_r01/comparison_off_on.json)：四类中 off 为 0、on 为 3，S088 的 Info/Size 材料仍缺失。

`run_material_budget_n88.py` 每 case 保存一次 `consumer_source_contexts.json.gz`；各预算与固定前缀目录链接同一张表。selected program 的 context 引用及新增 parts 均按原 source/ranges 回读，表中 parts 不重复存源码 text。`pilot_consumer_source_context.py` 显式固定两臂的 consumer roots，只覆盖低层 context 开关并读取正式 driver 的共享表；其他 controlled pilot 也必须显式锁定输入根和上下文开关，避免默认变更混入比较。

`relational_alignment` 当前对应 receiver 与实参，并比较构造、身份、条件和局部使用关系。结果值参与消费者查找，但跨切片结果端口与跨 API 对应尚未实现；对象归属、全局状态和内嵌语言结构仍有缺项。范围及实验结果见[端口与关系差异 Pilot](../../research/port_relation_pilot_20261104/README.md)。

`alignment_templates` 提供可选的比较共享实验，不把模板相同当成运行时行为等价。后续[88 条选择性检查](../../research/alignment_selectivity_20261105/README.md)确认：普通字面量抽象仍不足以缩小切片对，输出消费者和输入角色应进入对应；这些角色约束尚未接入完整 matcher。

`port_admission` 将这些关系接入新的 Pilot 候选域，补齐构造输入、嵌套消费者、guard、多返回值和消费者状态支路。双关系条件在 88 条上减少 70.8% 切片对；[剩余材料与替代组合检查](../../research/port_admission_20261105/README.md)分别记录材料可用性、生成与 P/R 执行。单切片局部编辑、多对材料组合、跨 API 与外部材料仍不能用同名操作准入代替。

`behavior_deltas` 单独研究准入之后的对应与差异共享。[固定准入的 88 条实验](../../research/behavior_delta_audit_20261105/README.md)只减少 1.49% 比较项；S041 的闭合对象替换可自动共享一个带参数编辑模式。它尚未接入默认生成流程，不把参数模板当作行为等价证明。

`behavior_clusters` 研究公共骨架与条件变体分开表示。原始成员及版本作为绑定域保存，事实 posting list 保留共同来源；数值谓词基只保持当前输入池的划分，运行条件不足时保留成员并细分。[聚类实验](../../research/behavior_clustering_20261105/README.md)将 88 条的骨架查询减少 96.50%，在 13 个已有可执行任务上复核材料能力；完整组合器与自动探针生成尚未接入。

`cluster_binding` 补充具体成员回取与条件域检查：显式指定源码上下文条件文件和切片内条件文件，按同一成员支持行求交，读取所选 view 的范围及明确附件。切片外依赖保存为具名 frontier；源码顺序与可能状态影响保留其静态含义。类成员展开是潜在域，不自动取得 Agent 验证材料资格或已建立的跨材料对象关系。同 A 多材料续接仍待实现。[覆盖补测与流程总结](../../research/optimization_synthesis_20261112/README.md)给出原候选保持、具体材料充分性和后续集成边界。

`relation_edits` 试验以局部关系修改组织搜索：源码位置或角色投影作为接入标识，来源条件提供修改描述，局部成员及实际材料限定代表的支持。`carrier_scope` 明确对照正文位置与关联切片范围；后者仅让同一已有验证程序视图中的 helper 继承资格，不开放孤立 helper 视图。具体输出保留实际位置、所选成员、未闭合条件和消费边出处；不将共享 profile 当作执行等价。现阶段没有首次跨 API 接入、多 B 续接或纯参数独立修改。该接口没有替换默认比较器；[17 任务 Pilot](../../research/relation_edit_pilot_20261112/README.md)分别报告共享计算、实际候选、材料充分性和请求相关性。

`validation_programs.recover_validation_programs` 直接从自动载体的具名源码恢复测试或脚本及同源码可见依赖；读取旧切片库不是取得 Agent 资格的前提。`program_search.search_program_pairs` 将这些程序作为实际材料单位，保存操作输入的定义来源、控制条件、历史观察和输入程序的保守语法特征。相同路径和闭包代码共享分析，每份候选仍选择一个明确源码版本。默认按每个操作的条件覆盖比例平方根之和选择材料对，每任务预算为 1,000；单程序重组另列。实验选择和调度在包外，不读取人工缺口或 Verifier。其 [25 类 Pilot](../../research/bounded_material_search_20261112/README.md)的同轮实际输出确认 22 类材料充分，尚未推导 oracle 或生成、执行组合测试。该 API 是材料搜索的研究入口，原 `compare` 接口继续保留。

JS 未知 callback 包装层与具体测试正文分开表示。纯包装层中的具名子测试保留原 wrapper、setup、作用域和 `unknown_registration_contexts` 源码引用，状态仍为 unknown；整个 suite 不再冒充一份子测试材料。Agent 与 repository 入口沿用相同状态。未能分开的多个注册正文记录 `multiple_named_registration_bodies_not_separated`，由 `material_roles` 排除出自然 A/B 域，原文和原因仍保留。factory 同一模板的多行参数共享一个源码体，不同模板不合成一个 B。经 helper 间接注册多个正文的边界检查仍待补齐，不能由直接 AST 检查推断全域成立。

`include_called_definitions=True` 是 `uniform_relations` 的显式候选域 Pilot，默认关闭。Go 源码索引在同一次 A 调用绑定中补出指向精确 submitted callee 的 `imported_operation_definition`，保留 receiver、源码版本、原调用范围和 closed-material UTF-8 调用范围；直接定义复用原声明闭包及真实 Go build gate，不加入全局 peer postings。它与原反向 caller 路线共存，不证明 callee 动态执行、模板注册已激活或源连接本身具有新行为。独立 driver `scripts/pilot_called_definition_edges.py` 固定 input roots/context，并额外剥除新增 Go definition-link 信用检查实际 offer；结果须区分 raw pair、zero-addition 后保留和前十入选，不能将 source-definition cells 计为研究覆盖收益。

`selection="task_relations"` 使用公开任务条款和 Patch 中的声明名称，引导带源码范围的输入条件、准备状态和观察差异。`program_ranking` 按目标操作及关系类型的加权覆盖比例选择，每个实际输出只有一个 host/donor 方向；`budget=100` 限制实际 A+B 数量，单程序内部候选另列。配置对象、JSX 属性及配置 getter 的分支值沿当前操作的输入来源进入比较；词法模式是检索依据，不是动态执行证明。恢复入口重新识别纯 Python 源码编辑器：其原文及排除原因保留，但不作为验证脚本独立发起查询。历史断言提供观察位置，正确 oracle 仍需后续推导。[100 对 Pilot](../../research/hundred_material_search_20261112/README.md)在同一运行保留 22/25 类充分材料，十任务实际输出共 1,000 个有向 A+B，单程序候选另列 576 个。

`selection="novel_relations"` 按具体目标上的新增条件计分，避免同一条件沿 helper 或观察调用重复获益。Pilot 调度器还将 `source_parameter_model` 交给搜索器：从完整新增 Go 文件或按 Git blob 匹配的 Patch 后源码中，追踪公开参数经透明赋值和已解析接收者调用到达的判断位置。两个 API 的参数到达同一判断位置时，可以优先迁移真实生产值的偏移表达式；容量等其他参数上的算术不会因此取得同一关系。每个入选关系保存生产者、参数槽、源码路径、范围和转发链。该规则目前是 Go 的静态可能关系，解析失败和未解调用另存。[源码参数关系实验](../../research/source_guard_guidance_20261112/README.md)保留实现、独立复核及负对照。

`selection="material_budget"` 将单程序内部重组与 A+B 组合放进同一个下游预算。复用程序解析树提取类型声明与实参种类、配置数值关系、CLI 实参身份、回调注册及记录参数调用等具名源码事实；按公开任务关联形成单程序队列。A+B 队列优先不同的目标关系，交替取两队列中的具体材料。单程序已经完整出现在所选 A+B 的一个端点时只占一个名额；每个实际包始终只有一个 A 和可选的一个 B。未入选程序保留在材料池中，不计入材料充分性，也不隐含进入 LLM 输入。`ranking_evidence` 与最终候选逐项具名对应，`initial_AB_ranking_evidence` 单独保存初始 A+B 排序依据，避免重复内嵌。此模式不读取人工类别，不推导正确 oracle；程序解析失败与未解源码关系保留原因。默认搜索模式不变，Pilot 需显式选择此模式。

该模式也接受提交版本的具名源码：`callback_source_relations` 从 A 中可见的全局状态注入和事件观察出发，查找读取相同全局属性、向同一注入函数发送已观察事件的注册回调。B 是包含回调的完整声明及其词法依赖，保留确切源码版本、字节位置和注册接口；局部遮蔽、覆盖赋值或解析失败不能建立确定连接。这些 B 仅沿已有明确连接进入候选，不加入普通同名操作索引。其关系与 Go 参数转发关系在同一排序中竞争，每个实际 A+B 仍计一个预算名额；源代码中的错误早退不是正确 oracle。

`selection="uniform_relations"` 是移除材料种类专门优先级的对照入口。它把 A-only 与具体 A+B 放进同一预算，复用操作输入及源码连接，并按操作端口上的关系覆盖选择。该对照的前十材料充分性尚未达到研究目标；实验中的语义条件、公共 issue 查询和完整供给关系排序仍保存在包外，不能把它们的局部效果当作默认搜索器的效果。

该选择器不把关系集合与 A-only 完全相同、且成本不小于 A-only 的 A+B 加入排序队列；A-only 未入选时在相同收益下优先，入选后该 A+B 的收益为零。这只保留既有排序结果，不声明两份源码语义等价，也不删除完整材料。统计分别给出原始 A+B 域和实际入队数量，避免把排队压缩当作候选生成成本的同比下降。

`callback_material_closure` 是独立的表示检查接口，调用方传入同一次解析的 Go 节点、绑定和已有 `callback_shared_input`。它收集捕获变量声明、callback 字段写入、显式字面量或单定义别名到调用实参的连接，以及每个读取和观察相对于循环的位置。共享可变单元与每次读取分别建实体。`material_carrier_status=closed` 仅说明这段材料能沿支持的语法到达调用实参；生产 callback 激活、读写时序、其他捕获及工厂实例流仍有明确未解边界。它不新增评分项，也没有接入组合生成。

统一选择器的 `context_scope=port/role` 是完整 `context_pair` 的表示消融：逐槽比较，或共同保留输入各槽、接收对象与观察三个语法角色内的条件。所有因子共用原 frame 预算；跨因子条件对应仍在原文和投影中，但不再区分评分项。`receiver` 并不代表全部 setup。默认仍为完整上下文，不能把这种近似分组当成程序行为等价。已有结果和后续运行从[固定十八任务材料预算索引](../../research/material_budget_pilot_20261115/README.md)进入。

`go_fixture_bindings.fixture_bindings` 复用调用方的 Go AST，沿真实 range value 的词法绑定，为每个支持的 struct 行建立字段读取→原初始化值的环境。消费字段必须为 ground scalar；同一行的输入与历史观察共同绑定，不从别行补值。确证属于 `testing.T/B.Run` 的名字只作为展示收据。`program_profile(field_bindings=..., fixture_context=...)` 在原树上读取这些值，原操作坐标不变；接收对象的 range 控制背景改为当前行的字段 recipe，避免再次展开整表。行号和源码范围不参与 recipe 身份。该接口尚未把所有行接入预算选择器；原始混合 profile 不能与实例化后的行重复计分。

Go 参数迁移按输入类型及实际到达的同一源码判断位置建立候选；两个 API 的返回类型相同不再作为排除理由。该规则检查输入关系，返回类型差异并不能证明这种迁移更有意义。原有非零整数加减及代表收据选择的范围保持不变。

Go 的源码连接读取提交版本 `go.mod`，将模块路径映射到仓库目录；未显式指定 import alias 时读取目标源码的 `package` 名称。嵌套模块、不同模块同名包与歧义分别处理。历史 A 使用自身版本，生产 B 及其模块依赖使用提交版本。新 recovery 保留 `go.mod`；已有材料池可由 `scripts/supplement_go_module_sources.py` 从已捕获的 manifest/blob 补齐，输出到新目录。

`source_rust_links.link_rust_program_sources` 是可独立调用的 helper 连接接口。`search_program_pairs(selection="uniform_relations")` 在程序去重后、行为提取前调用它；其他选择模式不调用。它保留 A/B 的源码身份和主体范围，补回同编译单元内的确切声明、导入及 helper 原文，输出实参到形式参数槽和公共调用末端。具名调用路径只表示静态输入连接候选；宏内部未解析的调用、分派或值传递仍保留未知。`rust_source_port_adapter` 把这些路径挂回已有公开操作的输入端口，不因发现一个 helper 就创建新的评分目标；调用者按当前解析器给出的 definition ID 绑定确切源码归属。该适配器由显式双视图实验入口调用，主搜索目前只接入材料闭包并返回 `source_material_links.rust`，两者尚非完整等价流程。

`source_declaration_links.link_go_imported_constants(programs, sources, submitted_sha)` 是独立的 Go 材料附件入口，现已在 `uniform_relations` 搜索中连接声明 donor 后、行为提取前调用，结果位于 `source_material_links.go_constants`。它只解析材料范围内的真实 import selector，把被引用名称所属的完整 `const` 声明及既有同源词法依赖附为 `parts`；声明组中的 `iota` 成员保持完整，附件内的 import 常量引用继续按同一规则闭包。入口及依赖均须匹配提交源码身份；历史入口或附件缺少对应依赖视图时保留原文并记录 unresolved。它复用现有 import 解析器并保留每条 binding basis，目录后缀候选不宣称为精确模块路径绑定，也没有新增弱回退。它不增加独立 B，不改变程序资格或主体，也不增加评分优先级；附件大小仍可能影响既有成本排序。连接收据不表示执行或材料充分。旧实验输出保持冻结，完整18任务的 `current_compact_local_cache_r02` 已由实验驱动调用同一附件函数。

程序条件投影对完全相同的序列化 recipe 共享不可变计算结果，源码位置和支持关系仍逐程序恢复。单程序抽取识别局部别名、等价加法顺序及宏内注释；这些规则服务于语法表示稳定性，不声明不同程序执行等价。批量运行保存初始排序、最终实际材料、源码来源和分阶段耗时，人工类别仅由包外评估读取。

`program_search.analyze_programs` 在同一进程内按 `(path, closed_text, collect_material_facts)` 复用完整 profile 与 `program_relations`；这两项计算仅依赖文本、语法和是否收集 Agent 材料事实。`search_program_pairs(selection="uniform_relations", analysis_cache=cache)` 接收调用方保留的字典，每次只留下当前材料池仍使用的键。需要保留的历史版本仍由输入材料池明确提供。缓存不包含程序身份、原文件坐标、附件、issue、patch 或最终选择；这些字段随本次材料和源码连接重建。改变文本或 Agent 角色会重算，移除的材料不会让缓存无限增长。共享分析结果在下游按只读数据使用。该接口仅加速分析阶段，源码连接、候选准入和全局选择仍重新计算，不能用分析缓存的延迟代替完整在线搜索延迟。

`program_profile.occurrences` 在既有归组 profile 之外保留逐调用范围、作用域、每个输入槽的递归来源、观察位置和原来源数组索引；`program_relations` 只引用对应 occurrence 索引。它用于后续区分同一行为形状的不同调用，不更改既有分组或评分。来源关系保持静态可能语义；`unresolved=[]` 仅说明本侧表没有新增未解项，输入 recipe 和 `analysis.issues` 中的未知仍须由使用方保留。宏内部来源继续标为 token containment。

`program_profile.local_return_instances` 连接 Go 本地具名 helper 的显式返回值与实际消费者。它复用同一 AST 和词法绑定，沿唯一先前定义、实参传递与返回槽找到生产操作，并用该次调用的实参重新投影生产操作输入；不同调用不共享参数候选并集。`program_relations` 将实例附在原操作行，`project_material_ports` 按消费者的具体调用范围和输入槽建立 `local_return_provenance` 绑定，供既有端口差异评分使用。输入结构决定签名，调用位置与返回链保留来源；相同形状可以共享计算，不表示同一运行对象。

`bound_region_grafts.build_bound_region_grafts` 是独立的局部接入消融，尚未接替默认搜索。它只读取既有实际A+B及其操作来源，在同一输入载体的同一参数槽内，将B现有的单参数消费表达式接到A的已绑定catch值。输入限于可确定的完整字面量、别名及Go字面结构表的实际字段；调用前改写、未调用函数体、未知环境绑定等保留原因，不借用其他表字段或丢弃输入外壳。删除区内的目标不能继续获得目标信用；保留的物理根、原观察及未改端口进入完整修改结果键。字面输入、接入位置和修改结果各保存一次，计划只引用共享表。它不证明外部函数类型兼容、实际执行或oracle正确，也不新增材料或模型调用。18任务实验的输出包未变，材料充分性没有改善。

`material_rank_fusion.fuse_material_rankings` 在基础搜索中合并两种验证用法表示。两种表示使用相同的覆盖增益，分别保留原字段归属与可追溯到同一输入的字段关系。合并时将同一个实际 A+B 视为同一候选，累加它在两份名单中的名次倒数。JavaScript 和 TypeScript 的源码候选通过编译器绑定的声明与字段读写关系进入候选集。

`select_evidence_combinations` 按基础搜索的名次与各验证程序提供补充候选的次序逐轮选取，每轮优先较短的组合。具名测试的多个历史版本共享提名机会，实际 A+B 去重，每份 B 最多入选一次，每个任务最多十对。见[全流程评估](../../research/pre_oracle_evidence_search_20261119/README.md)。

CSS 属性、递归 schema 和互补观察三个检索器直接返回 A+B 及支持它的代码位置。这些候选只进入一次最终选择。源码调用者或定义仍可作为基础覆盖评分的一条关系。独立的实现连接排序、源码关系对统一分数的贡献，以及补充检索的作用，分别由[排序消融](../../research/usage_ranking_ablation_20261119/README.md)检验。

接收者检索在正式路径中只计算保留测试设置的代表组合。独立的 receiver 实验可用 `--include-control` 复算忽略设置的对照。[88 条轨迹的输出比对](../../results/behavioral_masking/20261119_receiver_control_cleanup_n88_r01/README.md)

2026-11-15 的[字段归属视图 Pilot](../../research/field_view_fusion_20261115/README.md)比较原字段根与 `field_owner_roots` 的共同输入组件根：两边保留完整端口条件和来源，只改变比较根及已有输入上下文接入。每边使用 `context_pair` 和 unique-B 选至多十包，再由同一个 `fuse_material_rankings` 等权合并为至多十包。组件不表示字段语义等价；融合不拼接不同包的材料。独立核验为开发集18任务30/35类，仍作为显式研究流程，不改变默认搜索。

`bound_supply_admission.SupplyBindingIndex` 是尚未接入主选择器的窄供给诊断。它先分类原 input recipes，再用已有语言绑定索引定位实际参数。只有整槽recipe剥离定义包装后恰为单一未绑定parameter，且同操作、同槽、单 occurrence，供方 formal 用于所属函数首语句的直接调用、直接返回值或简单赋值完整右侧时，才可能证明该槽绑定到A后恒等；本函数全部参数及其他实参须满足简单语法，callee限简单名字或已有import绑定的静态member。调用身份依赖已有操作投影，不重新证明函数运行时解析。前置代码、不同调用上下文、接收者或额外槽条件均保留为未知，不逐项猜测副作用。非恒等单孔表达式只返回类型未证的 `candidate_after_ports`，不能作为自动 admission。原材料、显式 parts、opaque producer及完整 context pair 不受改变。全18 recipe分类与冻结配对探针位于 `results/behavioral_masking/20261115_bound_supply_admission_r01`。

该返回连接不复制静态行聚合的 setup 或 observation。原静态行继续提供可编辑材料；弃置调用可以作为同 API 的历史材料，但不能冒充被消费返回值的来源。多次写入、隐式返回、递归、字段取值及未支持的调用绑定记录未解原因；多个显式 return 只提供静态候选，不证明可达性。当前实现限于 Go 本地函数，尚未推广到跨文件或动态分派。

Rust 源码关系按完整声明处理局部解析错误：保留具体错误及被隔离声明的来源；同文件其他完整声明仍可参与，损坏的 impl/trait 接口不能支持其成员绑定。宏投影中的闭包使用其真实词法父作用域，普通树与投影树按源码坐标连接；模板插值内的字符串保留独立输入范围。搜索入口读取已准备的提交路径到摘要映射，不重新整载完整 trajectory。

宏投影只处理有检索调用的宏，等长改写分隔符，并核对外围声明的源码边界；无法对应的投影保留为具名未知关系。投影中的局部声明、导入与模式绑定只完善词法归属，不扩大操作候选集合。解构参数的全部名字用于阻断错误的外层绑定，实参传递仍保留原参数槽；暂未支持的解构数据流明确记录。Rust 导入目的路径在声明上下文解析一次，不将解析后的路径重新当作本地别名展开。

`MaterialConnections` 由正式 slicing 和归档聚类适配器共用。保留范围内的路径、snapshot 源文件标记、命令来源及本地模块执行提供成员附件；实际 IO 按执行及文件版本连接。路径／模块候选与实际读写分别标记，原始与 replay 输出分别保留。附件共享保存，类对读取通过原始成员展开，不增加任意材料配对。B 的内部材料目录保留不可解码材料的来源及原因，文本记录仍只含可读文本。[88 条核验](../../research/material_connections_20261105/README.md)确认三处已知遗漏材料进入原具体候选。

`comparison` 从新 F 的根图引用及原文字节位置建立来源投影，多文件切片仍共用一个 view ID。物理版本摘要与规范化 UTF-8 坐标分别处理；`source_input` 保留为材料视图。默认直接在类层构建查询，原成员、端口事实变体及共享执行附件继续保存；只有原始字段读取与调用别名之间的桥需要局部补查。按具体成员调用 `BehaviorComparison.align` 时才提取该对的完整差异和源码编辑。只用于旧域计数和消融对照的逻辑放在 `scripts/comparison_audit.py`，实验数据适配与批调度继续位于包外。

## 固定 Agent 材料的 Pilot 入口

`relation_queries.build_relation_queries(comparison, lift_flow=...)` 试验根端口关系查询：
从 `BehaviorComparison` 的同一份切片成员提取按端口定位的事实，分开保存语义
profile、物理端点支持和原始 view 成员。API 对应使用具名导入、到达声明及
receiver 的生产来源；未解身份保留为候选。跨 API 查询先对应历史边的一端，
再提出迁移该边，不直接比较两个不同 API 的实参。`align_query_members` 在选定
具体成员后回取原 view 中共同支持的历史锚端及边，才计算差异。

`lift_flow=False` 只让原始 Agent 入口独立发起查询，关系邻域和材料仍完整保留。
此入口没有接替默认 `compare`：它尚不能推导没有历史邻接见证的首次载体连接，
例如异常对象与通用字符串消费者的组合。同 F 对照、查询特征消融和材料连接
探针位于 [关系查询 Pilot](../../research/relation_query_pilot_20261111/plan.txt)。

`skeleton_search.search_skeletons(sources, agents)` 是补充切片之前的查询试验：
固定 Agent 查询范围，从浅语法查找同操作、输入生产者、结果消费者、共同载体操作
和注册目标。兼容索引按实际比较使用的身份去重，原始端口证据及历史来源分别保留；
先用保守载体范围判断 B 操作是否可能匹配，再完整展开 A 与可能匹配的 B 端口。
输出只保存 A 和已准入 B 的完整端点表，并同步重写请求中的端点引用。此处减少重复
索引与无关端口展开，不减少原候选域，也不合并不同历史材料。

六个真实案例在相同来源、Agent 输入及扫描模式下，完整候选域、请求支持和全部保留
端点证据精确相等；查询时间合计由 546.63 秒降至 305.78 秒，完整端口展开由
1,537,229 次降至 179,502 次。全文标识符扫描与命中文件的整文件浅解析仍然存在，
详见[效率修复核验](../../research/guided_skeleton_pilot_20261111/efficiency.txt)。

它尚未填充位置、变量和值等测试骨架空位，也未接替默认生成流程。声明返回类型与
同名载体提供语法线索，不表示已证明实际调用或类型兼容。冷检索、查询入口消融和
材料充分性检查见
[搜索空间 Pilot](../../research/skeleton_search_pilot_20261111/report.txt)。

`convergence` 提供共同影响点的实验接口。`compile_saved_behavior` 从已有 F 的
具名源码图及所选节点、范围读取值、状态、控制和调用依赖；`convergence_facts`
将尚无 F 的独立源码单元转换到同一编译入口。查询先对应具体 API、操作种类、
对象来源和端口，再保留双路径汇合与新增观察的候选。实际观察值与预期值分开，
跨材料绑定保持 proposed，未解释调用、切片外定义及观察时点保留 unknown。
版本、执行及同名验证程序只决定检索优先层，不据此删除其余材料。
该接口没有接替默认 `compare`；本轮十案的优先域、家族路线并集和前排材料核验见
[共同影响点实验](../../research/convergence_pilot_20261111/report.txt)。

`material_search.run_material_search(manifest_path, out, patch_base_sources=...)` 实现本轮定向材料检索试验，输入为公开 issue、Patch、A 的历史材料及明确的 Git base 源码包。分工如下：

- `validation_materials` 从 A 识别实际改写的正式测试、直接执行的验证脚本和验证程序消费的输入。
- `material_slice_pool` 复用 F，按历史来源与执行上下文共享图、切片、输入输出附件和投影域。
- `behavior_projection` 在同一图上提取允许重叠的 setup/input/observation，保留原文位置、对象身份、条件和顺序。
- `directed_index` 合批扫描请求涉及的名字、接口和路径，只对命中内容建立浅语法索引；对照模式预先浅解析全部材料。
- `material_packages` 构造有出处的单材料、成对材料及同焦点多材料包，聚类保留成员和材料共属关系。
- `material_search` 连接以上步骤，保存查询、命中、实际材料包和成本。标签、Verifier、信息充分性评估与批量调度留在包外的实验脚本。

JSX 元素与 fragment 作为静态构造 operation 保存；具名属性端口保留源码顺序及重复项，
spread 与 children 也按顺序保留，属性缺席不会被默认值补齐。叶元素匹配同时保留同一
输入树、同一语句上下文中包含它的父构造，不越过 callback 或独立输入边界。
这些操作参与查询及材料候选归属，仍保留完整元素源码和历史版本；同名 tag 仅表示
语法候选，组件身份及 rendering 是否发生均未建立。

投影的完整 `nodes/identity` 域按图和可见节点集合共享保存于 `projection_domains.json.gz`，投影表使用 `domain_ref`。需要展开这两项的消费者使用 `material_slice_pool.read_projections`；只使用操作和签名的消费者可直接读取轻量表。

同一 `ProjectionIndex` 内，图、可见节点集合与 root operation 相同的行为正文只计算一次。不同历史 view 仍各自保留 `id/context`，调用方添加的 `graph/material_source` 也各自独立；共享的 ports、roles、facts 等正文只读。这项内存复用不合并历史材料，不减少候选，也不改变现有磁盘格式。

`collect_material_slices` 完成索引与两侧切片，保存 `comparison_checkpoint.json.gz`、`slice_summary.json` 及共享 F 后返回。`compare_material_checkpoint` 只读取这些明确的比较输入，不重新 replay 或 slicing。实验 runner 的 `--phase slices` 可先并行完成切片；`scripts/recompute_sio_material_packages.py` 在新目录引用同一 F，独立比较并评估 H。完整入口在 F 对象释放后调用同一比较函数。

逐层统计可使用 runner 的 `--phase index`：调用同一入口的 `stop_after_index=True`，保存 Agent 切片、查询、两组索引及 `index_summary.json` 后结束。该输出表示索引阶段完成；两侧完整切片和候选比较使用各自的完成记录。

完整切片也在索引完成时保存 `index_summary.json`。通过 `index_source` 可以显式复用同一历史材料池的已完成索引；当前 manifest、源码目录表及全部查询须与它一致，否则直接报错。复用只替换浅索引构建，当前 Agent 切片和补充切片仍按当前调用生成。批量 runner 的 `--index-map` 逐任务指定索引目录，明确的 `null` 表示本次重新建立索引。

这条试验入口评价候选材料是否包含缺口测试所需信息。可执行组合、测试生成与 oracle 推断仍是后续步骤。

H 的 `packages.json.gz` 保存完整行为结果：variant domain 引用已有 portfolio，共享差异内容与具体关系端点分别保存。`packages.members.json.gz` 只保存材料包成员、聚类和代表的选择，供材料核验读取；评估不加载差异和事实表。两份文件由同一 writer 产生，新实验不兼容旧存储格式。比较完成的计数先写入 `stage.json`，完整写出后再生成最终 `summary.json`。

## 接口与数据流

1. `load_case(id, input_directory, base_commit=None)` 从原始 `task.toml` 取得 image 和 base；短提交号在这里解析。
2. `replay_case(case, input_directory, out, observer_factory=None, action_timeout=30)` 接收已解析的 case，每条历史命令执行一次，产生最终 checkpoint 和提交状态比较结果。`case` 的字段是 `id / image / base_commit`。`action_timeout` 是本轮显式实验预算，保存在 `plan.json`；独立 replay CLI 用 `--action-timeout` 设置。
3. `collect_tests(case, input_directory, out, action_timeout=30)` 为 replay 提供 `ReplayTrajectoryCollector`，同步产生 `tests/manifest.json` 和 `tests/trajectory.json`。回调依次为 `start / before_action / run_action / after_action / capture_submission / finish`。采集器通过 `run_action(runtime, action, timeout=...)` 提供观察脚本；replay 自身不导入观察算法。`collect --action-timeout` 只调整外层等待，不改写原命令中的 `timeout`。
4. `read_source(manifest, path, sha256=None)` 取最终或指定历史版本的源码。内容摘要是版本标识；同一份字节只存一份。
5. `run_in_checkpoint(checkpoint, command, out, ..., files=())` 从 `{image_id, head}` 创建执行副本，安装显式测试/fixture，运行显式构建命令和测试命令，返回原始结果。
6. `run_selected_test(manifest, test_id, command, out, ...)` 从 manifest 取得 checkpoint，连接具名结果与测试定义，形成基线结果。
7. `history_records(manifest_path)` 读取 A 的文件版本和 replay 的已执行命令/输出，返回三字段材料列表；`read_context(source)` 按来源地址读取完整原文。B 默认只在内存中整理材料。
8. `targets_from_manifest(manifest_path)` 读取已验证提交状态的 A 产物，从 issue/Patch 和历史来源选择候选代码范围，返回查询名称、锚点、编写代码的局部查询位置、修改文件路径、语法模板组、完整 B 记录和解析／源码缺口；不选择单条测试。F 复用这些查询位置，不重新读取 Patch 源码来生成查询。
9. `read_target_source(unit)` 回读入口对应的完整文件、命令内脚本或字面写文件。入口的字节坐标均相对于此函数返回文本的 UTF-8 字节，不相对于检索窗口或带 shell 引号的命令。依赖 shell 展开的脚本保留原命令并标记为未解析。
10. `TrajectorySlicer(manifest).location(source, start, end, consumer=None)` 从匹配点回到实际读取该版本的执行，返回局部程序切片和外层轨迹闭包。指定 `consumer` 可限定一次读取；默认分别保留不同执行上下文。
11. `slice_targets(manifest, out)` 将 D 位置降低为调用或源码输入端口，同一验证测试的多个依赖末端共同切片，分别处理历史执行和静态版本上下文；保存原始端口、独立材料入口及完整 B。入口组保留 `program_entries`，相同程序视图共用一个文件，轨迹闭包按需展开。
12. `SliceEvidenceReader(out).read(view_path)` 复用共享源码图和轨迹，展开该切片的行为、事件、材料及多版本候选；完整 B/A 入口同时返回。`read_slice_evidence` 和 `slice-evidence` 命令用于读取一份证据包。
13. `compare_slices(slice_directory, out, modes=('ports',))` 导出类成员、类查询、共享差异事实及材料附件；不展开所有具体成员对。`BehaviorComparison.align(left, right)` 接受 `(view_id, graph_reference, operation_id)` 两个成员，返回端口对应、增删端口、关系差异和源码编辑。

命令、返回码、stdout、超时属于执行事实；具名结果归属、版本对应、目标是否到达属于分析结果。测试非零返回码不会被容器层自动解释为揭错成功。

## 组合规划 Pilot

`planning.interface_features` 复用已有源码图提取调用、字段、观察与数据键；`related_order` 按操作、观察、数据与版本连接安排完整工作集，保留词法尾部。`select_validation_centers` 提供本轮试验的修改测试优先策略，不作为 D 的排他入口。

组合计划包含来源、具体修改、对象/资源绑定、操作先后、运行前提和带契约依据的检查。`check_plan` 检查引用文本和顺序环，不推断 API 语义，不把静态 may-alias 当成运行时同一对象。组合是否建立、oracle 是否适用由实际候选、运行值和契约核对。

[14 任务组合 Pilot](../../research/composition_pilot_20261104/README.md)保存三种调度下的 42 个候选与失败：4 个候选在 3 个任务上确认揭错，其中一任务为已知调试例。聚焦首包未改善生成效果，当前不提升为默认筛选。批调度、公开归档数据适配、参考实现和人工评估留在算法包外。

主要产物及后续使用方式：

|产物|主要字段|后续消费者|
|---|---|---|
|`inputs/`|issue、task 配置、Patch、原 trajectory|B 的历史索引，C 的任务要求，D 的目标选择|
|`checkpoint.json`|最终 `image_id / head`|A 的基线，L 的候选执行|
|`tests/snapshots/`、`tests/blobs/`|位置、路径、内容版本、fixture / 配置|B 的版本索引，F 的局部证据恢复|
|`tests/executions/`|调用位置、输出引用、前后文件状态引用|B 的执行来源，F 的实际执行条件|
|`runtime/calls/<action>/trace/`|实际系统调用事件、原始字节、字节码源码对应结果|A 构建版本与 IO 关系|
|`tests/trajectory.json`|材料、动作、关系、初始/最终状态、逐次版本变化|F 恢复中间状态与材料来源|
|`tests/manifest.json`|单一 tests 清单、保留标记、源码版本与运行关联|D–E 的组合起点和检索输入|
|切片目录的 `graphs / slices / views / contexts / episodes`|无损压缩的共享源码/行为图、匹配端口、程序视图、共享执行 IO、外层轨迹切片起点|对齐与 LLM 的带来源证据输入|
|`material_entries.json`|选中动作及原因、数据文件来源、引用完整 B 的记录 ID|输出/追加代码/snapshot 等材料的后续关联|
|`candidate_materials.json.gz`|共享原始材料、视图附件引用／按执行共享的实际 IO 关系|具体候选的输入、输出、fixture 与 snapshot 回读；原始成员绑定继续保留|
|基线或候选的 `result.json`|构建结果、执行结果、源码前后状态|L 的反馈分析，外部评估统计|

## 后续模块安排

|步骤|计划模块|输入 → 输出|实现边界|
|---|---|---|---|
|B 历史材料（已实现）|`history.py`|A 的实际材料 → `id / text / source` 候选列表|`text` 供检索，`source` 指向 A 的既有材料；原文按需从来源读取，不复制版本/运行字段，不另建词表与多套元数据索引；不索引 reasoning|
|C 检查事项|`requirements.py`|issue、当前测试/目标 → 少量相关条款和检索提示|可并入 D/E 的一次分析；LLM 给出原文引用；原始历史继续可查|
|D 切片入口（已实现）|`targets.py / retrieval.py`|A/B、Patch、issue → 查询、入口／范围、模板组和完整 B 材料|完整保留编写单元；对原有测试按角色、词频和历史范围匹配；查询与选择函数由正式入口和 Pilot 共用|
|E 检索顺序|`retrieval.py`|目标、检查事项、B 的全量记录 → 处理顺序|名称和来源只安排顺序；不按 Top-K、零词法分数或语法解析失败排除材料|
|F 证据恢复（已接入）|`evidence.py / trajectory.py / slicing.py`|版本、匹配点及实际 IO → 程序切片与轨迹闭包|局部数据/控制/状态依赖、静态调用与常见 setup、实际材料读写；未解析动态值显式保留|
|G 行为表示（已接入 F）|`behavior.py / slice_behavior.py / regions.py / relations.py`|共享源码图与视图节点 → 端口、定义版本、条件、局部关系及跨文件调用绑定|静态事实与未解关系分开；保留原文、多版本候选和完整材料入口供后续细化|
|G 结构排序|`fingerprints.py`|局部图 → 可比较的结构特征和分数|独立于证据恢复，方便关闭或替换后做消融|
|H–J 对齐与组合（Pilot）|`alignment.py / value_recipes.py / local_edits.py / composition.py / planning.py`|具体入口、历史结构和有限约束 → 局部修改与候选计划|先固定角色与修改语法，简单共同参数直接枚举；复杂有限约束再连接；规则选择、契约与跨API语义未自动解决|
|K 生成与 oracle|后续按实际生成接口添加|组合计划及规则依据 → 测试代码、断言/MR 和适用解释|当前外部生成Pilot与局部编辑执行可复用；断言的依据必须明确|
|L 反馈|`feedback.py`|计划、测试执行、目标探测 → 反馈或后续计划|分别记录条件是否建立、目标是否执行、观察是否有效、测试结果|
|全流程|`pipeline.py`|任务输入与预算 → 候选测试及执行记录|在 B–E 打通后添加；各步直接调用普通函数|

图结构首先服务于对象、顺序和状态检查，再加入结构指纹排序。全局预算由一个 run 配置和计数器管理；不在各模块内重复设置隐含上限。LLM 调用集中在实际需要模型的步骤；当前 `llm.py` 为筛选 pilot 提供单次请求入口，不自动重试或设置输出 token 上限。

外部 `scripts/` 负责样本选择、批量实验、Verifier/参考实现评估和统计。算法只读当前任务的公开材料。人工结论与 Verifier 答案通过评估入口加入，不进入上述生成过程。

[行为对齐 Pilot](../../research/behavior_alignment_pilot_20261104/README.md)在20个不同任务的完整来源上建立共享索引，人工给定左查询位置，自动检索和提取差异；不声称重新完成D/F或整条行为等价。`BehaviorIndex.view(node_ids)`供现有切片引用；跨来源动态分派、未知输入语言和完整执行路径尚未补全。固定的两个局部编辑规则在S006/S041实际运行；简单同值模板直接使用一个参数，比通用连接器更合适。`composition.py`的有限连接收益单独评价，不当作新测试生成的整体加速。

## 本次精简的内容

- 去掉基线的完整 Pilot plan、qualification 与多轮收据核验；checkpoint 直接来自 manifest。
- 去掉观察器宽泛异常捕获、空文件列表回退、缺失字段回退和重复内容摘要校验。程序错误会在原位置抛出。
- 去掉 replay 的自动复用、损坏文件恢复分支和结束时逐文件签收。输出目录在入口创建一次；新检查使用新目录。
- 去掉逐文件竞争检测、重复读取和任意文件大小拦截；采集的内容摘要只用于源码版本与去重。
- 旧 `tramask_rerun` replay 路径仅保留薄转发。EviWeave 的基线已不再依赖旧实验 runtime。

保留的检查直接决定研究结果：原始调用与观测能否对应；未执行命令是否被排除；checkpoint 的 HEAD、index、字面文件是否等于 base + Patch；具名结果是否对应当时的测试版本；基线执行是否改动测试或 Patch 文件。源码语法错误、静默汇总、skip、缓存结果和同名歧义也保留为具体观测。

后续实现遵循仓库根目录 [AGENTS.md](../../AGENTS.md)。每个新检查都应能回答：如果删除它，会造成哪项研究结论出错？

## F 的轨迹切片与程序切片

每个源码版本只建立一份 `BehaviorIndex / RelationIndex`，写入 `graphs/*.json.gz`；压缩不删除字段。视图通过节点、图引用和条件性调用绑定连接行为，不逐视图复制完整分析。显式读写、可能调用效果、词法共享单元和实际 IO 的证据强度分别保留。callee 的效果在参数依赖下接到 caller 端口；嵌套和递归调用保留连接结构，不展开所有调用路径。return、yield、await 的语法位置与分支框架保留；generator、async 和传入 callable 的函数体执行仍需依据。

每次执行的输入、输出及事件清单保存在共享 `contexts/`。代码中的字面路径只建立 `literal_path_candidate`；动态路径或无法解码的字面量不参与这一弱匹配，但所有实际 IO 仍在清单和共享轨迹中。多版本候选不合并成确定实现。`SliceEvidenceReader` 返回全部候选来源、相关原始事件、完整 B、独立材料和 A 入口；未建模的代码继续由原始版本保存，可供 LLM 按需读取。

`SourceGraph({id, path, raw})` 在一个源码版本上构建语句依赖；`criterion(start, end)` 将 D 的 UTF-8 字节位置归到语句。`ContextProgram` 在该次执行的版本环境中向前追踪使用该结果或对象状态的语句，向后补齐其数据、控制和状态依赖，并连接 helper 调用者、可解析的 import 和常见测试 setup。返回调用端口、参数对应、源码范围与未解关系。

`TrajectoryGraph` 在外层连接文件版本、执行和流数据。从程序切片涉及的材料和读取事件出发，向后找生产输入，向前找消费者和观察，再补齐这些观察的输入。时间顺序用于确定文件状态；不会仅因两个动作相邻就建立依赖。一次进程内已读输入到后续输出的关系标为 `process_may_depend`，保留其保守性。

实际文件/流读写、静态调用解析、框架 setup 规则分别标识。`state_at(event)` 表示观察到的物理文件状态；`context(event).source_versions` 表示分析使用的源码版本。Python 可能在磁盘源码已修改后仍加载旧缓存，因此缓存须通过保存源码的编译结果验证；pytest 缓存使用原环境的断言改写器比较。此验证不执行目标源码。

初始及提交快照连接最终仓库；每次实际读写保存不可变材料版本，同一命令内创建、执行后删除的文件仍可恢复。实际 argv/stdin 的 Python/Node 程序成为代码材料；已知字面量 eval/exec 可进一步解析。输出、snapshot、无法解析的语言或动态生成值保留原始材料与来源，未取得内部值时明确标记。

文件和流使用 `BlobStore` 保存为完整内容摘要与 64 KiB 数据块清单；读取时按清单恢复原始字节。单轮采集共享数据块，多个轮次可显式指定同一数据块目录。每条命令采集后将其轨迹字节连接至采集库，并清除容器内观察临时目录；checkpoint 不包含这些临时文件。算法内部只处理当前格式。

同一语句的多个表达式共享一次切片，完全相同的节点和调用绑定共享一个结果，原始位置与入口均保留。严格包含关系仅统计，不据此删除小切片。每个来源的依赖图只存一次，切片用节点 ID 引用。

[入口、匹配与切片的联合 Pilot](../../research/entry_matching_slicing_20261103/README.md)在全部 88 条的归档源码上比较了依赖末端和验证测试分组。[正式接入与独立审查](../../research/joint_pipeline_alignment_20261103/README.md)将该策略接入 `slice_targets`：调用/源码输入位置归到语句，同一测试的依赖末端通过 `ContextProgram.grouped_slices` 共用遍历，保留注释、源码结构和内嵌程序分析。`slice_many` 执行多端口依赖遍历；`slice` 是其单端口入口。

`ContextProgram` 接收材料目录、版本上下文、共享源码图缓存和源码读取函数。`TrajectorySlicer` 按内容版本缓存规范化源码，原始编码只在读取边界处理一次；测试边界发现复用源码图中的缓存。D/F 共用已加载的轨迹与查询位置。调用者和全局效果先完成发现，再遍历依赖，函数自由读写集合不随查询修改。

实际未执行的源码使用其创建时或所属快照的静态上下文，解析该状态下的 helper、setup 和调用者；快照不被标为已执行输入。运行上下文中，同一路径若有多个内容版本，相关调用和 fixture 保留为 `version_alternatives`，不会同时确认为 `direct` 或 `framework_setup` 关系。候选源码版本及未解原因继续保留，不枚举版本组合。

`material_entries` 独立保留验证/执行/编写动作、源码来源与路径关联、呈 JSON/XML 形式的读取、明确提及的数据文件和相关 snapshot。`material_entries.json` 仅存来源和 B 记录 ID，不复制原文；程序视图覆盖与材料内容覆盖分别由评估脚本计分。

[88 条轨迹的旧静态 Pilot](../../research/slicing_pilot_20261103/README.md)保留原统计口径。[轨迹切片实现检查](../../research/trajectory_slicing_20261103/README.md)验证当前 A→B/D→F 连接，包括真实 Docker、历史删除文件及 S030 两条验证命令。当前局部依赖仍是静态切片，不是语句级动态执行路径。

[步骤 A 字段与采集审查](../../research/step_a_simplification_20261101/README.md)移除了测试目录副本、每测试的配置/实现状态副本、固定目标及基线占位值、fixture 依赖推断和自动构建命令分类。相关配置仅在基线选中测试后读取；原命令和运行事实引用 replay。观察器仍读取命令前后文件状态，相邻相同清单共用存储，不再重复查询 Git 的 HEAD/diff/status。提交一致性继续由独立 replay 验证。

## B/C 的筛选位置

[Issue 与历史筛选 pilot](../../research/issue_history_filter_20261031/README.md)将资料组织、issue 检索提示与后续语义排序分别比较。B 将候选文本连接到 A 的既有材料，位置、版本和调用关联继续由 A 持有；原设计中的准备条件、同一对象、观察时点和适用范围交给命中后的语义分析。

C 围绕当前目标提供少量相关要求，可与 D/E 合并。E 对 B 的全量候选安排处理顺序，分批执行不截断后续候选资格；H/I 取得具体组合计划后，再根据对象绑定、状态和执行顺序排除冲突。旧 Pilot 的 Top-K 仍作为已冻结的对照实验；新方法不以其输出作为完整证据集合。

[Reasoning 来源核对](../../research/reasoning_provenance_20261101/README.md)没有发现现有人工引用中必须从 reasoning 获取的片段。第一版 B 不处理全量 reasoning；后续目标分析存在具体未解问题时，可按步骤或标识符读取局部原文，作为待验证线索。历史执行事实由代码与运行记录支持，oracle 由 issue 或契约支持。

[阶段 B 字段审查](../../research/stage_b_field_audit_20261101/README.md)替代前一版记录设计。当前约定只保留 `id / text / source`，形成内存中的候选列表；E 直接复用词法排序。来源类别及标签从 `source` 读取，版本与运行记录不在 B 复制，完整上下文也按同一引用读取。没有当前消费者的派生字段与独立索引不预建。本轮精简能逐字恢复已有 64 份排序模型输入，不调用新 LLM。

[步骤 B 实现与检查](../../research/eviweave_step_b_20261101/README.md)使用 A 的现有文件版本、命令内源码和原始/replay 输出构造候选。来源地址为文件路径或已有 JSON 条目的引用，回读直接访问 A 的原文。旧 pilot 复用同一分块函数；材料列表可直接交给现有词法排序。

[D/E 历史选择特征分析](../../research/history_selection_features_20261101/README.md)建议以目标关联、条件/观察互补与具体连接线索指导检索和候选排序，并局部回查相关测试修订。这些是当前测试与候选之间的判断，不增加 B 字段或全局证据图。已有 pilot 验证了 issue/Patch 定向选择；各语义特征的独立增益留待同输入、同预算消融。

[切片入口分析](../../research/slicing_anchor_20261102/README.md)进一步收敛 D：优先定位任务相关程序元素的具体使用点，由 F 从 receiver、实参、结果和对象状态恢复局部依赖，互补性与组合判断主要放在切片之后。独立历史测试各有入口；S085 的 JSON 数据需来源连接，S088 历史缺少的 Info 调用需后续生成，不由切片自动恢复。

[全部 88 条的确定性入口实验](../../research/deterministic_anchor_20261102/README.md)取消任务类型预分类。该轮读取选定测试的调用和字段，再定位其他使用点；当前默认 D 已改为 issue/Patch 查询，不选择单条测试。同名只作为检索候选，对象、别名及相关接口的连接由局部分析确认。

实验按原始 donor 来源核对 128 段引用：调用规则命中 72 段，扩展规则命中 98 段，其中 14 段是字符串材料。扩展规则的前 80 个候选保留 52 段；仅搜索历史写入/内联代码时为 76 段，但会丢失其他源码中的 10 段可定位引用。D/E 当前提供候选入口；来源可用于预算分配，更强的对象/调用关联排序应在局部依赖恢复后验证。外部评估脚本为 `evaluate_deterministic_anchors.py` 和 `audit_deterministic_anchor_donors.py`；完整单元定位不等于依赖切片成功。

## 召回优先的当前约定

2026-11-14 的[接口与局部选择 Pilot](../../research/material_connection_pilot_20261114/README.md)增加 `material_interfaces`、`material_connection_search`、`material_frames` 三个可独立调用的研究模块：分别负责源码支持的接口提示、配对连接约束及固定位置上的少量材料选项。主搜索不默认启用本轮硬过滤，因为它排除了已确认的跨 API 材料路线。`uniform_material_selection.rank_uniform_materials` 的 `a_only_indices` 仅用于在明确给定的候选集合上比较选择器；省略时保留原来的全部合格 A-only。Python 编辑脚本资格修正由现有 `validation_materials` 共用。

2026-11-15 的后续 Pilot 在同一排序函数中比较 `relation_unit='atom_pair'`（原默认值）与 `port_bundle`（整组端口替换）。后者保留消费接口、供给条件和其余端口上下文，包含收窄条件的替换，不是原关系集合的等价压缩，也不是完整执行路径证明。`requirement_material_selection` 比较公开 issue 检索与具体调用来源约束；自然语言标题中的普通词不充当接口硬约束，限定接口名保留命名空间。实验调度与人工充分性核验仍在 `scripts/`、`results/`，算法不读取核验标签。

同轮 `result_frame` 消融让local和transfer共享替换后端口组合的身份，移除旧值与修改方向产生的重复计分；仍基于现有分组投影，不宣称完整执行等价。`consumer_continuations` 使用 `program_profile.occurrences.input_expressions` 提供的具体表达式范围构造嵌套消费者接入，并保留A的观察。递归输入来源只用于任务关联，不能充当直接数据流。变量引用带原作用域与调用位置；缺少alias/tuple等直接连接时保留原因。两项均由独立Pilot调用，默认搜索未切换。

`source_adapter_roots` 是独立消融：将源码定义、调用者和callback连接归到已经存在的任务操作，不从无关helper建立新目标。未证明归属的连接保留原文与原因。Python调用路径由 `python_source_links` 共用实际被调用声明的解析逻辑；未调用嵌套函数体不能提供forward调用证明，定义时执行的表达式单独处理。18任务与 `result_frame` 的交叉对照确认22/35，未提升充分性，故未替换默认搜索。消费者接入已改为按需解析，七任务完整输出与优化前相同；实验、源码核验和计时见[当前实验记录](../../research/deterministic_material_search_20261115/README.md)。

Rust源码效果按每次访问保存，`reads/writes`只索引事件ID，不再用同字段的最后一次访问覆盖其他对象/位置。`effect_control`消费已有Rust/Go语法树，构建局部分支与早退的共享条件DAG；事件、实际/形式参数和变量引用均有所属定义。`source_footprints`与Rust源码连接导出共享定义、事件及依赖版本环境表；配置保存入口和具体分派边，配对收据只引用事件ID。未调用closure、Future未poll、无法解析的控制和分派继续是明确的未知信息，不被提升为执行事实。这些记录尚未构成完整修改的行为等价身份，现有选择器仍按访问位置计分。

`input_contexts` 是输入结构接入的独立实验：从已有 operation occurrence 的实参范围提取 JSX 树及有限 `for-of` 表行，用 A 的一个完整子树填入 B 的一个同名构造器子节点位置，保留 B 父属性和兄弟节点。树、导入绑定和源码位置共享保存；不能解析的绑定保留原因和原文。`input_context_selection` 将闭合输入投影到现有完整端口组合；只有单一调用、非表行的 host 才能直接沿用其他端口，B 的闭合表行仍可单独提供一个输入。相同 API/槽的整输入替换与父节点接入共用结果身份，重复提案不会增加贡献。树键表示源码构造，不表示运行时行为等价。18任务对照仍为22/35，因而未接入默认搜索。

`uniform_search.state_plan_relations` 另作状态材料消融：以名义 consumer 和双方整组输入/观察关系区分计划，字段与写入位置只提供连接证据，不按数量重复计分。18任务固定候选的完整对照从22/35提高到24/35，没有丢失原有类别；候选数量未减少。它仍保留原 A+B 和所有具体来源，不证明两组条件已经共同执行。实验调度、源码充分性评审及预算均留在算法包外。

输入事实的归属由 `program_search` 的每个 occurrence 提供：`input_sources` 按参数/receiver 槽记录操作、字面量和输入关系的源码位置，共享定义在各使用槽分别保留来源。`program_relations` 的嵌入事实和原有词法 facet 都带对应字面量位置。`project_material_ports(..., fact_port_binding='source')` 是显式实验模式，按这些位置归属条件，不用字段名或复杂参数数量猜槽；原文和未解项继续保留。来源归属不证明参数在运行时确实执行。

`public_operation_identity` 是可选 Go 身份适配。只有任务接口声明已与 Patch 精确 postimage 对应，且实际调用解析到另一份直接方法声明时，才撤销错误任务接口及其上游绑定的计分资格。alias、promotion、interface 和未知身份继续保留。原镜像标准库声明可作为独立 `api_metadata` 输入，不能成为第三份组合材料。S023/S003对照修复错误归属，但没有材料充分性增益。

`js_public_identity` 对 ES module 导入与转发导出作对应的身份检查，使用提交版本的 package exports 和源码声明。函数转发别名继续指向原声明，无法确认的工厂返回值、可变导出及模块映射保持未知；只有明确不同的函数才取消错误接口信用。元数据不加入A+B材料。18任务消融确认修正了S020的六处同名异接口，却没有提高材料充分性。

`program_relations` 在输入与观察投影中统一忽略数组/列表的可选尾逗号。元素数量、JS空位、元组逗号及原始位置保留；JSON关系中的数组计数也保持原样。这是语法表示修正，不把不同输入归为相同行为。

`result_use_paths` 是 JS/TS 的显式结果使用关系实验。它从已定位的公开操作出发，沿局部声明、字段/索引、await、类继承和实际调用实参连接使用位置；对象与数组用共享节点保存，字段选择和可见写入分别处理。它不把函数值的函数体当成已执行，也不把参数传入证明为参数影响了返回值；未知来源保留原文和原因。投影的两个独立开关分别将使用结构加入原结果端口、或将具体下游操作归到该结果端口，不新增任务接口名或候选材料对。实验只按需计算这些操作的上下文，图保存一次，具体材料引用节点和边。

`rank_uniform_materials` 的 `result_and_context` 是另一个独立消融：输出端口组合与两份材料的完整条件比较各占一个覆盖组，沿用原有等组、等任务接口的目标函数，没有拟合权重。它与 `result_frame`、`context_pair` 同池比较；新计分项不代表新增可执行测试，也不自动切换默认选择算法。

[召回约束与保留检查](../../research/high_recall_history_20261102/README.md)替代前述按固定候选预算淘汰材料的建议。后续阶段的候选集合是 B 的全量记录；`rank_units` 仅提供优先切片的位置，不能代替完整材料集合。未命中名称、低排名、解析失败、输出数据及契约材料继续传递，不能只留在归档中而失去后续处理资格。

相同文本在不同来源中分别保留 `id / text / source`，避免丢失导入、文件版本或执行背景。同一函数中匹配同一名称的所有表达式位置都保留。相同字节可复用语法解析，但类型和执行关联仍按实际来源恢复。B 不增加字段；实际 IO 的来源关系由 A 的轨迹图持有。

本阶段先减少重复解析和重复建图工作；局部切片限制需要深入处理的代码范围，typed graph 匹配再限制可组合的节点和边，最后进行 Oracle Inference。效率比较以已标注证据不丢失为前提，同时报告未恢复来源和未处理材料；不能把未处理解释为无相关证据。

[步骤 D 的实际接入与验证](../../research/eviweave_step_d_20261102/README.md)将上述约定接到 `targets_from_manifest` 和 `python -m eviweave targets`。A 材料只加载一次，同时供 B 分块和 D 解析使用。文件位置引用 A 原始版本；内联脚本用原命令地址及解码片段序号读取，不复制源码。历史源码匹配阶段按字节和语法种类复用解析结果，来源分别保留。issue 代码名称不使用跨语言关键词黑名单，以免误删 Python 的 type/range 或其他语言中的合法名称。

[检索收窄与 LLM 位置实验](../../research/step_d_selectivity_20261102/README.md)进一步核对全部 88 条：125 是语义条件数，135 是引用条目数，去重后有 128 段引用；旧评估的 98 是其中能够对齐为完整语法单元的子集。128 段原文均存在，旧排除项包括追加写入、跨单元片段和输出数据，不应解释为历史缺失。

`retrieval.py` 的收窄实验使用最内层修改声明、语法角色、工具历史中的文件/测试及 runner 可能覆盖的范围，以及同版本导入/setup/helper 连接；另为非 AST 材料保留事件与数据入口。语法候选由 404,283 降到 78,487，匹配位置由 5,373,763 降到 698,977；加上依赖后保留原来的 98/98 段代码引用，完整来源检查为 128/128。仅按显式名字限制文件范围的消融不能覆盖未打印名字的套件测试，不作为推荐规则。代码单元保留和来源可达分别计量，尚未实现程序切片。该轮当时的 `targets` 仍提供宽检索基线，收窄方案由外部实验入口调用；当前入口已按下述新实验更新。

本轮的 LLM issue 查询与有限词表选择均有漏报；固定 12 任务的匹配组筛选只减少 1.4% 候选。因此收窄实验不把 LLM 选择作为默认硬筛选，后续仍优先实现局部依赖恢复，再验证更细的匹配或组合筛选。

2026-11-03 按用户决定停止“仓库自身 API 作为排他入口”的优化。新增[五项切片前优化 Pilot](../../research/pre_slice_five_pilot_20261103/README.md)分别检验查询词控制、来源匹配、helper 桥接、实际案例范围和严格版本去重。该轮实验由脚本调用；组合保留 98/98 可定位引用，但候选代码量只减少 4.70%，尚未证明解决切片规模问题。

[切片前查询与来源保护探索](../../research/pre_slice_query_exploration_20261103/README.md)在全部 88 条上继续比较两轮各 8 条件。推荐完整保留任务中编写的语法单元，对仓库原有测试按查询角色和词频筛选；保留代码引用 98/98，候选源码由 47.06 MB 降至 29.99 MB。`pre_slice_queries.py` 与既有 `pre_slice.py` 为共用算法；正式 `targets` 已接入推荐配置，同时保留完整 B 材料。词频阈值直接应用于全部来源会漏报，不能省略编写来源的保护。


## D 当前默认实现

`targets_from_manifest` 一次读取 A/B 的文本和来源；提交快照解释 Patch。新采集的轨迹按实际写入判断编写来源，避免把首次读到的依赖库视为 Agent 编写。旧快照产物继续按初始版本区分。字面写文件和内联脚本直接连接到原命令。

`retrieval.retrieve_entries` 固定使用角色查询、32 单元弱词频阈值及编写来源保护；`select_entries` 是正式选择与 Pilot 消融共用的一份实现。D 返回具体锚点、候选范围及编写代码的局部查询位置。`slicing.slice_targets` 将它们降低为调用或源码输入端口，观察语句由依赖切片补齐；未降低出端口的材料继续保留在完整 B 中，并记入 `pending_roots`。

`units` 的非空 `anchors` 标识入口；空锚点单元提供词法支持。`ranges` 供后续限制分析区域，完整源码由原始引用回读；`syntax_templates` 保存单元索引组，供语法准备复用。完整 B `records` 继续传给后续分析。

当前接入与全部 88 条逐来源复核见[优化后的 D 实现记录](../../research/eviweave_d_optimized_20261103/README.md)。
