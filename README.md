# 检索质量评测套件（deepeval）

## 仓库说明

本仓库是检索质量评测套件的独立仓库，以 git 子模块挂载在本体仓库（KnowBase）的 `tests/evals/`。

- 改评测：在本目录提交并推送（推到本仓库）。
- 本体跟随：在本体仓库执行 `git submodule update --remote tests/evals`，再提交指针变更。
- 克隆本体：`git clone --recursive <本体仓库地址>`；已克隆的补一句 `git submodule update --init`。

对 kb 做**分层量化评测**：被测对象是「建库机制 × 检索机制」的完整栈，逐层归因。对应 `docs/设计与实现说明.md`「后续方向」第 2 条——建立索引与检索质量的量化基线。

自 2026-12-01 起，评测在**真实使用形态**上跑：被测服务是评测栈（按仓库 compose 起的容器里的 kb-mcp），答题会话按真实成员会话装配（常驻指引 + 技能 + 经 MCP 连栈 + 指定模型）。设计与理由见 `docs/superpowers/specs/2026-12-01-kb-eval-real-form-design.md`，决策见 `docs/decisions/2026-12-01-01-评测按真实使用形态装配定案.md`。评测回答的是「在指定数据集上，检索与回答的效果好不好」；研究问题、数据集、指标与判读规则沿用 `docs/proposals/2026-10-22-评测方案.md`。

## 评测矩阵（三轮归因设计）

```
A 轮：裸语料 + kb_search              → 测嵌入与向量库底子
B 轮：裸语料 + 完整检索纪律            → A→B 差值 = 检索机制增益
C 轮：kb-ingest 完整建库 + 检索纪律    → B→C 差值 = 建库机制增益
```

| 轮次 | 测试文件 | 会话 runner | 期望路径来源 |
|---|---|---|---|
| A 基底 | `test_frames.py` / `test_crud_rag.py` | 无（进程内调 kb_search） | golden `expected_paths` |
| B/C 两态端到端 | `test_e2e_frames_small.py` / `test_e2e_crud_small.py` / `test_e2e_frames.py`（`KB_EVAL_STAGE=b|c`） | `scripts/run_e2e.py` | 解析结果文件：按正文指纹在库里定位期望文档，B 态、C 态同一原则（`expected_paths.py`） |

## 基线（真实使用形态）

换到真实使用形态后基线重新建立：每个数据集、每种库状态至少跑两遍，两遍的差落在噪声带内才算站得住。表头必须带齐：镜像编号、剧本指纹、指引指纹、模型、CLI 版本——它们都记在每条结果的 `assembly` 里。

| 实验 | 题数 | CitationRecall | CitationValidity | AnswerCorrectness | 镜像编号 | 剧本指纹 | 指引指纹 | 模型 | CLI 版本 |
|---|---|---|---|---|---|---|---|---|---|
| B 态（frames_small，第 1 遍） | | | | | | | | | |
| B 态（frames_small，第 2 遍） | | | | | | | | | |
| B 态（crud_small，第 1 遍） | | | | | | | | | |
| B 态（crud_small，第 2 遍） | | | | | | | | | |

> **下面各节是 2026 年 10 月在本地文件形态下测得的旧基线，不可与上面的新基线横比。** 当时的会话靠评测机自己供给技能、工具是本地文件工具、服务在 .venv 里起，与现在的评测条件不同。保留它们只为查阅当时抓到的问题与分析结论。

## 旧基线：本地文件形态（2026-10-13，round 1；不可与新基线横比）

嵌入 bge-m3、裁判 Doubao-DeepSeek-V3（均内网端点）。

### A 轮（检索基底）

| 数据集 | HitRate@8 | MRR@8 | ContextualRecall |
|---|---|---|---|
| CRUD-RAG（150 题，2125 篇语料） | **1.000** | **0.978** | **0.852** |
| FRAMES（100 题，600 页语料） | **1.000** | **0.934** | **0.192** |

> **2026-10-21 修正**：上表 HitRate=1.0 曾被表述为"bge-m3 总能把正确页面排进 top-8"——该结论在文档级覆盖视角下**不成立**：HitRate 是任一交集二值口径，frames_small 实测文档级召回仅 0.690（20/20 题存在同文档 chunk 挤占槽位，平均单文档最大占 4.3/8 槽）时 HitRate 仍为 1.000。正确表述：bge-m3 总能把**至少一个**正确页面排进 top-8；多跳题的**全部**期望文档常被同文档兄弟 chunk 挤出（详见 `docs/references/检索槽位挤占与文档级多样性调研-引擎框架应用系统与评测文献.md`）。

