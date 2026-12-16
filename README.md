# 检索质量评测套件（deepeval）

## 仓库说明

本仓库是检索质量评测套件的独立仓库，以 git 子模块挂载在本体仓库（KnowBase）的 `tests/evals/`。

- 改评测：在本目录提交并推送（推到本仓库）。
- 本体跟随：在本体仓库执行 `git submodule update --remote tests/evals`，再提交指针变更。
- 克隆本体：`git clone --recursive <本体仓库地址>`；已克隆的补一句 `git submodule update --init`。

对 kb 做**分层量化评测**：被测对象是「建库机制 × 检索机制」的完整栈——从语料物化、沙箱建库、kb_search 基底，到 kb-ingest / kb-retrieval 技能纪律，逐层归因。对应 `docs/设计与实现说明.md`「后续方向」第 2 条——建立索引与检索质量的量化评测基线。

## 评测矩阵（三轮归因设计）

```
A 轮：裸语料 + kb_search              → 测嵌入与向量库底子
B 轮：裸语料 + 完整检索纪律            → A→B 差值 = 检索机制增益
C 轮：kb-ingest 完整建库 + 检索纪律    → B→C 差值 = 建库机制增益
```

| 轮次 | 测试文件 | 会话 runner | 期望路径来源 |
|---|---|---|---|
| A 基底 | `test_frames.py` / `test_crud_rag.py` | 无（进程内调 kb_search） | golden `expected_paths` |
| B/C 端到端 | `test_e2e_crud.py` / `test_e2e_crud_small.py` / `test_e2e_frames.py`（`KB_EVAL_STAGE=b|c`） | `scripts/run_e2e.py` | b=原始平铺路径；c=`resolved.json` 内容指纹解析 |

## 基线分数（2026-10-13，round 1）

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

## 基线分数（2026-10-16，round 2：FRAMES 端到端 + C 轮）

嵌入与裁判同 round 1。CitationValidity 已修多级标题校验（见 F5），与 round 1 的 CRUD 数字不可直接横比（该修复对扁平标题语料无影响）。

| 实验 | 题数 | CitationRecall | CitationValidity | AnswerCorrectness | deepeval Pass Rate |
|---|---|---|---|---|---|
| **B 轮**（frames 裸库） | 100 | **0.715** | **0.848** | **0.838** | 69% |
| **C 轮**（frames 完整建库，600→648 文件 13 目录） | 100 | **0.680** | **0.813** | **0.832** | 72% |

**B→C 归因结论（英文多跳）**：质量轴**无净增益**——配对 18 升/64 平/18 降，三项指标差异均在噪声区。效率轴会话期内无法自报提取（见 F7），事后从 CLI 会话轨迹追算（n=100/100）：B 平均 58s、kb_search 1.58 次/题、Grep+Glob 3.96 次/题；C 平均 66s、kb_search 1.61 次、Grep+Glob **2.97 次（-25%）**——建库后文件系统探查减少四分之一（index.md 导航替代部分 Grep/Glob 摸索，与 CRUD 轮轮次 -22% 同向），但总时长反升 8s（读 index/更深目录树的代价，下轮细看）。分题型分层有真实信号：仅「多约束」类受益（+0.062），时间（-0.079）/表格（-0.115）/数值（-0.064）推理类回退；按跳数 2 文档题回退最明显（-0.098）。初步解读：主题目录对「同主题内找证据」有帮助，但多跳题的 golden 文档常被拆进不同主题目录，目录导航反而把检索偏向单一类别——与 A 轮瓶颈诊断一致（多跳缺的是**段落级证据覆盖**，建库机制解决的是导航）。本轮建库 600 篇**零丢失**（F2 未复发，指纹解析 0 missing）。完整归因分析（含导航面消费率 14/100、wiki 0/100 的轨迹观测与下一步改进方向排序）见 `docs/solutions/evaluation/frames-e2e-build-gain-analysis.md`。

