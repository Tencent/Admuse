---
name: apo-pareto-causal-attribution
description: 多目标/多维度 Prompt 自动优化（APO）中，当出现多座不同维度的帕累托冠军（Pareto Ridges）且连续 REVERT 并在不同冠军 parent 间切换时，执行段级 DiffHunk 切分、逐案子维度得失归因、2x2 正交消融与单段剥离（LOO）、超模协同识别与帕累托极值锁定的通用方法论与执行协议。适用于任意双主尺/多指标 APO 场景（支持对话框交互执行与 APO 循环代码自动调用执行，两种方式完全同源同效）。
---

# 多目标 APO 帕累托冠军段级因果分析与正交消融（MR-SAR）通用 Skill

## 一、方法定位与解决的核心痛点

在多目标或多子维度 Prompt 自动优化（如双主尺 `Metric_A + Metric_B + Guardrail`，或包含 $M \ge 3$ 个评测维度的复杂任务）进入中后期时，常会遇到**「多脊跷跷板停滞（Multi-Ridge Seesaw Stall）」**：
1. 谱系中诞生了 $\ge 2$ 座分别在不同维度上占优的 `KEEP` 冠军（例如冠军 $P_1$ 在指标 A 上最高但指标 B 偏低，冠军 $P_2$ 在指标 B 上大涨但指标 A 微降），**不存在全维度通吃的单一绝对冠军**。
2. 选基准员（Chooser）在多座冠军 `parent` 之间反复横跳，而常规优化器（Optimizer）**不知道哪一段修改在抬升哪个指标、哪一段修改是防止崩盘的刚性护栏、哪一段修改是误伤另一指标的负向连带（Collateral）、哪几段之间存在不可拆分的超模协同（Supermodularity）**。
3. 此时继续让优化器按常规聚类整包改写（无论是 30% 大改还是 3% 盲目造新词），都会因破坏既有跨维平衡而连续 `REVERT`。

本 Skill 提供一套**场景无关（Scenario-Agnostic）、无需小样本造新因子、直接对已有帕累托冠军做段级（Span/Hunk Level）深度因果归因与正交消融**的标准闭环方法。无论是人工在对话框中让 Agent 执行，还是由 APO 循环代码自动调用单通大模型接口执行，均拥有相同的完整内联上下文视野与自主实验设计权。

---

## 二、何时触发？（四重完备触发判据 `detect_multi_ridge_stall`）

为了确保只在**「真停滞期 + 真多冠军分歧」**时启动因果分析（避免在初期大步长探索或单冠军场景下误触发），必须**同时满足以下 4 条判据**：

1. **判据 1（真·多冠军 $\epsilon$-帕累托前沿存在，$|\mathcal{F}| \ge 2$）**：
   - 在 $M$ 维指标空间 $\mathcal{D} = \{d_1, d_2, \dots, d_M\}$（自动读取当前任务配置的全部主指标及展开后的子维度）上，计算所有历史 `KEEP`（含 baseline）版本的 **$\epsilon$-帕累托非支配前沿（$\epsilon$-Pareto Frontier）$\mathcal{F}$**：
     $$\text{Dominates}_\epsilon(u, v) \iff \big(\forall d \in \mathcal{D},\; y_d(u) \ge y_d(v) - \epsilon\big) \;\wedge\; \big(\exists d_0 \in \mathcal{D},\; y_{d_0}(u) > y_{d_0}(v) + \epsilon\big)$$
   - 剔除所有被支配的旧版本后，非支配集合 $\mathcal{F} = \{P_1, P_2, \dots, P_K\}$ 满足 **$|\mathcal{F}| \ge 2$**（既包含单维第一的专精型冠军，也包含多维均衡型非支配冠军）。
2. **判据 2（连续未 KEEP 刀数跨越完整收敛周期）**：
   - 自最近一次 `KEEP` 以来，连续 `REVERT / SKIP` 刀数 $R_{\text{stall}} \ge \max(\text{lr\_escape\_stall} + 1,\; 5)$（默认 $\ge 5$ 刀）。