FRAMES 与 CRUD 的 Recall 落差（0.192 vs 0.852）是**本轮最有价值的基线信号**：bge-m3 总能把至少一个正确**页面**排进 top-8（配额轮前同文档挤占下亦然，见上方修正注），但多跳问题所需的具体**段落**常不在被检回的 chunk 里（裁判诊断例：「泗水/沂河流经济阜」不在任何检回节点中）——chunk 级证据覆盖是多跳场景的主要瓶颈，也是切块策略与两路协同改进的靶点。

### A 轮 round 2（2026-10-21，DocRecall 指标 + kb_search 文档级配额）

本轮新增确定性指标 **DocRecall@8**（top-8 唯一路径覆盖期望路径比例，分母=全部期望路径——现有 HitRate/MRR/ContextualRecall 均无法度量文档级覆盖，见调研 §6），并给 `kb_search` 加**文档级配额**（宽窗口 `max(64, limit*8)` 取候选 → 按 path 分组每文档至多 `doc_quota` 块 → 不足按分数回填；默认 `doc_quota=1`）。

**配额消融**（`scripts/quota_ablation.py`，frames_small 20 题、C 轮建库态、确定性单轮）：

| quota | DocRecall@8 | HitRate@8 | MRR@8 | 回填率 |
|---|---|---|---|---|
| None（无配额，旧行为） | 0.690 | 1.000 | 0.867 | 0 |
| 1（**默认**） | **0.877** | 1.000 | 0.875 | 0.20 |
| 2 | 0.771 | 1.000 | 0.867 | 0.05 |
| 3 | 0.707 | 1.000 | 0.867 | 0 |

quota=None 精确复现调研基线 0.690、quota=1 复现调研去重模拟 0.877（口径对齐 sanity check 通过）。选档判据（判读护栏）：DocRecall 档间差远超 0.05 且 HitRate/MRR 无回退 → quota=1 胜出；crud_rag 同口径确认中性（DocRecall 0.997 持平，单文档题不受伤）。

**crud_rag A 轮重定**（quota=1 默认生效，identifier `quota-crud-round-2`）：

| 数据集 | HitRate@8 | MRR@8 | DocRecall@8 | ContextualRecall |
|---|---|---|---|---|
| CRUD-RAG（150 题） | **1.000** | 0.978 | **0.997** | 0.845（裁判噪声带内，round 1 为 0.852） |

FRAMES 全量 A 轮本轮未重跑：`.tmp/frames` 沙箱已处 C 轮重组态（golden 平铺路径失效），B 态重建（601 页、2 万 chunk 全量嵌入）遇内网嵌入端点持续断连未完成——待端点稳定后重建 B 态沙箱（`KB_EVAL_SANDBOX=frames_b` 已支持指定重建沙箱）补跑；本轮以 frames_small 消融（上表）作为 FRAMES 系文档级覆盖证据。

### 端到端（headless claude 驱动 kb-retrieval 纪律）

| 实验 | 题数 | CitationRecall | CitationValidity | AnswerCorrectness | 平均检索轮次 |
|---|---|---|---|---|---|
| CRUD-RAG 全量 | 150 | 0.977 | 0.950 | 0.956 | — |
| **B 轮**（crud_small 裸库） | 77 | 0.994 | 0.981 | 0.968 | 1.57 |
| **C 轮**（crud_small 完整建库） | 79 | 0.981 | 0.960 | 0.978 | **1.22** |

**B→C 归因结论**：建库机制的净增益主要在**效率轴**（检索轮次 -22%，index.md 导航生效）；质量指标两轮均在 0.96+ 高位、差异在噪声区。C 轮的 CitationRecall 0.981 含一篇文档被建库过程丢失的扣分（见发现清单 F2）。

## 旧基线：本地文件形态（2026-10-16，round 2：FRAMES 端到端 + C 轮；不可与新基线横比）

嵌入与裁判同 round 1。CitationValidity 已修多级标题校验（见 F5），与 round 1 的 CRUD 数字不可直接横比（该修复对扁平标题语料无影响）。

| 实验 | 题数 | CitationRecall | CitationValidity | AnswerCorrectness | deepeval Pass Rate |
|---|---|---|---|---|---|
| **B 轮**（frames 裸库） | 100 | **0.715** | **0.848** | **0.838** | 69% |
| **C 轮**（frames 完整建库，600→648 文件 13 目录） | 100 | **0.680** | **0.813** | **0.832** | 72% |