## 基线分数（2026-10-19，round 3：wiki 机制更新轮，frames_small）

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

## 基线分数（2026-10-21，round 4：语料表格化 + 引用解析容错）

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

| 文件 | 角色 |
|---|---|
| `kb_sandbox.py` | 沙箱 KB：六 KB_\* 环境变量隔离（本机有部署锚点，缺一即漏真库）、构建互斥锁、真实/占位嵌入、部署密钥连带复制 |
| `metrics.py` | 确定性：RetrievalHitRate/MRR@8、DocRecall@8（文档级覆盖，配额改动的判读指标）、CitationRecall、CitationValidity；裁判：ContextualRecall、GEval(AnswerCorrectness) |
| `scripts/prepare_frames.py` | FRAMES 物化：TSV→wiki 抓取（action=raw 避限速+本地清洗）→分层抽样→语料上限（kb_search 全表扫描，语料过大查询过慢） |
| `scripts/prepare_frames_small.py` | frames_small 物化：round-2 golden 分层抽样 20 题 + 100 页语料（复用 frames 抓取缓存，全离线），指纹清单随物化产出（免 manifest 前置） |
| `scripts/prepare_crud_rag.py` | CRUD-RAG 物化（注意 questions/answers 是按字拆分数组，join 还原） |
| `scripts/prepare_crud_small.py` | C 轮小规模物化：**平铺**倒入（目录决策权归建库对象）+ 正文 sha256 指纹清单 |
| `scripts/prepare_frames_manifest.py` | FRAMES C 轮前置：对既有平铺语料补指纹清单（物化时没记，重物化会造假积压） |
| `scripts/run_ingest.py` | 建库 runner：headless claude 执行 kb-ingest 全流程（目录归类→转录→探测→index→向量同步→wiki），多会话接力至完成态，会话后隔离校验 |
| `scripts/resolve_expected_paths.py` | 建库后指纹→现路径解析（剥 frontmatter 哈希匹配；丢失即暴露） |
| `scripts/quota_ablation.py` | kb_search 文档级配额消融：quota∈{None,1,2,3} 确定性对照（DocRecall 主指标 + HitRate/MRR 反指标 + 回填/命中不足率），C 轮 resolved 口径优先 |
| `scripts/run_e2e.py` | 检索 runner：`claude -p` + `--strict-mcp-config`（沙箱 MCP）+ 只读工具白名单 + `[CITATIONS]` 结构化引用 + stream-json 轨迹解析（`duration_s`/`tools` 效率轴观测量，不依赖自报），JSONL 指纹键控缓存 + 时间戳留档 + 每题会话轨迹落盘（记录内路径锚） |
| `scripts/fingerprints.py` | 四指纹（数据集/语料/剧本/嵌入模型）与缓存文件名的单一计算入口——runner 写、套件读，同键锁步 |
| `scripts/compare_runs.py` | 两份跑分对读 + 噪声带自动标注（差 < 带宽标「噪声区不可判」，无带组合拒判） |
| `scripts/recall_breakdown.py` | 逐题 CitationRecall 缺口五类归因（cited/fmt/read_uncited/hit_unread/nosurface），按会话锚取轨迹 |
| `scripts/wiki_consumption.py` | wiki 学习包消费率离线分析（按会话锚取轨迹，无锚显式跳过） |
| `baselines/bands.json` | 噪声带库（数据集×指标）；`baselines/probe_<dataset>.json` 为探针基线（首跑自动记） |
| `scripts/embedding_proxy.py` | 嵌入端点本地重试代理（评测设施；见 F3） |
| `test_*.py` | pytest 套件（`deepeval test run` 驱动；frames_small 用 `test_e2e_frames_small.py`，与 frames 同构） |
| `test_scoped_frames_small.py` | 标签圈定确定性套件：tagged frames_small（B 轮平铺语料）上验证 `tag_include` 圈定（Scoped HitRate/MRR/DocRecall）与 `tag_exclude` 排除（断言），外加过滤回显与磁盘 frontmatter 标签事实的一致性对读 |
| `datasets/*.json` | golden 数据集（**入库**） |
| `.tmp/` | 沙箱库、物化语料、会话结果（**不入库**，可重建） |