3. **判据 3（小修预算已触底确认，排除步长过大导致的假停滞）**：
   - 在本轮连续 `REVERT` 期间，编辑距离学习率（ASC）已下探至小修地板带（$\min \text{budget} \le 8\%$）或已触发过一次 `escape-reset`（证明大步长与小步长均已尝试失败）。
4. **判据 4（多座冠军底座均被尝试且主底座充分证伪）**：
   - 连败期间选基准员尝试过的不同 `KEEP parent` 数量 $\ge 2$，且尝试最多的主冠军底座已连续失败 $\ge 3$ 刀。

---

## 三、六大核心方法论原则（任何场景通用）

1. **全景上下文自主探查（Full-Context & Case-Level Evidence Inspection）**：
   - 因果分析绝不是只看截断摘要的文字游戏。模型必须结合已完整内联的 `DiffHunk` 原文、各版本完整的目标 Prompt 文件、以及每次跃迁中**具体修好（Fixed）与改坏（Broken）的样本题号及评审/评测败因**（全部证据已 100% 内联在输入包中，无需调用外部文件工具），打通「**Prompt 具体条款写法 $\to$ 模型中间推理与规划行为 $\to$ 产物变化 $\to$ 各主尺与子维度得失**」的完整因果链。
2. **以拆解验证已有帕累托冠军为主，辅以可选微创补丁（Zero-Invention Ablation + Optional Micro-Patch，微创补丁严禁过拟合）**：
   - 多座 `KEEP` 冠军能各自拿到某维度的历史最高分，说明能涨分的有效规则**已经写在它们各自的 diff 里**。消融主矩阵严格基于已有冠军之间的 `DiffHunk` 子集做消融与重组（零未验证新造词）；若通过逐案败因定位到后序冠军存在极个别明确的局部漏网败因，允许在 100% 锁死核心机制段的前提下额外设计 1 组编辑距离 $<1\%$ 的靶向微创补丁对比验证。**但微创补丁必须提炼为一类商品/行业或通用机制的普适规则，严禁针对单道测试题做直接或变相过拟合！**
3. **演进树段级切分（Steiner Tree Hunk Decomposition）+ 语义机制组聚合（防组合爆炸）**：
   - 连接 $\mathcal{F} = \{P_1, \dots, P_K\}$ 的最小谱系演化子树（Lineage Steiner Tree）上的每条边 $(u \to v)$，按连续行块切分为 `DiffHunk`（`T1_H1..Hn`、`T2_H1..Hm`）。
   - **语义归并原则**：同一机制在「任务/输出格式」、「正文规则」与「末尾自检清单」中的同步修改属于**共指呼应段（Co-referential Spans）**。当两个版本间 `DiffHunk` 较多（如 $>6$ 个）时，严禁机械地对数十个细碎 Hunk 逐一做单段 LOO（会导致计算开销激增且无区分度），必须先按因果功能聚合成 $2\sim 5$ 个语义机制组 $\mathcal{M}_1, \mathcal{M}_2, \dots$，每次精选 **3～8 组最具信息量的正交消融实验**。
4. **全量多次复测均值 + 单轮极差 + 逐案得失（$\ge 2/3$ 共识）认账，禁用小样本贴标签**：
   - 单次 `r1` 或小样本的采样方差极大，极易与全量多次均值反号。所有消融实验必须在全量评测集上跑满 $R$ 次复测（默认 $R=3$），同时考察**多次均值、单轮上下沿极差（如 `r1/r2/r3` 稳定性）以及每个维度/子维度的逐案修好数（Fixed）、改坏数（Broken）与具体败因**。
5. **噪声带容忍（Noise Floor $\epsilon_{\text{noise}} \approx 2.0\text{pp}$）与超模协同识别**：
   - 相对某座参考冠军，若某指标回撤在 $\epsilon_{\text{noise}}$（默认 `2.0pp`）以内，视为采样噪声内**不伤**；
   - 目标是找到相对某座（或全部）帕累托冠军**「所有主指标不伤（回撤 $\le 2.0\text{pp}$）且至少一维显著提升（$\ge 2.0\text{pp}$），或双主尺同步净提升」**的版本。