**B→C 归因结论（英文多跳）**：质量轴**无净增益**——配对 18 升/64 平/18 降，三项指标差异均在噪声区。效率轴会话期内无法自报提取（见 F7），事后从 CLI 会话轨迹追算（n=100/100）：B 平均 58s、kb_search 1.58 次/题、Grep+Glob 3.96 次/题；C 平均 66s、kb_search 1.61 次、Grep+Glob **2.97 次（-25%）**——建库后文件系统探查减少四分之一（index.md 导航替代部分 Grep/Glob 摸索，与 CRUD 轮轮次 -22% 同向），但总时长反升 8s（读 index/更深目录树的代价，下轮细看）。分题型分层有真实信号：仅「多约束」类受益（+0.062），时间（-0.079）/表格（-0.115）/数值（-0.064）推理类回退；按跳数 2 文档题回退最明显（-0.098）。初步解读：主题目录对「同主题内找证据」有帮助，但多跳题的 golden 文档常被拆进不同主题目录，目录导航反而把检索偏向单一类别——与 A 轮瓶颈诊断一致（多跳缺的是**段落级证据覆盖**，建库机制解决的是导航）。本轮建库 600 篇**零丢失**（F2 未复发，指纹解析 0 missing）。完整归因分析（含导航面消费率 14/100、wiki 0/100 的轨迹观测与下一步改进方向排序）见 `docs/solutions/evaluation/frames-e2e-build-gain-analysis.md`。

## 旧基线：本地文件形态（2026-10-19，round 3：wiki 机制更新轮，frames_small；不可与新基线横比）

wiki 生成机制按 ADR 2026-10-19-01 更新（成篇准入双路：深度路实质讨论 ∥ 广度路跨文档实体；概念子树 2 软 3 硬层；实体页 synonyms 纪律）。新数据集 frames_small：round-2 golden 分层抽样 20 题（平均 4.2 期望文档，全多跳），语料 100 页（golden 84 + 干扰 16），建库单会话完成（100→134 文件、3375 chunk、零丢失、conformance 33/33 零违规）。嵌入与裁判同前。

| 实验 | 题数 | CitationRecall | CitationValidity | AnswerCorrectness | deepeval Pass Rate |
|---|---|---|---|---|---|
| **B 轮**（frames_small 裸库） | 20 | **0.531** | **0.706** | **0.880** | 60% |
| **C 轮**（frames_small 完整建库，新 wiki 机制） | 20 | **0.653** | **0.844** | **0.835** | 70% |

**B→C 归因结论（wiki 机制更新后首个正信号）**：

- 质量轴**首次出现净增益**：CitationRecall +0.122（配对 8 升/9 平/3 降），CitationValidity +0.138——round 2（旧 wiki 机制、100 题全量）两项分别为 -0.035/-0.035。AnswerCorrectness -0.045 在 n=20 噪声区；
- 效率轴增益放大：时长 68→46s（-32%，round 2 为 +8s）、Grep+Glob 4.60→3.00（-35%，round 2 为 -25%）、kb_search 1.05→1.55、Read 2.50→3.10（导航面与 wiki 页阅读替代盲探）；
- **wiki 消费从 0/100 → 3/20 会话 Read wiki 页**（kb_search 结果露出 wiki chunk 的会话 14/20）。被消费的恰是广度路聚合页（普利策得主群/诺贝尔谱系/量子物理诞生/奥斯卡）；两个 wiki 消费会话对应本题最大升幅（frames-504 +0.75、frames-234 +0.13）；
- wiki 包质量：22 页（概念 19/实体 3）、8 主题域、子树 1 层（≤2 软约束内）、**多锚点率 100%**、22 页全部锚点可定位（路径/行号/标题逐字三重校验零失败）。

新发现 F8/F9 见下。

### round 3 迭代三（2026-10-20）：kb-retrieval 剧本重设计——问题预判 + 判据落原文

同语料复测。本轮起点的教训：上一迭代（已撤销）把修复绑成「候选集全量 Read 枚举 + 三条硬规则 + 输出前自查」，四项指标虽全面上升（0.677/0.877/0.870/75%），但违反两条设计原则——**改动幅度过大**（非 smallest thing）、**全量 Read 违反渐进式披露**（时长 46→87s 翻倍）。重设计按两个维度分层：**问题预判**（点验证型单篇裁决即可／枚举筛选型先找汇总再逐名核实）+ **来源分层**（kb.search 原文预览不加强、wiki 页 sources 锚点必须跟进、index 按需 Grep），核实层级一律 Grep 优先、Read 兜底。对 SKILL.md 的净改动仅三处句子级编辑（问题预判小节 6 行、纪律 2 追加一句、证据格式追加一句），无新章节、无自查清单。

| 实验 | CitationRecall | CitationValidity | AnswerCorrectness | Pass Rate | 平均时长 |
|---|---|---|---|---|---|
| C 修复前（HEAD 基线） | 0.653 | 0.844 | 0.835 | 70% | 46s |
| 粗暴版（已撤销） | 0.677 | 0.877 | 0.870 | 75% | 87s |
| 重设计迭代 1 | 0.577 | 0.848 | 0.875 | 65% | 52s |
| **重设计迭代 2（定稿）** | **0.705** | **0.912** | 0.850 | **80%** | **48s** |