## 用法

```bash
# A 轮（基底）
.venv/Scripts/python.exe tests/evals/scripts/prepare_crud_rag.py
.venv/Scripts/python.exe -c "import sys;sys.path.insert(0,'tests/evals');from kb_sandbox import SandboxKB;SandboxKB('crud_rag',embedding='real').build()"
.venv/Scripts/deepeval.exe test run tests/evals/test_crud_rag.py -n 5 -i -s

# 端到端（B/C）
.venv/Scripts/python.exe tests/evals/scripts/prepare_crud_small.py
.venv/Scripts/python.exe -c "…SandboxKB('crud_small',…).build()"        # B 轮裸库
KB_EVAL_STAGE=b .venv/Scripts/python.exe tests/evals/scripts/run_e2e.py --dataset crud_small --tag b
KB_EVAL_STAGE=b .venv/Scripts/deepeval.exe test run tests/evals/test_e2e_crud_small.py -n 5 -i -s
.venv/Scripts/python.exe tests/evals/scripts/run_ingest.py --dataset crud_small   # C 轮建库
.venv/Scripts/python.exe tests/evals/scripts/resolve_expected_paths.py --dataset crud_small
KB_EVAL_STAGE=c .venv/Scripts/python.exe tests/evals/scripts/run_e2e.py --dataset crud_small --tag c
KB_EVAL_STAGE=c .venv/Scripts/deepeval.exe test run tests/evals/test_e2e_crud_small.py -n 5 -i -s
```

```bash
# FRAMES 端到端（B/C，语料已物化、沙箱已建向量）
KB_EVAL_STAGE=b .venv/Scripts/python.exe tests/evals/scripts/run_e2e.py --dataset frames --tag b
KB_EVAL_STAGE=b .venv/Scripts/deepeval.exe test run tests/evals/test_e2e_frames.py -n 5 -i -s
.venv/Scripts/python.exe tests/evals/scripts/prepare_frames_manifest.py   # 必须在 ingest 之前（平铺形态采集指纹）
.venv/Scripts/python.exe tests/evals/scripts/run_ingest.py --dataset frames --max-sessions 12
.venv/Scripts/python.exe tests/evals/scripts/resolve_expected_paths.py --dataset frames
KB_EVAL_STAGE=c .venv/Scripts/python.exe tests/evals/scripts/run_e2e.py --dataset frames --tag c
KB_EVAL_STAGE=c .venv/Scripts/deepeval.exe test run tests/evals/test_e2e_frames.py -n 5 -i -s
```

环境开关：`KB_EVAL_EMBEDDING`（real｜placeholder 离线冒烟）、`KB_EVAL_LIMIT`、`KB_EVAL_STAGE`（b｜c）。大库建库建议先起 `embedding_proxy.py` 并把沙箱 embedding.json 的 base_url 临时指向它（见 F3）。

```bash
# frames_small 快速验证轮（20 题/100 页，~1.5h 含建库；机制改动后的回归首选）
.venv/Scripts/python.exe tests/evals/scripts/prepare_frames_small.py
.venv/Scripts/python.exe -c "import sys;sys.path.insert(0,'tests/evals');from kb_sandbox import SandboxKB;SandboxKB('frames_small',embedding='real').build()"
KB_EVAL_STAGE=b .venv/Scripts/python.exe tests/evals/scripts/run_e2e.py --dataset frames_small --tag b
KB_EVAL_STAGE=b .venv/Scripts/deepeval.exe test run tests/evals/test_e2e_frames_small.py -n 5 -i -s
.venv/Scripts/python.exe tests/evals/scripts/run_ingest.py --dataset frames_small --max-sessions 4
.venv/Scripts/python.exe tests/evals/scripts/resolve_expected_paths.py --dataset frames_small
KB_EVAL_STAGE=c .venv/Scripts/python.exe tests/evals/scripts/run_e2e.py --dataset frames_small --tag c
KB_EVAL_STAGE=c .venv/Scripts/deepeval.exe test run tests/evals/test_e2e_frames_small.py -n 5 -i -s
```