6. **★反过拟合准则与语义级自检（规划与裁定全程强制对齐反过拟合红线）**：
   - **重要提醒**：离线校验脚本（如 `validate_candidate.py`）仅做基础红线拦截（为避免代码误拦正常规则，脚本不会穷尽拦截所有变相过拟合写法）。**在因果诊断、设计微创补丁（`patch_micro`）、裁定胜出版本及撰写 `state/lessons.md` 经验的全过程中，必须自觉且严格地遵守以下全部反过拟合准则**：
     1. **允许（通用规律总结）**：可以将诊断（含看图/逐案败因）发现的问题总结成**一类商品/服务/行业/题型**的通用规律，或者总结成通用的规划、选图与生成机制规律（以及基线原有的通用格式示意如 `#0`、`#1`、`图0`、`图1`）。
     2. **严禁（直接抄题与变相过拟合红线）**：
        - 严禁把案例号 / 题号或长数字标识（含测试集中出现的 `5~20` 位数字或长数字名称）写进可编辑 Prompt；
        - 严禁把只针对个例的参考图号 / 格号 / 帧号（如 `#3`、`#7`、`图3`、`图8/11`、`图1/10/13`）写进可编辑 Prompt；
        - 严禁在规则正文中出现 `-xxx-8位hex` 具体簇 ID、8 位十六进制后缀、具体簇编号（如 `类目-004`）或在正文中硬编码指定选 `example_1`/`example_2`/`example_3`；
        - 严禁把测试集里的具体品牌名、商铺/医院/机构/楼盘/书名、特定 SKU 规格参数词或单题文案直接写进可编辑 Prompt；
        - **严禁想任何其它办法绕过上述禁令去针对单道测试题做过拟合**（例如不得用测试集单题特有的卖点词或画面元素组合做一对一隐性查表分支、不得给某一题写逐格定制剧本、不得用拆字/同义替换/暗语编码等方式针对个例下指令）。

---

## 四、标准五步执行协议（SOP）

### Step 1：提取 $M$ 维帕累托前沿与最小演化子树（Steiner Tree）
- 对所有 `KEEP` 版本的全量复测均值计算 $\epsilon$-帕累托前沿 $\mathcal{F} = \{P_1, \dots, P_K\}$ 及每座冠军的优势维度画像 `specialty_profile`。
- 向上回溯求取 $\mathcal{F}$ 的最近公共祖先（LCA，$P_{\text{anc}}$），提取连接 $P_{\text{anc}}$ 与 $\mathcal{F}$ 各冠军的演化边 $(u \to v)$（如 $P_{\text{anc}} \xrightarrow{T_1} P_a \xrightarrow{T_2} P_b$）。

### Step 2：段级 DiffHunk 切分与逐案子维度得失及败因对齐
- 对每条演化边 $(u \to v)$ 切出完整 `DiffHunk`（不截断正文），标注所在章节标题、完整增删原文与声明的 `changes`。
- 读取 $u$ 与 $v$ 的全量复测明细与审查记录，统计每个主尺及子维度的宏观 $\Delta(\text{pp})$、逐案修好列表 `fixed_cases`（得分提升 $\ge 1/3$）、逐案改坏列表 `broken_cases`（得分下降 $\ge 1/3$）及具体失败原因摘要。
- 落盘至 `state/factor_analysis/multi_ridge_attribution.json` 与 `state/factor_analysis/multi_ridge_attribution.md`。

### Step 3：自主因果诊断与正交消融实验设计（3～8 组高区分度实验）
因果分析规划器直接基于已全量内联的 `multi_ridge_attribution.md`、各版本完整 Prompt 原文与逐案败因，深入剖析 `T1`（$P_{\text{anc}} \to P_a$）与 `T2`（$P_a \to P_b$）各段的作用机制，将 `DiffHunk` 划分为语义机制组（如主干机制组 $\mathcal{M}_1$ 与独立附带机制组 $\mathcal{M}_2$），自主设计 **3～8 组** 正交消融实验：
1. **正交 $2\times 2$ 对角块消融（检验主效应与超模交互效应）**：
   - `(0, 0)` 底座 $P_a$：不含 $\mathcal{M}_1$、不含 $\mathcal{M}_2$（已有全量复测）；
   - `(1, 1)` 底座 $P_b$：含 $\mathcal{M}_1$、含 $\mathcal{M}_2$（已有全量复测）；
   - **`(1, 0)` 消融组 A（只留 $\mathcal{M}_1$，剥离 $\mathcal{M}_2$）**：检验 $\mathcal{M}_2$ 是否为伤害另一指标的负向连带段；
   - **`(0, 1)` 消融组 B（剥离 $\mathcal{M}_1$，只嫁接 $\mathcal{M}_2$）**：检验 $\mathcal{M}_2$ 单独对各指标及子维度的净贡献。