迭代 1 暴露新失败模式：agent 正确走了预判流程、找到 wiki 聚合页枚举出候选，却**把汇总页上的字段（授奖年份）直接当筛选判据**排掉候选——「先找现成汇总」反而授权了聚合页作答（hit_unread 12→29，Recall 跌至 0.577）。迭代 2 只改枚举型一条措辞：绑定对象从「候选名单」改为「判据字段」——**汇总只提供候选名单，筛选判据（年份/籍贯/属性）必须落到各候选自己的原文，确认与排除都要有原文依据并以引用体现**。复测四项指标全面超过粗暴版（Recall +0.028、Validity +0.035、Pass +5pp），时长回到基线水平（48s，未翻倍）。缺口分解（81 期望文档）：cited 70.4%、fmt **0**、read_uncited 3、nosurface **1**（基线 9）、hit_unread 20（24.7%）。

残留瓶颈与边界：①hit_unread 20 里 7 个来自 frames-324——golden 按「贡献年代在区间」解读（Einstein 1921 授奖在内），agent 按「授奖年代」严格排除，属题意歧义非纯纪律缺陷（该题 AnswerCorrectness 0.7，答案本身大体正确）；②其余 hit_unread 分散于点验证型题的「第二跳未问」，是下一攻击面。**方法论沉淀**：纪律措辞的绑定对象必须精确对齐失败模式——绑「候选名单」挡不住拿汇总页字段当判据，绑「判据字段落到原文」才拦得住；最小改动与渐进披露不是指标的对立面，分层核验（Grep 优先）用基线级时长拿到了更高指标。

## 旧基线：本地文件形态（2026-10-21，round 4：语料表格化 + 引用解析容错；不可与新基线横比）

两项确定性修复后的重定基线（修复内容见 F11/F12；单臂单跑，判读须参照 F10 方差带）：

| 实验 | CitationRecall | CitationValidity | AnswerCorrectness | Pass Rate | 平均时长 | Grep+Glob/题 |
|---|---|---|---|---|---|---|
| **B 轮**（裸库，4451 chunk） | **0.718** | **0.975** | **0.915** | 85% | 70s | 3.35 |
| **C 轮**（完整建库，100→118 文件 4522 chunk，零丢失） | 0.694 | **1.000** | 0.905 | 75% | 48.7s | 2.35 |

- **语料上限题解锁**：frames-532（名单表 No.3→Herm Gilliam 行）、frames-784（各届奖牌榜排名行）此前答案根本不在语料（表格被清洗剥掉，agent 诚实降级反被双指标扣分），现 B/C 两轮全绿；
- B 轮相对 round 3（0.531/0.706/0.880/60%）Recall +0.19、Validity +0.27——远超单跑方差带，是表格在场 + 解析容错的真实效应；C 轮质量轴与旧带持平（0.694 在 0.705-0.774 带下沿附近），效率轴增益回归经典形态（时长 -30%、文件系统探查 -30%）；
- 残余失败题全部为已知非语料问题：324（题意歧义）、404（golden 指名文档 vs 合法替代文档）、118/504/724（枚举筛选双峰行为），无新失败模式。

### round 4 前置：五轮剧本迭代空转与方差带测量（2026-10-20）

round 3 定稿后按「跑评测→选一个失败指标→改最小处→复跑」迭代五轮：三次句子级剧本编辑（点验证两腿核验/多实体比较路由/引用格式负例）单跑聚合分**全部低于**两次无改动基线跑，其中多实体路由一轮虽让目标题真实翻转（frames-118 0.43→0.71）却被同轮簇发的多 `#` 引用违规砸穿。同配置两次基线跑 CitationRecall 差 0.069（0.705 vs 0.774）——**单跑聚合分不能作为剧本改动的判据**（详见 F10），这直接促成了转向确定性修复的 round 4。

## 发现清单（评测抓到的真实缺陷）