## 验收梯子（2026-11-16）：分钟级探针、指纹缓存与判读纪律

检索侧改动「改一版验一版」的三件套，全部确定性、无需 LLM 裁判：

- **探针**：`KB_EVAL_SKIP_JUDGE=1 .venv/Scripts/python.exe tests/evals/scripts/run_e2e.py --dataset frames_small --probe`——分层锁定的 ~20 题直调 kb_search，分钟级出 HitRate/MRR/DocRecall@8 三指标，逐题明细落 `.tmp/probe/`。首跑把结果记为基线（`baselines/probe_<dataset>.json`），此后每跑先比对基线；题目、语料或嵌入模型任一变动即拒比并提示重定基线。跑前健全检查：语料未被向量库覆盖、换模未重建会点名拒跑，不静默测旧向量。scoped 指标同属确定性、不依赖裁判：`test_scoped_frames_small.py` 在 tagged frames_small 上直调 kb_search 的 `tag_include`/`tag_exclude`，指标与断言全部由语料标签事实判定。
- **指纹键控缓存**：run_e2e 结果缓存文件名由数据集/语料/剧本/嵌入模型四指纹组成（`scripts/fingerprints.py` 单一构造点，runner 与四个打分套件同键锁步）——任一变动即换新缓存文件，旧跑分不会冒充新配置的结果。全量轮每轮另落时间戳留档（`.tmp/e2e/archive/`），主缓存被复跑覆盖后前一轮仍可对读。
- **判读**：两份跑分对读用 `scripts/compare_runs.py`，逐指标比对组间差与噪声带（`baselines/bands.json`，按数据集×指标记录；frames_small 四确定性指标带宽 0.07，来自 F10 实测）。差小于带宽标「噪声区不可判」，无带组合拒判——F10 的「单跑聚合分不算数」由此固化进工具。**基线重定**：机制性修复（效应远超带宽）落地后手动重跑更新带库与探针基线，带宽值另测不改猜。

配套离线分析件（升格自 .tmp 临时脚本）：`scripts/recall_breakdown.py` 逐题期望文档五类归因（cited/fmt/read_uncited/hit_unread/nosurface），`scripts/wiki_consumption.py` wiki 学习包消费率。两者都按 e2e 记录内的会话轨迹路径锚（runner 落盘 `.tmp/e2e/sessions/`）取每题会话，无锚或轨迹已失的题显式跳过并列出，不再扫目录猜映射。

## 注意

- 沙箱六 KB_\* 变量必须全设——`SandboxKB` 已封装，勿手工拼 env；
- 建库会话（run_ingest）放开 Write/Edit/Bash，靠会话后隔离指纹校验兜底（仓库 state/ 与部署库零变化）；
- 两个数据集的测试文件分开跑（进程隔离沙箱 env）；e2e 会话与打分两步分离（会话贵、打分便宜，改指标不需重跑会话）；
- 会话丢失用 `run_e2e.py --force`（或加长 `SESSION_TIMEOUT`）补跑。

## Roadmap（下一轮）

- 多跳证据覆盖攻关（A/B/C 三轮同向指认的瓶颈）：切块策略、两路协同、多跳检索的候选扩展；
- 点验证型题的「第二跳未问」（残留 hit_unread 的主要来源）与 frames-324 类题意歧义（贡献年代 vs 授奖年代）的判据处理；
- index.md 质量指标（条目忠实度裁判抽检）与 wiki 锚点漂移纳入轮次对比；
- Synthesizer 从自有 knowledge/ 生成 golden set（真实分布）；
- `@observe` tracing 埋点。