2. **关键子机制或跨章共指段剥离消融（Leave-One-Out, LOO）**：
   - 在 $P_b$ 上逐一剥离 $\mathcal{M}_1$ 内部的关键章节段/子机制组（或检验回退 $T_1$ 中疑似压低某子维度的段），验证是否存在可单独剔除的冗余/有害段，或实证各段之间是否为不可拆分的跨章共指呼应与刚性护栏。
3. **可选微创正交补丁（Micro-Orthogonal Patch，编辑距离 $<1\%$，严禁针对个案过拟合）**：
   - 若通过逐案败因发现 $P_b$ 在某指标上存在个别可精准定位的局部漏网败因（如负面提示词触发畸变、跨章条款边界冲突），可在 100% 锁死 $P_b$ 核心机制段的前提下设计 1 组 $<1\%$ 编辑距离的微创补丁（通过 `line_replacements`）一并送测。
   - **★微创补丁严禁过拟合硬约束**：微创补丁必须提炼为**一类商品/行业或通用机制的普适规则**，**严禁借微创补丁之名针对单道测试题做任何形式的过拟合**（严禁写入题号/长数字、只针对个例的 `#3`/`图8/11`、具体簇 ID、专有品牌/商铺/机构/SKU 词，**严禁想任何其它办法绕过禁令去针对单道测试题做过拟合，例如不得通过单题特有的卖点词或画面元素组合构造一对一隐性查表分支、不得给某一题写定制补丁**）。

### Step 4：全量复测验证与四类因果定性（4-Type Causal Classification）
将所有消融候选跑满 $R=3$ 次全量评测，汇总均值、单轮表现（`r1/r2/r3`）与逐案得失至 `state/factor_analysis/ablation_summary.json` 与 `.md`。根据实测矩阵将 `T1` 与 `T2` 的每个机制段归入以下四类之一，将完整的「`## 核心归因与结论`」写入 `ablation_summary.md`，并裁定本轮最终胜出版本（**裁定时必须同步执行反过拟合审查：若某微创补丁候选含针对单题的直接或变相过拟合规则，严禁将其裁定为胜出冠军**）：

| 因果类型 | 实测判据（全量多次复测均值 + 逐案得失） | 裁定动作 | 典型机制特征（跨场景通用） |
|---|---|---|---|
| **1. 纯正向驱动段（Positive Driver）** | 加入后目标指标或子维度显著提升（$\ge \tau_{\text{lift}}$），其余指标回撤 $\le \epsilon_{\text{noise}}$ | **必须保留** | 针对特定子维度的独立正向规则、格式规范或结构清洗条款，加入后直接拉升目标尺且不干扰其余尺 |
| **2. 刚性护栏防线段（Rigid Guardrail）** | 剥离或回退后导致某一主尺/护栏尺发生灾难性暴跌（$\gg \epsilon_{\text{noise}}$）或大批样本违规/幻觉 | **严禁回退** | 防幻觉、防跨样本串抄、防格式越界或合规底线的刚性约束段（一旦回退会导致对应主尺或护栏大幅崩盘） |
| **3. 负向连带干扰段（Negative Collateral）** | 剥离后受损指标显著回升（$>\epsilon_{\text{noise}}$），且原目标指标不跌 | **剥离该段，采用消融重组版作为新 KEEP** | 若 `(1,0)` 或某 LOO 组在所有主尺上均优于/不劣于 `(1,1)` 与 `(0,0)` 且消除跨尺误伤实现净突破，直接采纳该重组版 |
| **4. 超模协同绑定组（Supermodular Bundle）** | `(1,0)` 与 `(0,1)` 拆开后均大幅劣化，唯独 `(1,1)` 合体时目标尺大幅跃升且另一尺在 $\epsilon_{\text{noise}}$ 内不伤；且 LOO 拆任何子段均因跨章矛盾暴跌 | **完整锁定 `(1,1)` 为帕累托最优冠军，不做增删** | 跨章节共指呼应的主干规则组 $\mathcal{M}_1$ 与配套边界防线组 $\mathcal{M}_2$：单留其一均因规则断链或失去防线而大跌，唯独合体时实现帕累托最优 |