- **F1 引用锚点不逐字**（CRUD 全量 7 例）：agent 引用三元组的标题是改写/截断的（如把正文新闻标题截短），非文件中逐字锚点——kb-retrieval 剧本应强调「锚点必须从原文/kb_search 返回的 heading 逐字复制」；另有 1 例裸答无引用。
- **F2 建库丢文档**（C 轮 1/229 篇）：kb-ingest 会话在目录归类搬移中丢失一篇 golden 原文（爱奇艺奇巴布，全树零命中）——逐字转录红线在某个执行路径被破。指纹解析（`resolve_expected_paths.py`）自动暴露。
- **F3 大库全量重建脆弱**：`rebuild_vectors.py` 嵌入调用无重试、无断点，内网网关在持续批量负载下会进入数分钟故障窗（随机卡批/404），20k+ chunk 全量重建单点失败即重来。kb-ingest 会话自己的解法（按目录分单元 manifest 重试）与评测侧解法（`scripts/embedding_proxy.py` 本地重试代理+节流）都已验证有效——**产品侧值得吸收**（嵌入调用加重试/分单元续跑）。
- **F4 会话超时丢失**：端到端 runner 单题 420s 超时丢 2-3 题/150（qa2 双文档题更慢），`--force` 可补跑。
- **F5 多级标题引用双缺陷**（FRAMES round 2，已修一半）：①指标侧——CitationValidity 原整串匹配 `head not in content`，而 kb_search 的标题路径是 `A > B` 连接形、文件里只有分级 markdown 标题，英文 wiki 深标题树下合法引用全被判无效（Pass Rate 52%→69%）；已改为按 ` > ` 逐段校验，对扁平标题向后兼容。②agent 侧——回答偶发用 `#` 连接标题层级（`X.md#A#B#L1-L1`）或回显 markdown 井号（`### Schools`），解析器按格式违规计无效（15/66 题出现）——kb-retrieval 剧本同 F1 方向：锚点须逐字复制 kb_search 返回形。
- **F6 建库 runner 超时崩溃**（已修）：`run_ingest.py` 原先不接 `TimeoutExpired`，单会话 3600s 到点直接崩；实测会话常在收尾校验阶段被掐（活已干完）。已改为超时接力下一会话，与 `run_e2e.py` 对齐。
- **F7 效率轴在英文语料不可测（已固化修复）**：检索轮次原靠从回答正文提取「共 N 轮」，CRUD 轮的中文轮次账本措辞统一、英文轮不统一（6/100 可提取）。正确修法不是改提示词，而是**宿主侧观测**：`run_e2e.py` 已改用 `--output-format stream-json` 收会话事件流，从 `tool_use` 事件计数（kb_search 次数 = 检索轮次、Grep+Glob = 文件系统探查）并掐表记 `duration_s`，落盘进每条记录、随 `additional_metadata` 下发——任何语言确定性可提取，不依赖自报。本轮 FRAMES 的效率轴数字即由此路径事后从 CLI 会话轨迹（`~/.claude/projects/<cwd 编码>/*.jsonl`）追算补齐。
- **F8 wiki 页被当引用证据**（round 3 发现，**迭代三已修并复测消除**）：agent 把 `wiki/科学/诺贝尔物理学奖谱系.md` 写进 [CITATIONS]——违反「wiki 只做线索，不作引用证据」纪律；副作用是 golden 原文档未被逐一落实。修复：证据格式「引用块只写原始文档路径——wiki/、index.md、cache/ 是线索层，不进引用」，复测 0/20 复发。wiki 聚合页替代原文枚举是效率与引用溯源的天然张力点——与「判据落原文」条款配套。
- **F9 引用块 `#` 连接标题层级复现**（round 3 发现，**迭代三已修并复测消除**）：`path#A#B#L1-L2` 形被解析器判无效——与 F5-agent 侧同根。修复：证据格式「锚点逐字 + 多级用 ` > ` 连接、不回显井号」，复测 fmt 缺口 6→**0**。
- **F10 单轮方差带不可分辨**（2026-10-20 发现，测量方法约束，非代码缺陷）：frames_small 同配置两次独立全量运行 CitationRecall 差 0.069（0.705 vs 0.774）、Pass 差 5pp，超过句子级剧本编辑的合理增益（±0.03-0.05）——枚举筛选型题（504/234/118）行为双峰（聚合页全枚举 vs 单篇窄裁决），一题摆动即 ±0.03-0.08。**判读纪律**：剧本改动有效性须同臂复跑（每臂 n≥2）或靶向逐题验证（目标错例是否翻转），单跑聚合分不算数；向问题预判小节加句会扰动形态路由（kb_search/Read 次数同步下降），指标涨不能为加字辩护。
- **F11 模板转译表格结构性丢失**（round 4 已修）：roster/奖牌表等在 raw wikitext 里是模板占位（`{{NBA roster}}` 一类），只抓源码的清洗管线永远拿不到这些数据——旧语料两道题的答案根本不在场。修复：抓取缓存改存**双原始形态**（wikitext 源码 + 渲染页 HTML），物化时内联表从源码转、模板表从渲染页提取（词边界过滤导航表，`toccolours` 是名单表惯用样式须豁免），按表头去重；清洗只发生在物化时刻，清洗器再改进无需重抓（旧缓存因存清洗产物被迫全网重抓，此次一并纠正）。
- **F12 多 `#` 引用连坐清零**（round 4 已修，F5/F9 的解析侧收尾）：引用行多一个 `#`（`path#A#B#L1-L2` 形）原先整条进 `_unparsed`，Recall 与 Validity 双损失。修复：解析容错从行尾行号锚救回路径与行号（`_malformed` 标记），Recall 只看路径不再连坐，锚点逐字校验照常判无效——两指标分离计损。离线复验 6 个历史运行：簇发轮回收 +0.073、常规轮 +0.02-0.03。

## 组成

`tests/evals/` 里的文件名字都叫 `test_*.py`，但回答的问题不同，分两类看：

- **评测套件**回答「效果好不好」：要起会话、花钱，结论要过噪声带；
- **设施自检**回答「评测设施是否正常、是否按预期运转」：几分钟、结果确定，多数不用模型。

### 评测套件（测效果）

| 文件 | 角色 |
|---|---|
| `test_e2e_frames_small.py` / `test_e2e_crud_small.py` / `test_e2e_frames.py` | B/C 两态的会话评测（真实使用形态）：从指针取结果、从解析文件取期望路径、经 MCP 读库核对引用 |
| `test_e2e_crud.py` | crud_rag 全量会话评测；目前跑不了——golden 没有期望文档的正文指纹，期望路径无法解析 |
| `test_frames.py` / `test_crud_rag.py` | A 轮：进程内直调 kb_search 的检索评测（仍走 `kb_sandbox.py`） |
| `test_e2e_extraction.py` / `test_scoped_frames_small.py` | 提取链、标签圈定的进程内评测（仍走 `kb_sandbox.py`） |

### 设施自检（测试）

| 类 | 需要 | 在哪 |
|---|---|---|
| A 类 | 不用模型、不用容器 | `test_kb_client.py`、`test_expected_paths.py`、`test_stack_layout.py`、`test_materialize.py`、`test_prepare_frames_tags.py`、`test_prepare_crud_small.py`、`test_runs.py`、`test_e2e_suite.py`、`test_session.py`、`test_kb_stack.py`、`test_selfcheck.py`、`test_run_e2e_records.py`、`test_fingerprints.py`、`test_metrics.py`、`test_recall_breakdown.py`、`test_wiki_consumption.py`、`test_band_judgement.py`、`test_quota_guard.py`、`test_probe_gate.py` |
| B 类 | 容器（评测栈） | `test_stack_selfcheck_b.py`，设 `KB_EVAL_SELFCHECK=1` 才跑 |
| C 类 | 一次小会话，约 0.1–0.15 美元 | `scripts/selfcheck.py --with-session`：技能是否真的读得到、MCP 是否真的通——唯一必须用模型才能验的事。前两类没过时不跑它，不白花这次会话的钱 |

`test_preset_domains.py` 测的是门禁是否按预期，更接近产品的测试。

### 评测设施

| 文件 | 角色 |
|---|---|
| `kb_client.py` | 连评测栈的客户端：调 MCP 工具、上传语料、探活（标准库实现） |
| `stack_layout.py` / `kb_stack.py` | 评测栈的命名与路径；起停、装入语料、就绪核对、B 类与 C 类自检。评测栈按仓库 compose 起，部署目录当次生成、不入库 |
| `session.py` | 会话装配（常驻指引、技能、MCP、模型四样，只带这四样）、开头事件核对、轨迹解析 |
| `expected_paths.py` | 期望路径按正文指纹解析（B 态：按裸文件名定位、读正文核实） |
| `runs.py` / `scripts/fingerprints.py` | 「最近一次运行」指针；缓存键的单一计算入口 |
| `e2e_suite.py` / `metrics.py` | 评测套件共用的装载逻辑；确定性指标与裁判指标 |
| `scripts/run_e2e.py` | 检索 runner：先过设施自检，再逐题起成员会话；另有探针模式（进程内，走 `kb_sandbox.py`） |
| `scripts/selfcheck.py` | 设施自检入口：一条命令跑完 A、B，可加 C |
| `scripts/wiki_consumption.py` / `scripts/recall_breakdown.py` | 离线分析件：wiki 消费率；逐题引用召回缺口归因。只认 kb 动词 |
| `scripts/compare_runs.py` | 两份跑分对读，差小于噪声带标「噪声区不可判」 |
| `scripts/prepare_*.py` / `materialize.py` | 物化脚本。`--output-dir` 只输出语料与清单到 `tests/evals/.tmp/<数据集>-b/`，入库的 golden 不动，重新生成的 golden 与入库版本不一致就停下 |
| `kb_sandbox.py` | 进程内沙箱：A 轮、探针等仍在用；会话评测不再用它 |
| `scripts/run_ingest.py` | 建库 runner：第二步按真实形态重写，当前不可用 |
| `scripts/resolve_expected_paths.py` / `scripts/quota_ablation.py` / `scripts/embedding_proxy.py` | 进程内套件仍在用的件：建库后指纹解析、文档配额消融、嵌入端点重试代理 |
| `baselines/bands.json` / `baselines/probe_<dataset>.json` | 噪声带库（数据集 × 指标）；探针基线 |
| `datasets/*.json` | golden 数据集（**入库**） |
| `.tmp/` | 评测栈部署目录、物化语料、期望路径解析结果、会话结果与轨迹（**不入库**，可重建） |