### Step 5：产物归档、单节经验沉淀与循环续接
1. **统一妥善管理测试与分析文件**（不污染主谱系历史，所有消融测试均归档于 `state/factor_analysis/`）：
   - `state/factor_analysis/multi_ridge_attribution.json` & `.md`（帕累托前沿、演化树、完整 `DiffHunk` 与逐案得失及败因）
   - `state/factor_analysis/ablation_summary.json` & `.md`（含全量复测实验矩阵表、单轮明细、逐案得失与完整的「`## 核心归因与结论`」）
   - `state/factor_analysis/ablation_runs/`（所有消融测试 run 目录的软链集合）
   - `state/factor_analysis/agent_causal_plan.json` & `agent_causal_conclusion.json`（因果规划与裁定结构化记录）
2. **历史经验只写一节精炼总结（`state/lessons.md`）**：
   - 将整个多脊因子分析作为主谱系中的 **1 轮迭代（KEEP）** 记入 `lineage.json` 与 `state/lessons.md`；
   - 该节经验严格控制在四段以内：① 触发背景与本刀机制、② 因子分析全量消融实测结果（含各脊、$2\times 2$、LOO 的主尺/子维度/护栏均值与关键单轮/逐案现象）、③ 核心归因结论与帕累托极值裁定、④ `state/factor_analysis/` 下关键文件路径索引。
3. **重置停滞计数并无缝衔接后续流程**：
   - `scope_control.stall` 归零，`lineage.champion` 锁定为胜出的帕累托冠军（或胜出的消融重组版），`phase` 回到 `"choose"`，后续无缝衔接系统指令压缩（Pruning）或下一代 APO 迭代。

---

## 五、在不同场景下的直接调用方式

### 方式 A：在 APO 自动循环中由代码自动触发并执行（全自动无人值守）
在 `scalpel-apo` 中，无需人工干预：
- 当外循环 `apo-kit loop` 运行到满足 `detect_multi_ridge_stall` 四重判据时，`Loop._choose()` 会自动进入 `factor_analysis` 阶段，调用 `run_agent_driven_factor_analysis(cfg, lineage, state)`：
  1. 自动生成未截断的完整 `multi_ridge_attribution.md/.json`（含逐案修好/改坏题号与具体败因）；
  2. 自动注入本 `SKILL.md` 并调用 `causal_attribution_plan` 自主诊断 `T1/T2` 各段因果并设计 3～8 组高区分度消融实验；
  3. 自动合成消融候选并执行/汇总 $R$ 次全量评测，生成 `ablation_summary.md/.json`（含单轮明细与逐案得失）及 `ablation_runs/` 软链；
  4. 自动调用 `causal_attribution_conclude` 完成四类因果定性、补全 `ablation_summary.md` 的「`## 核心归因与结论`」、选出帕累托最优版本、写入 `state/lessons.md` 单节精炼总结，并作为一轮 `KEEP` 写入 `lineage.json` 后继续向后运行。

### 方式 B：通过 CLI 对任意已有实验目录单独触发或重跑因子分析
```bash
PYTHONPATH=/path/to/scalpel-apo python3 -m apo_kit.cli \
  --config /path/to/your_example/apo.yaml ridge-attr --run-factor-analysis
```
- 仅加 `ridge-attr`：生成 `state/multi_ridge_attribution.md` 与 `.json` 诊断报告；
- 加 `--run-factor-analysis`（可配合 `--no-eval` 仅复用已有消融评测结果重新归因裁定）：直接跑完「段级切分 $\to$ 消融规划与评测 $\to$ 归因裁定 $\to$ 归档 `state/factor_analysis/` 与写入单节经验」全流程。