## 用法

命令都在仓库根执行。`crud_small` 把命令里的 `frames_small` 换掉即可；`--tag c`（建库后）在第二步交付。

```bash
# 0. 准备：评测向量库、评测环境变量、会话用的模型
docker start kb-eval-pg
set -a && source tests/evals/.tmp/deploy-local.env && set +a     # KB_PG_*、KB_EMBEDDING_CONFIG、裁判密钥
KB_EVAL_MODEL=<模型>                                             # 会话用的模型，runner 没有缺省值

# 1. 设施自检：A 类单测 + 评测栈就绪（首次会构建镜像、装入语料、建向量）+ B 类 + C 类
python tests/evals/scripts/selfcheck.py --dataset frames_small --with-session --model "$KB_EVAL_MODEL"

# 2. 跑会话：每题一个成员会话，按 id 幂等缓存，可断点续跑（开跑前会再过一遍自检）
#    跑完打印「落盘 X / 目标 N 题」；有题没落盘时退出码是 5，再跑一次同样的命令会补上
python tests/evals/scripts/run_e2e.py --dataset frames_small --tag b --model "$KB_EVAL_MODEL"

# 3. 打分（评测栈要在运行：引用核对经 MCP 读库里的文件；结果没有覆盖全部题目时套件会退出）
.venv/Scripts/deepeval.exe test run tests/evals/test_e2e_frames_small.py -n 5 -i -s \
    --output tests/evals/.tmp/e2e/score_frames_small_b_p1.json

# 4. 复跑第二遍（覆盖主缓存，前一轮的留档副本在 archive/），再打分，两遍对读
python tests/evals/scripts/run_e2e.py --dataset frames_small --tag b --model "$KB_EVAL_MODEL" --force
.venv/Scripts/deepeval.exe test run tests/evals/test_e2e_frames_small.py -n 5 -i -s \
    --output tests/evals/.tmp/e2e/score_frames_small_b_p2.json
python tests/evals/scripts/compare_runs.py frames_small \
    tests/evals/.tmp/e2e/score_frames_small_b_p1.json tests/evals/.tmp/e2e/score_frames_small_b_p2.json
```

离线分析与评测栈的起停：

```bash
python tests/evals/scripts/wiki_consumption.py --dataset frames_small --tag b     # wiki 消费率
python tests/evals/scripts/recall_breakdown.py --dataset frames_small --tag b     # 逐题引用召回缺口归因
python tests/evals/kb_stack.py up frames_small b       # 起栈 + 装入语料 + 建向量 + 就绪核对
python tests/evals/kb_stack.py stop frames_small b     # 停栈，数据卷与数据库保留
python tests/evals/kb_stack.py destroy frames_small b  # 连数据卷与数据库一起清
```

重新物化 B 态语料（物化缓存变动后才需要；入库的 golden 不动）：

```bash
python tests/evals/scripts/prepare_frames_small.py --output-dir tests/evals/.tmp/frames_small-b
python tests/evals/scripts/prepare_crud_small.py --output-dir tests/evals/.tmp/crud_small-b
```

### 效率轴

全部从会话轨迹的工具调用里数，只数调用成功的，不依赖会话自报：

- 探查次数 = `kb_glob` + `kb_grep` + `kb_ls`
- 读原文次数 = `kb_read`
- 语义检索次数 = `kb_search`
- 本地工具调用次数 = `Read` + `Grep` + `Glob`，应当接近零。不为零说明会话拿本地工具去查知识库，是技能里点名的失败模式

另有只记录、不判分的观测量，在每条结果的记录里：这个会话有没有加载技能（`skill_loaded`）、被拒绝的调用（`denied`，会话想用没预先放行的工具）、花费与 token 用量（`cost_usd`、`usage`）、装配信息（`assembly`：模型、CLI 版本、镜像编号、git 提交、剧本指纹、指引指纹、加载的插件）。

### 探针（进程内）

```bash
KB_EVAL_SKIP_JUDGE=1 .venv/Scripts/python.exe tests/evals/scripts/run_e2e.py --dataset frames_small --probe
```

分钟级确定性回归：分层锁定约 20 题直调 kb_search 出三项指标，与基线比对。它仍走 `kb_sandbox.py` 的进程内沙箱，迁到评测栈另议。

## 验收梯子（2026-11-16）：分钟级探针、指纹缓存与判读纪律

检索侧改动「改一版验一版」的三件套，全部确定性、无需 LLM 裁判：

- **探针**：`KB_EVAL_SKIP_JUDGE=1 .venv/Scripts/python.exe tests/evals/scripts/run_e2e.py --dataset frames_small --probe`——分层锁定的 ~20 题直调 kb_search，分钟级出 HitRate/MRR/DocRecall@8 三指标，逐题明细落 `.tmp/probe/`。首跑把结果记为基线（`baselines/probe_<dataset>.json`），此后每跑先比对基线；题目、语料或嵌入模型任一变动即拒比并提示重定基线。跑前健全检查：语料未被向量库覆盖、换模未重建会点名拒跑，不静默测旧向量。scoped 指标同属确定性、不依赖裁判：`test_scoped_frames_small.py` 在 tagged frames_small 上直调 kb_search 的 `tag_include`/`tag_exclude`，指标与断言全部由语料标签事实判定。
- **指纹键控缓存**：run_e2e 结果缓存文件名共七段——数据集、语料、剧本、常驻指引、镜像五段指纹，加模型与状态（`scripts/fingerprints.py` 单一构造点，runner 与评测套件同键锁步）——任一变动即换新缓存文件，旧跑分不会冒充新配置的结果。评测套件缺省按「最近一次运行」指针找结果，环境变量 `KB_EVAL_RESULTS` 可指定另一份（比如第二遍跑完后回头给第一遍的留档打分）。全量轮每轮另落时间戳留档（`.tmp/e2e/archive/`），主缓存被复跑覆盖后前一轮仍可对读。
- **判读**：两份跑分对读用 `scripts/compare_runs.py`，逐指标比对组间差与噪声带（`baselines/bands.json`，按数据集×指标记录；frames_small 四确定性指标带宽 0.07，来自 F10 实测）。差小于带宽标「噪声区不可判」，无带组合拒判——F10 的「单跑聚合分不算数」由此固化进工具。**基线重定**：机制性修复（效应远超带宽）落地后手动重跑更新带库与探针基线，带宽值另测不改猜。

配套离线分析件（升格自 .tmp 临时脚本）：`scripts/recall_breakdown.py` 逐题期望文档五类归因（cited/fmt/read_uncited/hit_unread/nosurface），`scripts/wiki_consumption.py` wiki 学习包消费率。两者都按 e2e 记录内的会话轨迹路径锚（runner 落盘 `.tmp/e2e/sessions/`）取每题会话，无锚或轨迹已失的题显式跳过并列出，不再扫目录猜映射。

## 注意

- 评测开跑前先过设施自检；分数异常时也先跑自检，分清是设施坏了还是效果差了；
- 会话装配不符（技能没加载、工具不对、模型不对）时 runner 立刻停下（退出码 3），不留下看起来正常的结果；模型接口错误、超时的会话不落盘，下次运行重试——有题没落盘时 runner 的退出码是 5；
- 打分只认覆盖全部题目的结果：缺题时评测套件退出并点名缺哪几题。确要按部分结果打分，设 `KB_EVAL_ALLOW_PARTIAL=1`，这时的分数不能当全量的用；
- 评测栈一次只起一套（端口 18081，环境变量 `KB_EVAL_STACK_PORT` 可改）：换数据集时会自动停掉上一套（数据卷与数据库保留），要用时再 `up`。runner 只操作 `kb-eval-` 开头的 compose 项目，不碰手工测试栈；
- 打分时评测栈要在运行——引用有效性核对经 MCP 读库里的文件；换了数据集之后回头给另一个数据集打分，先把它 `up` 起来；
- 评测栈的数据库地址在生成的 `.env` 里写成 `host.docker.internal`（Docker Desktop 的写法）；换到 Linux 评测机要给 compose 加 `extra_hosts`，或在 `kb_stack.env_file_contents` 里改；
- 重新物化语料只写 `tests/evals/.tmp/<数据集>-b/`，入库的 golden 不动；重新生成的 golden 与入库版本不一致时脚本会停下，先查物化缓存再决定怎么办；`--output-dir` 只接受 `tests/evals/.tmp/` 之内的目录，指着别的目录会拒绝；
- 进程内套件（A 轮、探针等）仍用 `kb_sandbox.py`：五个 `KB_*` 路径变量加 `PGOPTIONS`，`SandboxKB` 已封装，勿手工拼 env；
- 两个数据集的测试文件分开跑（进程隔离沙箱 env）；会话与打分两步分离（会话贵、打分便宜，改指标不需重跑会话）；
- 会话丢失用 `run_e2e.py --force` 补跑。

## Roadmap（下一轮）

- 多跳证据覆盖攻关（A/B/C 三轮同向指认的瓶颈）：切块策略、两路协同、多跳检索的候选扩展；
- 点验证型题的「第二跳未问」（残留 hit_unread 的主要来源）与 frames-324 类题意歧义（贡献年代 vs 授奖年代）的判据处理；
- index.md 质量指标（条目忠实度裁判抽检）与 wiki 锚点漂移纳入轮次对比；
- Synthesizer 从自有 knowledge/ 生成 golden set（真实分布）；
- `@observe` tracing 埋点。
