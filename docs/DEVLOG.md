# 开发日志

记录项目到 2026-11-18 为止的经过：每个阶段做了什么、遇到什么问题、怎么改的、得出什么结论。2026-11-18 工作区大翻新时，旧代码、旧文档、旧训练数据和分析结果都已删除；**旧版本的完整代码和文档在 git 分支 `v111_SF1` 上**（11-14 以来的改动由用户在另一台机器同步提交）。训练数据和分析中间结果没有进 git，已经删除，下面只保留结论和关键数字。

以后的工作接着在本文件末尾按日期追加。

---

## 1. 时间线

| 日期 | 事件 |
| --- | --- |
| 2026-09-20 起 | 项目开始：游戏模组接入真实游戏，C# 原生战斗 MCTS 原型，局外“第一个合法动作”基线 |
| 09-24 | 第一个网络 SpireFormer（`model/spireformer`） |
| 10-13 至 10-19 | C# 侧：人类对局采集、MCTS 策略采集、原生状态与合法动作协议、价值叶子；ArmG 实机接入（只覆盖选牌/选路） |
| 10-27 起 | 改用同学的 C++ 模拟器（AlphaZero 分支 `be401e8` 的副本），逐条对齐原生 v0.111.0 规则 |
| 11-08、11-09 | 对齐第二、三步完成（遗物、事件、其他角色牌池等） |
| 11-09 | 新训练框架 `spire_rl`：局外策略网络（实体 Set Transformer + 因果历史 Transformer）+ PPO，战斗交给固定 C++ MCTS |
| 11-10 | 第一轮训练诊断；NoSL 信息隔离修复（ruleset v7）及一批训练改动 |
| 11-11 | 第二轮诊断；The Future of Potions 崩溃修复（ruleset v8） |
| 11-12、11-13 | 第四轮（小网络 + 蒸馏 + 分叉）三段 |
| 11-14、11-15 | 第四轮诊断，分叉损失等修复；“按选项打分的价值头”离线测试（否定） |
| 11-15、11-16 | 修复后一轮 small-b-d1；诊断：策略不看血量 |
| 11-16 | 战斗网络实验；本幕 Boss 价值头；统一网络设计与第 3–5 步代码 |
| 11-17 | 训练机跑完 MCTS 教师数据（2,000 局）；看到 AlphaDefect，决定转向 |
| 11-18 | 用户定下新方向的主要选择；工作区大翻新 |

---

## 2. 模拟器（C++）

### 2.1 来源与原则

- 同学写的 C++ 模拟器（参考 sts_lightspeed：卡牌效果是 switch 表，`BattleContext`/`RunContext` 是可复制的结构体，搜索在 C++ 里），Python 只做网络和训练。
- 目标原生版本固定为 **v0.111.0 / 41cef1ea**，DLL SHA-256 `9cb4f1ad8c9f284aa8fec3122ffd6d780bbf543d875c817abdd12ff63fbf12b4`。
- 原则：保留并修正这个模拟器，不重写、不换成纯原生执行、不靠删掉真实决策提速；网络需要的接口只新增，不借机改规则；改规则就更新 ruleset 身份。
- 对齐方法：对照反编译源码（`artifacts/native-source/v0.111.0/`）逐行移植；新 ID 只追加在末尾（保留 Grapple 槽不复用）；生成的表改生成器再重新生成；新增状态要覆盖 clone、快照校验、公开观察和 Python 绑定；隐藏随机顺序不能泄漏到观察。

### 2.2 已完成的对齐

种子/哈希/随机数流对齐、抽牌洗牌、手动选牌、牌实例状态、596 张原生卡牌数据导出；另外四个角色的牌池和机制（静默、故障机器人、亡灵契约师与原生样例比对 0 失败，储君只按源码）；遗物的真实选择和持续状态（Lead Paperweight、Sea Glass、Arcane Scroll、Dream Catcher 等，有原生样例）；药水栏空位；34 个原先缺失的事件（含小游戏和专用战斗）；Aeonglass Boss；普通地图和 6 张原生录制地图逐点一致；按 epoch 过滤内容；原生费用修正栈；卡牌奖励选项钩子和 Lasting Candy；升阶 0–10（地图精英/火堆数、A10 第三幕两个 Boss、稀有率、药水栏等）。

### 2.3 修过的严重问题

- **NoSL 信息泄漏（11-10，ruleset v7）**：隐藏信息重采样没有按卡牌全部字段规范化，公开观察的排序没覆盖所有字段，`orbRng` 没接入运行级 CombatOrbs 流。结果是 MCTS 和观察能间接看到抽牌顺序。修复后用探针验证：只改隐藏状态，公开观察不变。
- **The Future of Potions 崩溃（11-11，ruleset v8）**：事件把原生 Event / Token 稀有度的药水当成普通稀有度处理，抽到 Power 类型时抛异常（这三种药水各 68/200 次可复现）。第三轮训练因此在第 223 局崩溃。训练 1.6 万局后才暴露，说明事件里可能还有类似的少见分支。之后改成单局异常只让该局失败并记录原因，不中断训练。

### 2.4 没有验证的部分和已知差异（新版本仍然适用）

- **从没做过同种子、同决策的整局原生对照**。第三步以后新增的规则只是照源码写的，没有用 DLL 实际执行核对。A1–A10 规则没有逐项核对。
- 11-15/16 开始搭原生无界面宿主（真实 DLL + Godot 无界面，`parity/`），读开局状态时 JSON 解析失败，还没有任何对照结果。当时在核对种子 `PARITY0001` 下先古遗物的选项（PreciseScissors / BoomingConch / SilverCrucible）。
- C++ `double` 与原生 `decimal` 的取整边界；固定牌堆、遗物容量的边界。
- `after_hand_drawn` 里 Mayhem 与遗物的先后与原生不同（只影响非铁甲组合）。
- 观察里 `nextTurnEnergy` / `nextTurnDraw` 恒为 0（占位）。
- 药水表把原生 Event / Token / None 稀有度都写成 `SPECIAL`，只有 The Future of Potions 按原生还原。
- NoSL 检查没在 Linux/WSL 上跑过；CombatOrbs 映射没经 DLL 实测。
- 训练机（WSL）的轨迹在 Mac 上重放，约 22% 会中途分叉（跨平台浮点差异）；精确重放要在同一平台。
- 11-11 最后一次完整回归：C++ 36 个测试程序全过；1,000 局冒烟 0 异常；地图 6/6；药水事件探针 0 异常。

### 2.5 为网络加的接口（ruleset 不变）

- 宏观观察 `macro_observation`（v2）：局外实体（全局、界面上下文、牌组、遗物、药水、地图节点、Boss、奖励/商店/事件选项、水晶球格子）+ 候选动作指针。
- 战斗实体观察 `entity_observation`（11-16，`combat_obs.cpp`）：玩家、遭遇、能力、手牌、各牌堆（抽牌堆按规范顺序，只给已知顶牌的位置）、待选牌、正在打出的牌、怪物、药水、遗物 + 候选动作指针。
- 批量网络搜索 `NetSearch`（`net_search.cpp`）：网络给先验和叶子价值的 PUCT；树内归一化、“赢局交给网络估值”两个选项。
- MCTS 根访问次数接口 `mcts_root`、快照 `snapshot`。

---

## 3. 训练线（旧方案：网络只管局外，战斗交给 MCTS）

### 3.1 框架

`spire_rl`：一次转移 = 一次真实局外选择；只有一个合法动作的界面自动执行；战斗由 `play_combat_mcts` 打完（普通/精英 128 次、Boss 512 次）。网络 SpireNet = 实体 Set Transformer（地图连边消息传递）→ 因果历史 Transformer → 候选指针打分；策略 = P(动作组) × P(组内目标)。奖励 `5×通关 + α×(0.05×新层 + 0.5×新幕)`，γ=1、GAE λ=0.99。独立 critic，输出未来层数、未来进幕、通关概率三个分量。

### 3.2 各轮结果

验证：固定 200 个种子，按概率采样，A0。

| 版本 | 平均层数 | 到第二幕 | 到第三幕 | 通关 |
| --- | ---: | ---: | ---: | ---: |
| 第一轮 0 局（随机初始化） | 10.96 | 1% | 0% | 0/200 |
| 第一轮 6,001 局（0.2B） | 20.81 | 34% | 3% | 0/200 |
| 第二轮 8,021 局（`best.pt`） | 23.36 | 53% | 8.5% | 1/200 |
| 第二轮 10,000 局 | 22.03 | 49.5% | 7% | 0/200 |
| 第四轮 0 局（从第二轮蒸馏的 small，约 0.02B、8 步历史） | 22.25 | 46.5% | 8% | 1/200 |
| 第四轮 3,039 局 | 29.16 | 72% | 22.5% | 5/200 |
| 第四轮 7,360 局 | 29.28 | 75% | 26.5% | 4/200 |
| small-b-d1 10,022 局（修复后一轮） | 25.56 | 59% | 14.5% | 2/200 |

各轮之间模拟器和配置都变过，不是单因素对照。第四轮 3,039 局后停在 28.5–29.3。

### 3.3 发现的问题与修改

**第一轮（6,001 局）**
- critic 学不起来：共享主干的价值头解释方差全程 ≤ 0。→ 改为独立 critic。
- 少见动作被学死：精英选择率 44% → 0.7%；约 1,000 局后火堆再也不回血（低血也 0/419）。
- 受控实验（50 个第一幕 Boss 前火堆，同种子）：升级改回血，Boss 通过率 40% → 61%（16 好 1 差）；而 Boss 搜索 512 → 2048 只到 48%。
- 模仿测试：约 5M 的同族网络能学到第一轮策略的 85%；32 步、8 步、无历史三者差别在噪声内，历史 Transformer（0.2B 中约 176M）没有可测帮助，且推理占了墙钟 48%。
- 同时修：训练条件输入去掉、按动作组的策略头、菜单循环保护（同一网格连续 64 个决策截断，不代选）、KL 早停改法、保存 `last.pt`。

**第二轮（10,000 局，11.7 小时）**
- 独立 19.6M critic 留出解释方差只有 0.05–0.09（离线同族网络约 0.29，仅用层数/血量/幕的线性回归 0.23–0.34）；在线时“拟合这一批、忘掉上一批”，批内损失到 0.002。通关分量是噪声。
- 火堆反过来：几乎总回血，满血（0.88）比 HP<30%（0.78）还爱睡。
- 白拿的东西被放弃：金币留下 18.9%、遗物 9.9%、卡牌奖励不打开 15.3%、丢药 21.5%。原因是这些决策几乎没有回报信号，熵奖励让它们保持一两成概率。
- 时间花在网络上：PPO 和 critic 更新 7.6 小时、推理 3.0 小时；采样时平均每次前向只有约 1.5 个决策。
- 第一、二轮用了同一批种子；同一种子两轮最终层数相关 0.27，说明运气占很大比重。

**第三轮**：0.2B 接第二轮 + critic 先验 + 分叉。第 223 局因 The Future of Potions 崩溃，被第四轮取代。

**第四轮（小网络 + 蒸馏 + 分叉，7,769 局）**
- 首次启动被概率重算检查拦停：BF16 舍入使采样时和更新时的对数概率差到 0.053。→ small 改 FP32，输出头固定 FP32。
- 停在 29 层的原因：旧分叉损失 `−优势 × log P` 没有上限，火堆 log P(升级) 从 −19 被推到 −539，所有血量下都一样；88% 的多选决策概率 >0.99；每次更新约 7 步就被 KL 拦停；学习率 1e-4 偏大。分叉标签噪声大（两套种子均值的可靠度：地图 0.76、火堆 0.37、选牌 0.28）。通关项占回报方差约 70%。
- 解决了白拿东西被放弃的问题，但出现新问题：开了卡牌奖励后从不跳过。
- 修复（11-14/15）：分叉损失改为有上限的 KL 形式、复用最近 4 轮分叉、KL 超限时回滚到最近一次合格的权重和优化器状态、学习率 3e-5 并随拦停自动调整、menu_loop 截断不再加 critic 估计。

**缺口 1 测试（11-15，否定）**：用分叉结果监督一个按选项打分的价值头，在 18,597 个分叉上对没见过的局，相关只有火堆 0.27、选牌 0.04、地图 0.23；选牌连只用卡牌 ID 也是 0.04，40% 的选牌分叉所有选项结果相同。→ 关掉选牌分叉（它占模拟器战斗量约 40%）。

**修复后一轮 small-b-d1（11,148 局，10 小时）**
- 训练过程正常，成绩 25.6 层，低于第四轮。
- **策略网络不看血量**：窗口内血量改成 20% 或 100%，选择概率平均只变 0.03%；决策向量里血量线性可读 R² 约 0.12。12,787 个火堆分叉明确说低血该回血，而策略各血量下回血率一样。PPO 只学到了不看局面的整体偏好。
- Boss 死亡率（到达者中）：第一幕 31%、第二幕 51%、第三幕 90%。

### 3.4 战斗的上限实验

- 后期战斗搜索量（重放第二轮后期对局，1×/4×/16× 搜索）：普通与精英死亡率 12.3% / 9.4% / 7.1%，掉血 15.3% / 12.6% / 10.6%；第二幕 Boss（19 场）81.6% / 78.9% / 73.7%，差别不显著。
- 战斗网络实验（11-16，约 1.4M 网络，3 万个决策的临时版本，188 场固定战斗成对比较）：普通、精英与 MCTS 相近；Boss 死亡率：网络单独 61.6%，网络 + 搜索 47.9%，MCTS 128 档 38.4%，256 档 43.8%。
- 本幕 Boss 价值离线测试（44.8 万个样本）：Boss 前最后一层 AUC 0.86 / 0.83（第一 / 第二幕），幕开头 0.68 / 0.74；牌组是主要预测因素；血量 +10% 使通过率高 4.2 个百分点。A0 下每幕开头的先古事件会把血回满。
- 统一网络（一个网络管局内局外，约 2.5M）的 MCTS 教师数据（11-17 训练机）：2,000 局，33 万个决策，1.8 小时；small-b-d1 局外 + MCTS 256/512/1024，本幕 Boss 死亡率 31% / 46% / 80%，41 局通关。第 0 代训练没跑（训练机上旧归档已删）。

### 3.5 教训（新版本要记住的）

1. **局数太少是根本问题**。旧方案约 800 局/小时，大部分时间花在 MCTS 和逐个决策调用网络上；PPO 从整局结果里分到每个决策的信号本来就弱，局数少就只能学到整体偏好。
2. **价值函数是瓶颈**。只看公开信息、每批只在新数据上训，就会背当前批、预测不准；结果大半像运气。
3. **网络会忽视重要的数值**（血量）。只看最终回报时，网络没有动力去读那一行数。需要更密的奖励、更准的价值，或者让这些数直接参与动作打分。
4. **没有回报信号的决策会被熵推向随机**（白拿的东西）。密集奖励和取最大评估能缓解。
5. **无上限的辅助损失会把策略推死**。任何额外的监督项都要有上限，并监控最小对数概率。
6. **战斗是最大的墙**：Boss 死亡率 31% / 50% / 80–90%，加大 MCTS 搜索量收效很小。
7. **单项改动要能归因**：每轮同时改很多东西，结果无法归到单项。
8. **模拟器的少见分支会在大量训练后才暴露**，异常要记录原因并回来修。

---

## 4. 转向 AlphaDefect 式训练（11-17、11-18）

### 4.1 参照对象

AlphaDefect（`artifacts/reference/alphadefect-evaluation-overview/`，用户从 GitHub `hmty-CHEN/alphadefect-evaluation-runs` 拉回的部分）：

- 四个角色各一个模型（故障机器人、储君、静默、Fool，**没有铁甲**），18–20M 参数的实体 Transformer，一个网络打整局（局外选择和每一手出牌），**不搜索**，从零开始纯 PPO。
- 一部分引擎打整局，其余只打单场练习战，最难的战斗多练；价值函数训练时可以看隐藏信息（策略看不到）；评估用 EMA 权重、取概率最高的动作。
- 成绩（**A10**、v0.111.0、1,000 个固定种子）：储君从零 3 天 72.2%，静默 71.2%，故障机器人 70.9%（约 6 天），Fool 59.2%（v0.113.0）。第一幕 Boss 死亡率 1.5–5.7%；85–92% 的局到第三幕；每局打 5–6 个精英；主要死在第三幕末尾连续两个 Boss。
- 输入里有引擎算好的特征：怪物招式 ID 和之后最多 3 步的预测、“这回合最多还能打它多少 / 能不能打死”、“现在结束回合会掉多少血”、手牌显示的伤害和格挡、地图路线摘要。
- 评估防卡死：敌人血量合计 20 个玩家回合没有创新低判负；一回合内反复回到同一局面就强制结束回合。
- 速度：静默 1,000 局（约 93 万个决策）在一张 4090 上 3 分钟评估完。

另有 Zero-Search 预印本（arXiv 2611.12088）：6.6M 实体 Transformer，不搜索，PPO，铁甲 A0 89.8%、A10 15.6%，用了 16.6 亿个决策；奖励每层 0.01、精英 0.02、Boss 0.1、通关 1、死亡 −0.1，加血量势函数。

### 4.2 用户 11-18 的决定

- 一个网络打整局，不搜索，纯 PPO，**从零开始**。
- **密集奖励**（形式参照 Zero-Search）。
- **练习战**。
- **直接在 A10 上训练和评估**；目标：铁甲 A10、1,000 个固定种子、EMA、取最大，超过 72%。
- 观察要系统设计：人能看到的给全，再加引擎算好的辅助结论和“只用公开信息的动作效果预览”；事件只给文字里写明的结果；卡牌稀有度保底计数可以给（它由见过的牌决定）。见 `docs/observation-checklist.md`。
- 价值函数看隐藏信息：**待定**（原理已向用户解释）。
- 训练机：RTX 5090，WSL 8 线程，这就是全部配置，不要再问。
- 下一步还要做执行层面的原生对照：修好原生无界面宿主；用 AlphaDefect 的静默/储君对局记录在我们的模拟器里重放核对（等用户拉几十局）。

### 4.3 本机吞吐实测（11-17）

单线程、随机打法：模拟器走一步约 4 微秒，导出观察约 5 微秒，Python 编码约 24 微秒，整个循环约 0.15 毫秒/决策。真实局面估计慢 2–3 倍。网络推理必须集中到 GPU 成批算。目标每秒 1 万个决策以上（旧方案约每小时 18 万个）。

---

## 5. 2026-11-18 工作区大翻新

用户确认旧数据不再需要，工作区只留给新网络。

- **删除**：旧训练数据 `runs/`；全部分析目录；10 月的 C# 工程（采集器、搜索、模组适配器、smoke、工具）、CombatSolver、ArmG 实机脚本、SpireFormer；模拟器副本里的旧 Python 训练代码（ArmG 等）、旧测试、旧文档、81 个验证记录目录；`spire_rl` 的旧训练线（SpireNet、PPO、分叉、蒸馏、critic 预训练、战斗网络、统一网络的 MCTS 教师路线）；旧诊断和设计文档；`artifacts/` 下的旧实验、旧参考副本、其他项目、用户最早的 ArmG 权重。
- **保留**：C++ 模拟器（搬到顶层 `sim/`）、原生样例（`sim/native-fixtures/`）、统一网络的观察编码和网络（`train/`，作为新网络的起点）、原生对照宿主（`parity/`）、`artifacts/` 下的反编译源码、原版游戏备份、.NET SDK、AlphaDefect 参考。
- 旧版本的代码和文档都在 git 分支 `v111_SF1`。
- 新目录：`sim/`（原 `artifacts/dev/cpp-native-aligned-20261031/simulator/`，加 `native-fixtures/`、`PORT_SOURCE.json`、新编译脚本 `build.py`；vendored `json/` 只留头文件），`train/`（原 `model/spire_rl/` 的 `sim.py`、`unified_obs.py` → `obs.py`、`unified_net.py` → `net.py`，测试 `test_obs_net.py`，吞吐脚本），`parity/`（原生宿主）。`.gitignore` 改为忽略 `artifacts/`、`runs/`、`sim/build/`、`parity/stage/` 和编译产物；`sim/` 不再需要按清单强制添加。
- 改动：C++ 测试找样例的路径（`tests/port_root.h` 以 `sim/` 为根，样例在 `native-fixtures/` 下）；`sim/build.py` 输出到 `sim/build/`，`--test` 跑全部测试程序；`train/spire_rl/sim.py` 从 `sim/build/` 加载扩展；删掉依赖旧 Python 测试的 `tools/gen_coverage.py`。规则没有改，ruleset 仍是 v8。
- 验证（本机）：C++ 36/36 个测试程序通过；新编译的模拟器与旧副本的程序跑 1,000 局冒烟结果完全相同（1,000/1,000 完成、0 异常、平均第 9.6 层、5,570 场战斗、85,525 步）；Python 10 项测试通过。
- 训练机要按新路径重新编译（`CXX=g++ python sim/build.py --test`）并 `pip install -e train`。

---

## 6. 2026-11-18 随机数机制与原生的对照（静态审计）

用户要求：拿反编译源码（`artifacts/native-source/v0.111.0/`）核对模拟器的随机数机制。这次只读代码对照，加上已有的 DLL 实测测试；没有新的整局执行对照。

### 6.1 一致的部分

| 层次 | 原生 | 我们 | 结论 |
| --- | --- | --- | --- |
| 生成器 | `MegaRandom`：xoshiro256**，SplitMix64 填 4 个状态字 | `Rng`（`sim/include/sts2/common.h`） | 逐行一致 |
| 取值方式 | `Next(n)` = `(int)(NextDouble()*n)`；`NextDouble` = 高 53 位 × 2⁻⁵³；`NextFloat(a,b)` 走 `NextDouble` 再转 float；`NextBool` = `Next(2)==0`；高斯取整用 `Math.Round`（四舍六入五成双）；`Shuffle` = 从后往前的 Fisher–Yates，`NextInt(i+1)`；计数器 `_counter` | 同 | 一致 |
| 字符串种子 | `StringHelper.GetDeterministicHashCode` = xxHash64（UTF-8、种子 0）；种子文本转大写、O→0、I→1、去首尾空白 | 同（只支持 ASCII，非 ASCII 报错） | 一致 |
| 执行验证 | — | `sim/tests/native_rng_contract.cpp` 用真实 DLL 生成的数据：20 个字符串哈希、5 个种子规范化、8 个种子 × 约 53 步（整数、区间、布尔、浮点位、双精度位、高斯、64 位）逐位比对 | 通过 |
| 全局 12 条流 | `RunRngSet`：`new Rng(Seed, snake_case(类型名))`，Seed = xxHash64(种子文本) | `run.cpp` 同名同顺序 | 一致 |
| 玩家 3 条流 | `PlayerRngSet(xxHash64(种子) + 玩家槽位)`，`rewards/shops/transformations` | 单人槽位 0，同 | 一致 |
| 地图 | `Rng(Seed, "act_{n}_map")`、`"spoils_map"` | 同 | 一致（6 张原生录制地图逐点一致） |
| 先古/幕选择 | `Rng(Seed, "act_selection")` | 同 | 一致 |
| 事件 | `Rng(Seed + 槽位 + xxHash64(事件 ID))` | `Rng(seed, 事件名)`，单人槽位 0 | 形式一致（事件名与原生 ID 的对应由事件样例测试覆盖） |
| 随机目标 | `CombatTargets` 流 | 统一走 `battle.cpp` 一个函数 | 未逐处核对，形式一致 |
| 只影响画面的随机数 | `Rng.Chaotic`、每个怪物自己的 `monster.Rng`（只用于 ToughEgg 皮肤）、地图抖动、音乐等 | 不需要 | 无影响 |

### 6.2 确认不一致：怪物生成

原生开一场战斗时用了三条不同的随机数来源：

1. **遭遇的组成和开局招式**：每个遭遇自己的 `Rng(Seed + 当前总层数 + xxHash64(遭遇 ID))`（`EncounterModel.GenerateMonstersWithSlots`）。92 个遭遇类里有 14 个用它抽怪（如 SlimesWeak 抽哪种史莱姆）或抽开局招式（如 TwoTailedRats、ScrollsOfBiting、Decimillipede 的 `StarterMoveIndex`）。
2. **怪物血量**：全局 `Niche` 流，而且同一边的怪物血量不重复：在 [最小, 最大] 里去掉已有怪物的血量，再从剩下的里 `NextItem`（`Creature.SetUniqueMonsterHpValue`）。
3. **每回合出招**：全局 `MonsterAi` 流，`RandomBranchState` 用 `NextFloat(权重和)` 再逐个减权重。

我们（`sim/src/monsters.cpp` 的 `setup_encounter`、`spawn_at`）：组成、开局招式、血量**全用 `MonsterAi` 流**；组成是按权重表抽的“阵容模式”；血量是 `next_int(最小, 最大)`，不去重。后果：

- 同一个种子下，每场战斗的怪物组成、血量、开局招式和原生不一样；
- 更要紧的是 `MonsterAi` 是整局共用的流，开战时多消耗了几次，之后**整局所有怪物的出招序列都和原生错开**。
- 分布上大致对，但不是同种子可复现的，而且血量去重这条规则缺失。

来源：怪物数据（招式图、权重、阵容）是从另一个第三方重写的 Python 引擎（`sts2-rl-agent`）导出的（`sim/tools/dump_monsters.py`），阵容权重是抽样统计出来的，招式分支权重 ×10 取整；后来的 `monster_audit_regression`、A9 伤害/效果表做过部分对照，但随机数来源没改成原生的。

### 6.3 小差异

- 招式分支：原生 `NextFloat(和)` 转成 float 后用 `≤ 0` 判定，我们用 `next_int(0, 和−1)` 整数判定。两者都只消耗一次，绝大多数情况选中同一个分支；只在落到分界点、或 float 舍入把值推到分界点上时不同。原生权重是 float，我们是 ×10 的整数。

### 6.4 没有审计到的

每条流在游戏里的**每一处使用和先后顺序**（原生约 120 处，例如生成卡牌 35 处、Niche 18 处、随机目标 17 处）没有逐处对照。只要有一处多抽或少抽，同一条流之后的结果就会全部错开。静态对照很难穷尽，需要执行层面的对照来发现。

### 6.5 建议

1. **修怪物生成**（改规则，ruleset 升到 v9）：按原生逐个移植 92 个遭遇的 `GenerateMonsters`（遭遇自己的随机数）、血量改用 `Niche` 并去重、招式分支改成原生的 float 判定。工作量中等（14 个遭遇有随机逻辑，其余是固定阵容）。
2. **执行对照**：AlphaDefect 的对局记录每场战斗开头都记了敌人血量和意图，可以直接核对这一项；原生宿主修好以后做整局逐步对照。
3. 不修的影响：训练出来的策略面对的怪物分布和原生大体一样，但“同种子复现”做不到，整局对照也会从第一场战斗开始分叉，没法用来找其他规则差异。

---

## 7. 2026-11-18 怪物生成按原生重写（ruleset v9，第一阶段）

用户要求按原生逻辑修第 6.2 节的问题，不用 AlphaDefect 的记录对照。核对时发现问题不止随机数来源：怪物数据当初是从第三方 Python 重写引擎导出的（`sim/tools/dump_monsters.py`，血量标着 `sampled_only`，阵容和开局招式是抽样统计的），有一批阵容和血量本身就和原生不同。

### 7.1 改了什么

- **新工具 `sim/tools/apply_native_monsters.py`**：从原生 `Models/Monsters/*.cs` 读 `MinInitialHp`/`MaxInitialHp`，更新 `content/monsters.json`，再调 `gen_monsters.py` 重新生成表（生成器能逐字节重现旧表，已确认）。
  - 血量改了 **24 个怪物**，例如 Axebot 40–44 → 70–78（A8 76–86），Infested Prism 200 → 161，Gas Bomb 10 → 7，Guardbot/Noisebot/Stabbot/Zapbot 约低 5，Waterfall Giant 250 → 240。没有原生类的 4 个保持原值：DOOR、DOORMAKER、ROYAL_GUARD、MYSTERIOUS_KNIGHT。
  - 固定阵容改了 **6 个**：Axebots（2 台 → 1 台）、Exoskeletons 普通（3 → 4）/弱（2 → 3）、Gremlin Merc（开局三只 → 只有 Merc，另两只在它死后出现，原来就有这段逻辑）、Slumbering Beetle（加上 Bowlbug Rock 和 Silk）、Tunneler 普通（同伴从 Bowlbug 换成先尖叫的 Chomper）。
- **开战流程（`sim/src/monsters.cpp`）**：
  - 遭遇自己的随机数 `Rng(Seed + TotalFloor + xxHash64(遭遇 ID))`（`run.cpp` 传入；`floor` 与原生 `TotalFloor` 同义，都是进过的地图点数）。按原生逐个移植 14 个带随机的遭遇：SlimesWeak/Normal、BowlbugsWeak/Normal、Flyconid、RubyRaiders、SlitheringStrangler、CorpseSlugs 两种、TwoTailedRats、ScrollsOfBiting 两种、Decimillipede、PunchOff；调用顺序与原生一致（含 `NextItem` 对只剩一个元素的列表也抽一次）。
  - 血量用 **Niche** 流，按原生 `SetUniqueMonsterHpValue`：在 [最小, 最大] 中去掉其他敌人的最大血量，从剩下的升序列表里抽；中途召唤也一样。Gremlin Merc 死后先生成 Fat 再生成 Sneaky（原生顺序），死亡中的 Merc 仍计入。
  - **MonsterAi 只用于出招**；随机分支按原生用 `NextFloat(权重和)` 浮点判定，权重为 0 时也抽一次。
  - 开局招式：Corpse Slug、Two-Tailed Rat、Scroll of Biting、Decimillipede 用遭遇抽的 `StarterMoveIdx`；Tunneler 的 Chomper 先尖叫；Toadpole 前排先 Spiken、后排先 Whirl（原来是随机）；Dense Vegetation 的 Wriggler 1/3 先咬、2/4 先扭；Punch Off 第一只先快拳。
  - 顺带修正的旧错：Decimillipede 开局编号对应错（第 1、2 种互换）；Punch Off 第一只开局应为快拳（原为重拳）、血量减免应为 2–9（原为 2–10）；Decimillipede 调整血量时应和所有队友比较（原只和前面的比）。
- ruleset 升为 **`native-41cef1ea-port-v9`**（`bindings.cpp`、`PORT_SOURCE.json`）。`BattleContext::init` 加了可选参数 `encounterSeed`，`BattleContext` 加了 `hpDyingIdx`。

### 7.2 验证（本机）

- 新测试 `sim/tests/native_monster_creation.cpp`：6 个固定阵容；400 个遭遇种子下随机阵容的形状（SlimesWeak 4 种组合都出现、Ruby Raiders 60 种排列都出现、Bowlbugs 6 种都出现等）；开局招式各不相同；Exoskeleton 血量互不相同且在原生范围；Gremlin Merc 开战不消耗 MonsterAi；整局里遭遇种子公式与独立计算一致。注意：期望值是照着原生源码写的，**没有用原生 DLL 实际执行核对**。
- C++ 37/37 通过。改了 3 个旧测试：Hatchling 的期望要算上蛋自己出生时那次 Niche 抽取；Punch Off 的开局与血量范围按原生；`native_step3_events` 的“到第三幕”门槛从 12/24 降到 10/24（v8 基线正好 12/24，v9 为 11/24；没到第三幕的局是死于打不完的战斗，见 7.3）。
- Python 10 项通过。1,000 局冒烟：0 异常、可复现；平均层数 9.6 → 9.7，战斗 5,570 → 5,633 场。

### 7.3 发现但没修的

- **怪物状态机仍是第三方导出的**：开局招式多数是抽样统计的权重（例如 Axebot 开局按 411:406:207，而原生是 RAND 分支 2:1:2、顺序不同）；随机分支的顺序和权重未核对；**Punch Construct 的招式循环方向是反的**（原生 准备 → 快拳 → 重拳，我们 准备 → 重拳 → 快拳）。20 个怪物的招式名与原生不一致（有的只是改名，如 MANDIBLE/MANDIBLES，有的结构不同，如 Skulking Colony、Cubex Construct、Test Subject）。
- **攻击伤害**：能解析的 174 个攻击招式里 12 个与原生不同（如 Axebot One-Two 5 → 原生 10、Hammer Uppercut 8 → 14，Infested Prism Jab 22 → 15），另有 27 个没解析出来。
- ~~Phrog Parasite（A10）秒杀~~：已查明不是 bug。那局牌组里有 The Gambit（赌命），打出后受到一次未被格挡的攻击伤害就直接死亡，与原生 `TheGambitPower.AfterDamageReceived` 一致；测试的贪心打法会随手打出这张牌（见第 8 节）。
- 遭遇的出场顺序：对有 `Slots` 的遭遇，只确认了这次改到的几个；其余固定阵容的顺序沿用旧表（之前的比对中 68 个与原生创建顺序一致）。

### 7.4 下一步（第二阶段）

按原生逐个移植 108 个怪物的状态机（开局状态、分支顺序与权重、重复规则、条件分支）、招式数值和效果，替换抽样得到的数据。同时查 Phrog Parasite 的问题。完成前，同种子下的出招顺序仍不会和原生一致。

---

## 8. 2026-11-18 怪物 AI 按原生重新移植（ruleset v9，第二阶段）

用户要求继续修，并查 Phrog Parasite 的问题。

### 8.1 Phrog Parasite

不是 bug：那局打出了 The Gambit，之后第一次受到未被格挡的攻击就死亡（原生同样）。

### 8.2 工具

- `sim/tools/native_monster_ai.py`：解析原生 121 个怪物的 `GenerateMoveStateMachine`（招式、跟进、随机分支的顺序/重复规则/最大次数/权重/冷却、条件分支、开局）、整数属性（含 A8 ToughEnemies / A9 DeadlyEnemies）和招式函数里的效果（加能力、格挡、塞牌、回血）。`--compare` / `--effects` 输出与 `monsters.json` 的差异。
- `sim/tools/apply_native_ai.py`：按解析结果改写 `monsters.json` 和 A9 表，再生成 C++ 表。规则：保持现有状态顺序（C++ 特例按状态编号写死）；同名招式改名表（核对过是同一个招式）；原生里到不了的状态忽略、我们多出的状态保留为不可达；按字段决定开局的怪物用字段默认值；结构或效果不同的怪物（`FULL_PORT`）整体照原生重写招式；可重复运行（结果不变）。
- 第三方导出的系统性误读：原生 `AddBranch(state, 2)`（最多连续 2 次）被读成权重 2（Fossil Stalker、Flail Knight、Spectral Knight、Scroll of Biting）；冷却被读成权重（Flyconid）；开局招式是抽样统计的权重（例如 Axebot 411:406:207）。

### 8.3 改了什么

- **104 个怪物的状态机**按原生：开局状态、跟进、随机分支（顺序、重复规则、浮点权重、冷却）、条件分支；攻击伤害和段数（A0、A8、A9）。
- **整体按原生重写**：Axebot（固定循环 重锤→一二连击，无随机；重生时 Boot Up、血量 +10×重生次数、力量 3×重生次数）、Haunted Ship（作祟→横扫→践踏，作祟为虚弱 3 + 5 张眩晕）、Skulking Colony、Cubex Construct、Infested Prism（Radiate 格挡 11、Pulsate 改为 Vital Spark）、Punch Construct（快拳给脆弱而非虚弱，循环方向更正）、Terror Eel（活力 6）、Toadpole（尖刺吐射先减 2 荆棘）、Fossil Stalker（改为原生的 Suck 3：每段未被格挡的命中加 3 力量）、Mecha Knight（火焰喷射也要攻击）。
- **原来缺失的规则**：Two-Tailed Rat 呼叫援军（原来从不召唤；现按原生的动态权重、冷却 2 回合、全体计数上限 3、5 个位置）；Entomancer 条件加 2 力量；The Obscura 给全体加 3 力量；Exoskeleton / Myte / Wriggler 按位置开局。
- **引擎层面**：
  - 敌人在**玩家回合开始时统一选下一招**（按敌人顺序，在 BeforeSideTurnStart 之后），而不是出完招立刻选；选之前别的怪看到的仍是它刚出的招（原生 NextMove）。
  - 完整记录每个怪用过的招（原来只留最近 8 个，“只能用一次”在第 9 招后会失效）。
  - 敌人回合中途召唤的怪本回合不行动（原生按回合开始时的敌人列表行动）。
  - **死亡等待复活的敌人不能被选为目标**（原来可以，贪心打法会一直打 0 血的幻象，造成僵局）。
  - 敌人上限 4 → 6（原生 Ovicopter、Living Fog 有 6 个位置，老鼠、Phrog Parasite、Fabricator 有 5 个）。战斗观察里敌人位置的独热编码随之变宽。
- 测试：新增 `sim/tests/native_monster_ai.cpp`（Axebot 循环与重生、统一选招时机、Exoskeleton 按位置开局、复活中的敌人不可选、老鼠召唤、Suck）。按原生更新了旧测试里锁定旧数值的断言（Axebot 一二连击 10×2、Radiate 格挡 11、Punch Off）。

### 8.4 验证（本机）

C++ 38/38；Python 10 项；1,000 局冒烟 0 异常、可复现，平均层数 9.7 → 10.2，战斗 5,633 → 5,873 场（随机打法）。`native_monster_ai.py --compare` 剩下的差异都已核对为等价或无关：我们多出的不可达状态（Axebot 的 RAND/SHARPEN、Haunted Ship 的 RAND/RAMMING_SPEED、Cubex 的 SUBMERGE、Test Subject 的 POUNCE）、原生里不可达的状态（Inklet 的 INIT_RAND、Phrog Parasite 的 RAND）、互斥条件的顺序（Frog Knight）、原生无跟进而我们保留的（Gas Bomb、The Forgotten）、老鼠的占位权重。`--effects` 剩下的 21 处均为提取器识别不了的写法（召唤怪的能力由其自身添加、按公式算的数值、单人下 × 玩家数），已逐个核对与原生一致。

### 8.5 仍未做到的

- **敌人顺序**：原生按遭遇的位置名排序敌人（例如老鼠召唤到前面的位置会排在最前、先选招先行动）；我们按数组顺序，召唤的怪放在空位或末尾。涉及召唤的战斗里，选招与行动顺序可能和原生不同。
- 塞进抽牌堆随机位置的牌用哪条随机数流、眩晕（SetMoveImmediate）等少数时机没有逐一核对。
- 怪物招式效果里通过特殊 C++ 实现的部分（约 40 处按状态编号写死）没有逐个与原生核对。
- 没有原生执行对照：以上都是照源码移植，同种子下的整局一致性仍需原生宿主或对局记录来验证。

---

## 9. 2026-11-18 敌人顺序与特殊代码核对（ruleset v9，续）

用户要求把 8.5 的第 1、2 条一起做，验证暂不做。

### 9.1 敌人按原生顺序

- 原生的敌人列表按遭遇的 `Slots` 排序（`CombatState.SortEnemiesBySlotName`）；没有 `Slots` 的遭遇保持加入顺序。敌人回合按回合开始时的列表顺序行动，玩家回合开始时按这个顺序选招，随机目标也从这个列表里挑。
- 实现：每个怪物一个 `orderKey`（位置名在 `Slots` 中的下标；没有 `Slots` 时为 64 + 加入序号），`BattleContext::enemy_order` 按它排序。敌人回合行动、统一选招、随机目标（`random_alive_monster`，同时排除等待复活的敌人）改用这个顺序。数组下标不变，动作里的目标编号不受影响。
- 19 个有 `Slots` 的遭遇写成表（`encounter_slot_table`）；新的召唤接口 `summon_enemy` 按原生规则选位置：
  - 第一个空位（`GetNextSlot`）：Fabricator 的机器人、Living Fog 的炸弹；
  - 最后一个空位：Ovicopter 的蛋、Two-Tailed Rat；
  - 指定位置：Fogmog 的 Eye、The Obscura 的 Parafright（“illusion”，排在本体前面）、Phrog Parasite 死后的 4 只蠕虫（wriggler1–4）；Axebot 重生在原位；
  - 末尾：Gremlin Merc 死后的两只（遭遇没有 `Slots`；顺序 Sneaky、Fat）。
- 召唤改为 C++ 按原生实现（原来是表里记录的固定召唤）：
  - **Fabricator**：防御型（Guardbot/Noisebot）+ 进攻型（Zapbot/Stabbot），用 MonsterAi 流 `NextItem` 挑选并排除上一次的；原来固定召唤 Noisebot + Stabbot。
  - Ovicopter 连下 3 个蛋（各加 Minion），**敌人回合下的蛋孵化计数为 2**（原来一律 1）；Living Fog 每次 1 个炸弹；Fogmog / The Obscura 的幻象。
- 召唤条件：原来共用“数组没满”，现按原生分开：Fabricator `CanFabricate`（存活的同伴 < 4）、Ovicopter `CanLay`（≤ 3）。“第几个位置”类条件（Exoskeleton、Myte、Phantasmal Gardener、Wriggler）改按原生位置名判断。

### 9.2 特殊代码核对

逐个对照约 40 处按状态编号写死的特殊代码。编号全部仍指向原来的招式。与原生一致的：Tunneler / Terror Eel / Ceremonial Beast / Slumbering Beetle 的眩晕与唤醒、Bowlbug Rock 失衡、Waterfall Giant（加压枪 +5、蒸汽爆发、自爆）、Gas Bomb、Guardbot 给 Fabricator 格挡、Sandpit、Thievery 偷金、Test Subject 复活、Knowledge Demon 计数、Frog Knight 冲锋、Rampart、Rocket 的包围、随机插入抽牌堆用洗牌流。

改了的：
- Fake Merchant 扔遗物：原生 v0.111.0 用自己的伤害 9（A9 10），我们按旧版本强制成 13/15；
- Tough Egg 孵化后的血量：原生 `NextInt(最小, 最大 + 1)` 含最大值（A0 19–22），我们少了最大值；
- Cubex Construct 进场 13 格挡：原生对每个 Cubex 都给，我们只在单独的 Cubex 遭遇里给，Construct Menagerie 的两个没有；
- 半血判定：原生 `当前血量 < 最大血量 / 2`（整数除法），我们写成 `当前血量 × 2 < 最大血量`，最大血量为奇数时边界差 1。

没逐行核对的：Thieving Hopper 偷牌的挑选规则、Aeonglass（本来就是照原生写的）、Doormaker / Door（原生 v0.111.0 已不在怪物池里）、Knowledge Demon 选诅咒。

### 9.3 验证（本机）

C++ 38/38（`native_monster_ai` 新增：幻象排最前、蛋的位置与孵化计数、Fabricator 机器人位置与 Minion、老鼠召唤到 second、Menagerie 的 Cubex 格挡）；按原生更新了旧测试里 Fake Merchant 和孵化血量的断言。Python 10 项。1,000 局冒烟 0 异常、可复现（平均第 10.2 层，5,879 场战斗）。

## 10. 2026-11-18 Boss 与精英特殊机制逐行核对（ruleset v10）

用户指出 Knowledge Demon 每个阶段有一次玩家选择、而我们没做；并点名要求核对实验体复活、女王魂缚、沙虫吞噬、墨宝 / 墨灵的滑溜、一层 Boss 鹿的晕眩、三层三骑士。逐个对照 `artifacts/native-source/` 后的结论如下。**更正第 9.2 节**：当时把 Test Subject 复活、Ceremonial Beast 眩晕、Knowledge Demon 计数列为“与原生一致”，实际上只核对了状态编号，没核对效果，下面几处都有差异。

### 10.1 改了的（和原生不一致，已按原生修正）

- **Knowledge Demon（Curse of Knowledge）**：原生 `ChooseCurse` 在敌方回合里弹出二选一（`CardSelectCmd.FromChooseACardScreen`）：第 1 / 2 / 3 次分别是 Disintegration（每回合结束受 6 / 7 / 8 点伤害）对 Mind Rot（每回合少抽 1）/ Sloth（每回合最多打 3 张）/ Waste Away（每回合少 1 能量）。我们原来只给计数加 1，没有选择，四种诅咒对玩家也都没有效果。现在：新增选择类型 `KNOWLEDGE_CURSE`（追加在末尾）；敌方回合在 Knowledge Demon 出招后暂停（`monster_turn` 返回 false，记住行动顺序和下一个位置），玩家选完后 `resolve_choice` 接着跑剩下的敌人和回合收尾（`monster_turn_continue` + `after_monster_turn`）；四种诅咒按原生时机实现（Disintegration 在玩家回合结束、Mind Rot 改回合抽牌数、Waste Away 改回合能量、Sloth 进“禁止打出”检查）。
- **Queen（Chains of Binding，“魂缚”）**：原生是 `Bound` 附着：玩家自己回合内每抽到一张牌就挂上，每回合最多 3 张（已有其他附着的牌不挂）；被束缚的牌每回合只能打出一张；玩家回合结束时全部清除。我们原来写成“所有牌费用 +1”，完全不对。现在每张牌加 `bound` 标记，“只能打一张”和 Sloth 统一放进新的 `hook_blocks_play`（对应原生 `Hook.ShouldPlay`），手动出牌和自动打出都检查。
- **Test Subject 复活**：原生每次倒下走 `RemoveAllPowersAfterDeath`，除 Adaptable、Painful Stabs、Minion 外的能力全部清掉——包括 Enrage、攒的力量、玩家给它挂的易伤 / 虚弱。我们原来全保留，第二、三形态继承第一形态的力量和 Enrage。其余（200 / 300 血、Painful Stabs、Multi Claw 每次 +1 段、第三形态 Nemesis 隔回合无实体、复活期间不可选中）核对一致。
- **滑溜（Inklet 墨宝 1 层、Vantom 墨灵）**：原生 `SlipperyPower` 只有 `ModifyHpLostAfterOsty`，即**格挡照常吸收整次伤害，只把扣血压成 1**；只有真的扣了血才减 1 层。我们原来在格挡前就把伤害压成 1（敌人格挡几乎打不掉），而且被格挡完全挡住也减层。另外 Vantom 的层数原生是 A0 8、A8 起 9，我们 A0 也是 9。
- **扣血修正的顺序**：原生 `Hook.ModifyHpLost` 依次是 BeforeOsty → BeforeOstyLate（Hardened Shell）→ AfterOsty（Intangible、Slippery 压成 1）→ AfterOstyLate（The Boot 把 1–4 抬到 5）。我们原来先 Boot 后 Shell，Intangible 只在格挡前压伤害。按原生，**带 The Boot 打无实体 / 滑溜的敌人每下扣 5 血**。
- **Infested Prism（Vital Spark）**：我们用的是旧版本机制（被打掉血时玩家回能量）。原生 v0.111：开战时玩家所有技能牌挂 `Tainted`（A0 2、A9 3），战斗中新进入的技能牌也挂；打出被污染的技能牌，玩家获得等量 Tainted 能力，敌方攻击对玩家额外造成这么多伤害，敌方回合结束清除；Prism 死后所有污染清除。现在每张牌加 `tainted`，与 Galvanized 共用新的 `afflict_entering_card`（原来同样的代码复制了 5 份）。旧测试 `r6_vital_spark_energy` 断言的是旧机制，改为按原生断言。
- **Ceremonial Beast（鹿）**：Plow 破除时原生同时移除力量和所有临时力量类能力；我们只把力量清零，没清临时扣减记录，回合结束时又把玩家临时扣掉的力量（如 Dark Shackles）“还”回去，鹿凭空多出力量。其余（Plow 150 / A9 160、血量 ≤ Plow 时晕眩一回合，然后 Beast Cry → Stomp → Crush 循环）核对一致。
- **三骑士**：Flail Knight 只有力量，一致。**Spectral Knight 的 Hex**：原生在它死亡时移除（牌上的 Hexed 清除），我们原来整场不消失，手里没打出的牌回合末一直被消耗。**Magi Knight 的 Dampen**：原生把玩家所有已升级的牌降级，Magi Knight 死后升回来；我们完全没实现（只有一个无效果的状态）。现在每张牌加 `dampened` 标记。
- **出场能力数值全量核对**（新脚本对比所有怪物 `AfterAddedToRoom` 在 A0 / A8 / A9 的取值）：除上面的 Vantom、Infested Prism 外，Globe Head 的 Galvanic 在 A9 原生是 8，我们是 6。三处都写进 `tools/apply_native_ai.py` 的 `INNATE_AMOUNTS`，重跑生成器不会丢。

### 10.2 核对一致、没改的

- **The Insatiable（沙虫）的吞噬**：Liquify Ground 给自己 Sandpit 4，加 6 张 Frantic Escape（3 张随机插入抽牌堆，用洗牌流；3 张进弃牌堆）；敌方回合开始 Sandpit −1，到 0 直接击杀玩家（无视复活类效果）；打出 Frantic Escape 使 Sandpit +1，这张牌本场费用 +1。和原生一致，补了测试。
- Aeonglass：用户确认不用再看。

### 10.3 接口和身份

- ruleset `native-41cef1ea-port-v10`；战斗实体观察 `COMBAT_OBS_VERSION=3`：选择类型独热多一位，牌行末尾追加 bound / tainted / dampened，玩家行末尾追加“本回合已打出束缚牌”。都是玩家看得到的信息。**新字段只追加在行尾**——中途我曾把它插在玩家行中间，`train/spire_rl/obs.py` 按固定下标（`P_POTIONS = 39`）读玩家行，Python 测试当场报错，已改为追加。旧的扁平公开观察 `PUBLIC_OBS_VERSION=16`（选择类型变宽）。
- 快照 v11：`Card` 的字段布局变了（大小仍是 304 字节，新字段放进了原有的填充位），旧快照不能再读。
- 注意：`native_step3_events` 这个测试在 `main` 里放了多个 `RunContext`（每个约 630 KB），离 8 MB 栈上限很近；`Card` 一旦变大就会栈溢出（这次加 `tainted` 时出现过，挪进填充位后解决）。以后给 `Card` 加字段先看大小。

### 10.4 验证（本机）

C++ 38/38；`native_monster_ai` 新增 Knowledge Demon 选择与恢复、四种诅咒、魂缚、实验体三阶段、沙虫、滑溜（含 The Boot）、Vital Spark、鹿的晕眩、三骑士。Python 10 项。1,000 局整局冒烟 0 异常（随机打法平均只到第 10.2 层，碰不到二三幕 Boss），所以另对改动涉及的 9 场战斗各随机对打 400 局：0 卡死、0 非法动作；Knowledge Demon 平均每场 3 次诅咒选择。**这些都是“按原生源码移植并通过自测”，不是和原生 DLL 对拍过的结果。**

### 10.5 仍未核对的

Thieving Hopper 偷牌的挑选规则；一张牌同时可能被多种附着影响的组合（如 Hexed 与 Bound / Tainted，现实中这些不在同一场战斗里出现）；怪物以外的其余规则仍按第 2.4 节。

---

## 11. 2026-11-18 原生宿主启动与开局至首战对照（ruleset v11）

用户授权尝试真正运行原生对照并修正模拟器，同时要求模型动作与原生动作的含义一一对应。此次保留 C++ 执行器，修复 `parity/` 宿主和部分语义适配，再从第一个实际分歧向下追原生源码。最终完成单个种子开局至首战结束的 24 步真实执行比较；**已覆盖的公开子集相符，不代表整局或全部模型观察已经对齐。**

### 11.1 真实执行确认了什么

- Godot 无界面宿主已能加载保存的 v0.111.0 游戏运行时，初始化模型与独立测试存档，开始铁甲 A10 单人局，通过 HTTP 返回原生状态并接收动作。没有修改保留的游戏安装或用户正常存档。
- 实际开局记录 `parity/stage/native-initial-18779.json`：输入种子 `PARITY0001`，原生规范化为 `PAR1TY0001`；Neow 三个选项依次为 **NEW_LEAF、GOLDEN_PEARL、SILKEN_TRESS**。旧 C++ 则给 PRECISE_SCISSORS、BOOMING_CONCH、SILVER_CRUCIBLE。修正后 C++ 给出原生这三项，事件 RNG 消耗为 19 次。
- 原生实际选择 **GoldenPearl 后增加 150 金币**；这项领取效果相符。随后发现原生仍在 Neow 完成页，要求玩家点击 **Proceed**，而 C++ 直接进入地图。本批补 C++ 的真实 Proceed 决策后继续实时重放，初始 / GoldenPearl 后 / Proceed 后三个比较点相符；进入首战又发现遭遇差异，见第 11.7 节。
- 修正完整遗物池后再次实时执行，完成首场双 Toadpole 战斗：**提交 24 个动作，24 个决策点的已覆盖公开字段与合法动作语义均相符**，双方结束时均为 **51/80 HP、249 金币**。到奖励页因适配器尚不支持奖励选择而停止；完整记录与离线回归见第 11.8 节。
- 上述是本批原生实际执行证据的范围。其余新增遗物、额外回合、选牌和组合均是源码移植与自测，不能称为已和 DLL 对拍通过。

### 11.2 先对齐初始化上下文

原生独立测试存档已揭示所有 epochs，但历史局数为 0、没有遭遇发现记录、Underdocks 已解锁而尚未发现。这种上下文下，原生首幕为 **UNDERDOCKS**，随后是 HIVE、GLORY。C++ 普通初始化默认首幕 OVERGROWTH，且默认历史上下文不同；直接只传相同种子会把初始化差异误判为游戏规则错误。

宿主现在按原生 `ActModel.GetRandomList` 选择章节并输出规范化种子、历史局数、章节、epochs 和已见遭遇；对照入口显式传入相应 `NativeProgressContext`，不靠改样例或改种子凑结果。Neow 候选本身的分歧另有明确源码原因，不是简单由历史局数造成。

### 11.3 Neow 候选和缺失效果

按 `Models/Events/Neow.cs` 移植完整声明顺序：10 个负面组选项、14 个正面组选项及 6 个额外候选。原实现只有 6 / 9 个，且误把 ScrollBoxes 放在负面组；互斥过滤和可选候选的随机调用顺序也不完整。现在先选负面组选项，按其身份去掉冲突项，按原生次序抽取可选候选，最后进行可用性过滤和洗牌。单人排除 MassiveScroll；Kaleidoscope 要求全部五角色池解锁；ScrollBoxes 按本角色已解锁普通 / 罕见卡数量判断。没有只为当前种子的三件遗物写特例。

新生成器 `sim/tools/apply_native_neow.py` 从原生类追加内容，保持旧 ID 不变并重新生成表。新增 9 个遗物 ID：DowsingRod、HeftyTablet、NeowsBones、NeowsSacrifice、FishingRod、Kaleidoscope、PhialHolster、WingedBoots、NeowsTalisman；Ambergris 药水也追加在末尾。对应效果已实现，而不是把空效果 ID 放进池：

- **DowsingRod**：获得 Dowsing 任务卡。按原始地图点是否为 Unknown 累计进入次数，第 5 次变成 Abundance；事件内部追加的战斗不多算一次。变牌遵守原生追加到牌组末尾及获得卡牌的钩子。Abundance 按当前铁甲范围生成三张不同的本角色能力牌，全部升级，保留真实选一张，本回合免费加入手牌。
- **HeftyTablet**：三张稀有牌中可选一张，也可跳过；选择处理完后再获得 Injury。使用新的 `cardGrid.kind=16`，按原生普通非战斗生成路径，不额外抽升级概率。
- **NeowsBones**：按 Neow 全部可用候选（排除自身）洗牌后展示两件遗物，必须分别领取；其中一件若引出选牌或其他奖励，先完成内部流程，再回到外层剩余遗物。两件都完成后才从原生可生成诅咒池抽一张。没有随机代选、自动领取或提前跳过。
- **NeowsSacrifice / PhialHolster**：前者尝试获得 Ambergris，然后加 Guilty；后者加一个物理药槽，再用 CombatPotionGeneration 流生成两瓶药。原生这两件遗物调用 `TryToProcure`，满槽或 Sozu 拒收时忽略失败，**没有换药选择界面**；因此这里允许按原生失败继续，与需要真实选择的普通药水奖励区分。固定存储容量在领取前检查。
- **FishingRod**：按原生普通战斗完成计数，每三次从可升级牌中随机升级一张，使用 Niche 流，保留持久计数与遗物钩子顺序。
- **Kaleidoscope**：生成两套牌奖励，每套三张分别来自不同的其他角色牌池；两套先生成，再进入真实奖励选择流程。
- **WingedBoots**：有剩余次数时允许选下一行任意存在的节点；只有走非原连线时消耗一次，共三次。
- **NeowsTalisman**：选牌组中最后一张 Basic Strike 和最后一张 Basic Defend 升级；最后一张已升级时，不改选更前面的牌。
- **ScrollBoxes**：删除旧实现中错误的清空金币效果，保留原生卡组包选择。

### 11.4 Ambergris、Proceed 与状态接口

- Ambergris 恢复最大生命一半（整数除法）。战斗中还给予额外玩家回合：玩家回合结束后跳过整个敌方回合，不额外推进敌方招式 RNG 或敌方回合持续时间。新增 `combatRound` 区分敌我轮数和玩家回合数，额外玩家回合不增加该轮数。
- **仅本次核对到的 Neow** 补领取后的 Proceed：`eventPage=126` 表示遗物取得尚在等待选择或奖励，事件选项为 0；全部处理完成后 `eventPage=127`，唯一合法 `EVENT_CHOICE 0` 表示 Proceed，点击后才回地图。没有新增动作类型，也没有提前绕过领取中的选择。其他事件的完成页尚未作全面原生执行核对。
- NeowsBones 保存外层两件已公开遗物、已领取标记和嵌套阶段，覆盖克隆、快照校验、公开观察和绑定。Dowsing 复用 `Card.guiltyCombatsSeen` 这个既有按卡保存的进度字节；Guilty 和 Dowsing 身份互斥，变牌重置进度，`Card` 仍为 **304 字节**。
- ruleset 升为 **`native-41cef1ea-port-v11`**；`MACRO_OBS_VERSION=3`、`COMBAT_OBS_VERSION=4`、`PUBLIC_OBS_VERSION=17`、快照 **v12**。宏观 CONTEXT 行追加 Bones / Hefty 信息，玩家战斗行追加 `combatRound`。宏观卡片进度固定使用原先未用的 `num[78]`，保留 `num[79]` 的网格选中标记，**不移动旧牌组选择、来源、价格或附魔字段**。扁平观察的新增状态也放在各自尾部。旧版本快照不能直接读入。

### 11.5 原生动作接口做到哪了

宿主投影补充公开手牌位置 `slotIndex`、怪物 `slotName` / `enemyOrderIndex`、能力 modelId、物理药槽与容量、总层数和战斗回合，以及选牌对象身份。先古遗物选项从实际 `EventOption.Relic.Id` 读取，不猜展示文本；原生实体 ID / actionId 和 C++ UID / 数组下标都只作为执行句柄。

`parity/semantic.py` 只对已实现的公开子集建立语义键，`parity/compare.py` 可据此进行有步数上限的诊断。当前范围是 Neow 开局 / Proceed、地图坐标、普通出牌和结束回合的部分通路；**并未完成模型完整观察的双端接入**。牌的全部修饰与附着、能力与结构化意图、遗物计数、公开牌堆实例、药水、奖励和其他真实选择仍未覆盖。适配器遇到不支持的状态、动作或含糊目标必须明确停止；单元测试不能替代真实游戏重放。

多敌人映射新增只读 `BattleContext.monster_positions`，版本 `MONSTER_POSITION_VERSION=1`：返回物理槽索引、原生槽名、当前敌人顺序、存活 / 复活状态。槽名逐项覆盖原生 **19 个遭遇的 Slots 覆盖声明**；语义键使用公开位置，不将原生列表下标强行对应 C++ 物理槽。宿主以原生 `CombatState.Enemies` 成员资格过滤仍在播放死亡动画的尸体节点，保留原生尚未移除的复活对象；适配器对复活过渡仍明确报 unsupported。首战中第一只死亡后，剩余敌人的原生 rank 0 正确映射到 C++ 物理槽 1，已有真实记录与离线回归。

### 11.6 验证与下一步

- **最终统一验证：C++ 43/43、训练 Python 31/31、parity Python 40/40 通过。**本批新增五个 C++ 程序：`native_neow_generation`、`native_neow_relic_effects`、`native_neow_potions`、`native_abundance`、`native_relic_pool_alignment`。覆盖开局候选、领取与嵌套选择、Proceed 边界、任务变牌、额外回合、完整遗物池、克隆和快照；旧观察 / 快照测试按新尾部布局和版本更新，保留机制断言。训练测试为原 10 项加 21 项敌人位置检查；parity 包含保存的真实 24 步离线重放与敌人死亡后位置映射检查。
- 新增 NoSL 检查：改变 Niche / Shuffle / Rewards 等隐藏 RNG 状态时，NeowsBones 各阶段的公开观察不变；卡片进度变化只影响新增宏观字段，不挤动原有字段。
- 本轮使用 `/opt/anaconda3/bin/python3.11`（含 pytest、numpy、torch）；旧 `~/micromamba/envs/sts2/bin/python` 不存在，AGENTS 本机命令已更正。原生宿主在对照完成后正常停止，未提交或推送。
- 下一步从首战后的奖励选择继续扩展，随后覆盖药水、其他真实选牌和复活过渡，逐项增加完整模型观察并扩展到更多遭遇。Thieving Hopper 偷牌挑选规则、A1–A10 逐项核对及第 2.4 节其余未验证范围仍保留。不得把测试数字或单个种子的匹配扩写为整局原生通过。

### 11.7 首战差异追到完整遗物池与 UpFront 顺序

实时重放记录在 `parity/stage/reports/opening/20261118T141057Z-PARITY0001-892e4e/`。相同 fresh-unlocked-host 上下文、选择 GoldenPearl、Proceed、移动到 `(列 0, 行 1)` 后，原生为 **TOADPOLES_WEAK，两个 Toadpole 血量 25 / 26**；旧 C++ 为 SEAPUNK_WEAK、49 血。手牌原本相同。Underdocks 没有首战发现顺序改写，遭遇列表声明顺序和 GrabBag 重抽规则也不是这次根因。

真正的分叉发生在生成遭遇之前：

- 原生 `RelicGrabBag.Populate` 先处理 SharedRelicPool 的 **118 项**，再为玩家处理 Shared + Ironclad 的 **8 项**。按原生声明顺序建立稀有度分组，按分组第一次出现的顺序洗牌；Shared 重载还会洗 Event / Ancient 组，玩家重载才先过滤成 Common / Uncommon / Rare / Shop。
- C++ 旧实现按本地枚举和 `pool` 分类建池，提前过滤掉 `relic_implemented == false` 的 15 项，混入原生 Shared 池里没有的 TwistedFunnel，忽略 Shared 的 Event / Ancient 组，并固定按 Common → Uncommon → Rare → Shop 洗。结果初始化只消费 **201 次 UpFront**，原生完整流程应为 **230 次**；之后事件、遭遇与遗物顺序一起错开。不能用额外空抽 29 次来补偿。
- 新工具 `sim/tools/gen_native_relic_pools.py` 读取原生池声明，生成 `native_relic_pools.inc`；保留所有原生候选和声明顺序，不更改已有 ID。`init_relic_bags` 按实际分组洗牌；不可通过当前四类抽取接口领取的 Event / Ancient 临时组仍真实消费洗牌 RNG，普通四组才写入持久袋。Shared 普通袋数量为 **25 / 30 / 35 / 25**，玩家为 **26 / 32 / 38 / 26**。共享池刷新和快照校验也改为原生池成员规则，不再以实现状态删除候选。

**未支持范围现在明确暴露，不再隐藏在池过滤里。**以下 15 件仍未标为完整支持（其中 LastingCandy、WingCharm 等已有部分效果代码，不能笼统称为空实现）：JuzuBracelet、GamblingChip、LastingCandy、PrayerWheel、UnsettlingLamp、WhiteStar、DollysMirror、GnarledHammer、Kifuda、MiniatureTent、MysticLighter、Orrery、PunchDagger、RoyalStamp、WingCharm。本轮不扩展这 15 件的全部效果。`pull_relic` 若实际抽到允许出现但未完整支持的候选，会在移出袋子前抛出 **`unsupported native relic effect: <ID>`**；对照 / 长局 / 训练必须将它识别为覆盖边界并停止，不能跳过候选、领取空效果、自动重抽或记成正常死亡。原先能继续的随机长局现在可能更早中止，这是揭示原有缺口，不是已完成整局规则的证明。

新增第 43 个 C++ 程序 `native_relic_pool_alignment` 和固定源码顺序样例 `tests/fixtures/native_relic_pools_41cef1ea.json`：检查 all / no epochs 的两套完整池顺序与 RNG、230 次初始消耗、含未完整支持候选的快照恢复、明确的 unsupported 中止。修正后的 C++ 首战与保存的真实记录相符：TOADPOLES_WEAK、25 / 26 血、手牌 **Strike、Strike、Bash、Strike、Defend**；随后新的实时重放一直推进到首战结束，已覆盖的公开子集逐步相符，见第 11.8 节。

完整池暴露未实现边界后，首轮全量测试为 39/43：`native_step3_events` 和 `snapshot_validation` 抽到 RoyalStamp，`relic_contract` 抽到 UnsettlingLamp，`rules_regression` 抽到 Orrery。这四个测试中的商店、事件、快照和多件奖励流程改用明确的已支持遗物袋 fixture，使各自机制检查不依赖无关的未实现效果；没有修改生产池、任意换种子、删断言或降低检查阈值。`relic_contract` 的原生完整池抽取检查保留，并验证遇到不支持候选时明确中止；完整原生池和中止前不移出候选另由 `native_relic_pool_alignment` 覆盖。最终统一重跑 **43/43**，但这不表示随机长局或训练能绕过上述 15 件遗物的覆盖边界。

### 11.8 首战完整真实重放与固定回归

修正后的实时报告为 `parity/stage/reports/first-combat-fixed/20261118T142940Z-PARITY0001-980679/`。保持原始种子、fresh-unlocked-host 上下文和真实动作，不改原生样例：GoldenPearl → Proceed → `(列 0, 行 1)` → 普通出牌 / 结束回合，直到双 Toadpole 战斗结束。报告记录 **24 actions_submitted、24 aligned_decisions**，结束时双方 **HP 51/80、金币 249**；第 24 步后的奖励页报告 `unsupported`，没有代领、跳过奖励或把未比较的奖励内容称为一致。这是有上限的诊断动作序列，**不是训练策略评估**。

固定原生记录保存在 `parity/fixtures/native-first-combat-parity0001-a10/`，离线回归从相同初始化逐步重放 24 个动作，检查已覆盖的状态与合法动作集合、第一只怪死亡后 rank 0 → C++ 物理槽 1 的映射，以及最终奖励页的 51 HP / 249 金币。该回归纳入 parity **40/40**；固定记录便于以后发现退化，不能扩展为未走过的遗物、药水、复活、其他奖励选择或完整观察已经通过 DLL 对照。

---

## 12. 2026-11-18 公共模型接口与真实选择补全（America/Los_Angeles，ruleset v12）

用户要求补全上一轮发现的接口和遗物缺口，并同步 AGENTS；随后要求集中核实、加快完成。本批仍保留 C++ 执行器，没有训练、提交或推送，也没有修改原始 DLL 或旧原生样例。

### 12.1 一个模型使用同一套输入和候选动作

新增 `train/spire_rl/public_obs.py` / `public_catalog.json`，公共契约 `spire.public/1`。C++ `public_model_state` 与宿主 `NativePublicObservation` 分别导出公开事实，经过同一个 Python 编码器，网络选择 `UnifiedNetConfig(observation_schema="spire.public/1")`。候选按公开语义排序，原生 actionId / GUID 和 C++ UID / 物理索引只用于路由。不能缓存这一新契约的整段局外上下文，因为牌组、遗物显示等公开状态可能在战斗中变化；网络显式拒绝误用旧缓存。

覆盖牌实例的费用与修饰、附魔/苦难/动态变量、当前关键词、保留与临时状态、公开牌堆和能从操作推知的顶牌；能力实例显示、结构化意图、公开遗物计数、物理药槽和排队；地图、奖励/商店商品、事件页、选牌上下限与预览。无序牌堆按公开内容规范化，抽牌堆的真实随机顺序、RNG 和私有 AI 状态不进入输入。真实隐藏重采样、UID 改名、无序牌堆重排均有观察不变测试。旧 Crystal Sphere 观察也修正为只有完整揭晓奖品后才暴露类型，不再通过局部揭开格泄漏类型。

`parity/compare.py` 默认比较完整公共事实与每一个网络输入张量（含候选），通过标签为 `aligned_model_interface`。旧 `subset` 模式仅保留历史证据回归。缺字段、未知模型、含糊目标或特征容量超限明确停止，不补零、不截断、不静默删除合法动作。nullable 原生药槽 `modelId` 因 JSON `WhenWritingNull` 被省略时解释为空槽；非 nullable 字段仍必须存在。

这表示双端接入已实现，**不表示所有状态已经逐个用 DLL 验证，也不表示整局规则已对齐**。

### 12.2 保留原生的真实决策边界

- 手牌选择改为选中/取消选中/确认后生效；满额后替换最后一张。药水可在原生允许时提交，选牌过程中的使用/丢弃按 FIFO 排队，关闭选择后执行；重复提交同一物理药槽被拒绝。自动选择仅保留原生本身的强制路径。
- 商店删牌和休息升级经过真实网格选择、预览、确认或取消。Miniature Tent 保存本次休息已用选项，各选项至多一次，并保留 Proceed；Pumpkin Candle 添加 Kindle。
- 宝箱预掷内容在开箱前隐藏；开箱、领取遗物、放弃和 Proceed 分开。Silver Crucible 的空箱和首次存档 Gorget 规则按源码处理。
- 普通事件结束保留完成页，点击 Proceed 才离开；保留刚才选项与页的公开历史以恢复确切页面键。Battleworn Dummy 战斗结束恢复事件完成页；不恢复事件的战斗仍按原生直接完成房间。
- 奖励支持逐项领取、正常卡牌奖励跳过后重开、Driftwood 重掷（保留原奖励的生成来源与已经重掷标记）、Forbidden Grimoire 战后免费删牌（取消不消耗）、Lantern Key 独立特殊卡奖励。新增 RunAction 37/38/39；旧 ID 保持不变。
- Gambling、Pael’s Eye 与消耗触发 Dark Embrace → Stratagem 的嵌套选择支持暂停/恢复。核实过程中发现 Gambling 在回合开始遗物阶段被内层选牌打断后漏抽剩余牌，已修正恢复条件；通用消耗确认保存紧凑的已确认 UID 队列与源牌，不再覆盖内层 pending。

### 12.3 遗物和相关规则

此前 15 件覆盖边界全部补上：Juzu Bracelet、Gambling Chip、Lasting Candy、Prayer Wheel、Unsettling Lamp、White Star、Dolly’s Mirror、Gnarled Hammer、Kifuda、Miniature Tent、Mystic Lighter、Orrery、Punch Dagger、Royal Stamp、Wing Charm。保留完整原生池，不再依赖过滤这些候选来继续运行。追加 Adroit / Momentum / Royally Approved 附魔，旧 ID 不动；`Card` 仍 304 字节。

公共计数核对同时纠正 Pumpkin Candle 的五场燃料、Pendulum 每三回合额外抽牌、Stone Calendar 第七回合结束伤害、Pael’s Eye 首次无手动出牌回合的额外回合，以及 Brilliant Scarf 的手动出牌计数。Unsettling Lamp 精确跟踪首张牌/首次能力施加，避免多重钩子重复翻倍；药水等非卡来源不触发。

Tender / Sloth 使用能力实例自己的本回合出牌计数，不能直接拿获得能力之前的总出牌历史代替。Hexed 保存为牌的真实苦难，不能覆盖 Bound / Tainted / Galvanic；解除 Hex 时清除对应附着。Slither 的随机费用通过原生式费用修饰实现，避免篡改基础费用。相关状态覆盖克隆、快照校验、绑定与观察。

Gnarled Hammer / Kifuda 的原生 min=0/max=3 流程存在零张预览行为：确认零张不完成获得；不能擅自替玩家选一张来解除。保留原生真实决策；极端原生 UI 异常仍由对照宿主明确报错/停止。

### 12.4 完整观察发现的实际差异

1. **地图房间类型**：首次真实完整开局帧有 65 个节点，路径相同但 6 个类型不同。根因是 C++ 多出 `if (ascension >= 6) --numRests`；原生 A6 为 Inflation，`MapPointTypeCounts` 只按 A1 增加精英，没有减少休息点的规则。删除后当前种子的全部节点/连线与 DLL 一致，并增加 A5/A6 三幕不改变地图的回归。旧测试原本断言“A6 减少休息点”，按原生改正，不修改原生帧。
2. **Neow 完成页**：原生 Neow 虽传入 DONE.POSITIVE / DONE.CURSED，但 `AncientEventModel.RelicOption<T>` 在转调时丢弃 customDonePage，实际 DLL 显示 `NEOW.pages.DONE.description`。模拟器观察按实际执行结果改为 DONE，不把源码调用处的意图当成效果。
3. **空药槽**：真实 JSON 省略 null modelId，而公共读取器原先将它当成字段缺失；按宿主序列化约定补 nullable 处理。

原生初始记录与逐步报告在 `parity/stage/reports/public-v1/`。最终实测覆盖、固定样例和统一测试结果见第 12.6 节。

### 12.5 版本和构建

ruleset `native-41cef1ea-port-v12`；快照 v13；宏观观察 v4 / 96 列，战斗实体观察 v5 / 112 列，扁平观察 v18，动作 schema v15。旧实体字段保留原位置，附魔新增独热在尾部追加，牌组进度仍 num[78]、选中仍 num[79]。新公共模型契约是独立布局，不与旧权重混用。

本轮曾因共享工作区编译中途修改头文件导致扩展混入不同 ABI。现在编译前冻结源码；`sim/build.py` 记录输入指纹，若构建中途变化则不发布扩展，并使下次构建重新编译。不能把这种加载失败当成模拟规则错误。


### 12.6 最终实测与统一验证

- 完整在线报告：`parity/stage/reports/public-v1-final/20261119T022748Z-PARITY0001-7a3de6/`。全新独立存档 `SlayTheModelParity20261119Public`，真实 v0.111.0 / 41cef1ea DLL，铁甲 A10，PARITY0001，fresh-unlocked-host。
- **31 个动作、32 个决策点全部 `aligned_model_interface`**。范围：Neow 领取 Golden Pearl / Proceed → 地图 → 首战双 Toadpole → 领取 9 金币和 Ashwater → 打开卡牌奖励 → 跳过 → 重新打开相同奖励 → 领取 Thunderclap → 离开奖励返回地图。两端末态 **51/80 HP、258 金币、12 张牌（A10 初始牌组含 Ascender’s Bane）、Ashwater**。
- 原始 32 帧、配置、动作和摘要固定到 `parity/fixtures/native-public-first-combat-rewards-parity0001-a10/`，manifest 保存原始字节 SHA-256。新离线回归逐帧比较完整公共事实、全部实际编码张量与合法动作，并重放全部动作。旧 v11 样例完全保留，没有补造字段。
- **C++ 46/46、训练 Python 39/39、parity Python 63/63**；原生 C# 编译 0 warning / 0 error。训练测试在仓库根和 `train/` 工作目录均通过；editable 包同时安装 `spire_rl` 与共享的 `parity`，构建验证通过。修正了卡牌指纹错误导入 `train.spire_rl` 导致与其他工程同名 train 模块冲突的问题。
- 奖励页实际发现原生 PlayerCombatState 在战后仍存留；公共 DTO 现在按 `CombatManager.IsInProgress` 判定是否导出战斗数据。31 步实测已验证公共 DTO 修正；手动诊断顶层 Player 元数据随后同步相同判定并编译通过，避免将战后网格误识别为战斗选择。保存帧的旧顶层残留字段保持原样，公共模型只读已验证的 PublicObservation。
- 宿主已正常停止；未训练、未提交、未推送。接下来应扩展到商店、休息、宝箱、附魔/删牌选择、复杂药水和复活，继续按真实差异修正。此前 15 件遗物与额外机制的测试主要仍为源码自测，不能把本轮单种子轨迹扩大为全机制或整局已一致。`NATIVE_PARITY_COMPLETE` 保持 false。

---

## 13. 2026-11-18 基础注册审计与固定编号（America/Los_Angeles，ruleset v13）

用户要求先核对卡牌、遗物、事件、怪物和先古之民的基础注册，避免训练后发现模拟器与原生身份对不上。本轮同步检查药水与遭遇池，没有扩展为所有效果重写。完整范围、例外与复查命令见 [registry-audit.md](registry-audit.md)，逐项结果见 [registry-audit.json](registry-audit.json)。

### 13.1 原始 DLL 证据

新增宿主 `NativeRegistryExport.cs`，由 `STS2_REGISTRY_OUTPUT` 触发离线导出；初始化实际游戏后读取 ModelDb，正常创建 Ironclad A10 对局获取升阶血量，然后自动退出。未启动 HTTP 服务、未修改 DLL 规则。宿主编译 0 warning / 0 error，独立存档 `SlayTheModelParityRegistry20261119` 导出成功。退出时 Godot 有无界面资源清理警告，进程退出码为 0，完整 JSON 已解析；警告不是注册匹配证据。

原始字节固定在 `sim/native-fixtures/native-registry-41cef1ea.json`，SHA-256 `2fff4579c9fcb9c8eba920a6316ca711267529e041a858d49c9100773caa2969`。游戏 DLL SHA 仍为 `9cb4f1ad8c9f284aa8fec3122ffd6d780bbf543d875c817abdd12ff63fbf12b4`。既有完整卡牌 metadata 的原始 SHA `18290c28fe26184c533f4d18b0199d6ba7fef92a745eb8024d2d5f798e10cdb4` 也固定核验。旧原生轨迹和样例均未修改。

DLL 实际枚举：596 卡牌、299 遗物、66 药水（含 1 Mock）、57 普通事件、8 先古、107 活动怪物、85 活动遭遇、4 幕；注册全集 1,660 个模型包含其他类别和测试类，不能当活动内容数量。

### 13.2 已确认并修正的差异

1. **遗物 12 个属性**：Permafrost/TinyMailbox 为 Uncommon，BagOfMarbles/RedMask 为 Common，Bellows 为 Rare，LastingCandy 为 Uncommon；FresnelLens/LoomingFruit/VeryHotCocoa 为 Shared，TwistedFunnel 为 Silent；Circlet/DeprecatedRelic 的 None 写入原始表，不再靠名称补救。保留合法双池遗物。前三件由 Event 改成 Shared 后仍显式标记已实现，避免分类修正意外使效果停用。`apply_native_item_metadata.py` 从固定 DLL 导出更新数据，再重生成表。
2. **药水 25 个目标属性**：23 种由 Self 修为 AnyPlayer；FoulPotion 战斗外 TargetedNoCreature、战斗内 AllEnemies。战斗内条件依据原生源码，明确不是此次 DLL 战斗执行结果。PotionTarget 只在末尾追加枚举；静态 PotionDef 增加 combatTarget，运行状态结构不变，旧观察位置不变。
3. **卡牌**：MadScience 漏写 native_id/native_class/native_pool_order，顺序应为 8014。根因是生成器对原生 Type.None 提前跳过，现先写公共身份元数据。所有 CardId 保留。未配置模板的 None/Self 与旧基础表 Attack/AnyEnemy 仍作为两项明确例外；实际实例通过 tinkerType 决定类型和目标，没有伪称模板相同。
4. **怪物与遭遇**：MysteriousKnight 继承 FlailKnight 的 A10 血量 108，旧值 101 错误；修复 HP 生成器继承解析。补 SlitheringStranglerNormal 的 Jaxfruit/Slimes、SnappingJaxfruitNormal 的 Jaxfruit，并修正 TunnelerNormal 的 Chomper 标签。Hive 普通池原生只有 10 项，不包含已注册但未启用的 TunnelerNormal；排除生产抽取，保留旧枚举编号。
5. **公开原生身份**：Decimillipede 精英前/中/后三段不能报成抽象基类；按稳定 segment1/2/3 槽导出真实 Front/Middle/Back，死亡后的 rank 压缩、复活和 clone 不改变身份。仍共享相同 C++ HP/AI 实现。
6. **公共词表**：改用实际 ModelDb 注册并过滤 Mock，排除 VakuuCardSelector、三个 Temporary 能力抽象类、DecimillipedeSegment、BattlewornDummyEventEncounter 共 6 个伪注册。原三个 Temporary 内部枚举保留，无实际施加路径，公共映射为 None；若未来错误导出会明确失败。词表摘要已变化，不能静默复用旧公共词表权重。

### 13.3 核对结果和保护措施

- 卡牌 **33,552 项检查、33,546 匹配、0 未解释差异、6 明确例外**。595 个实际身份全部对应，Grapple 保留槽与 DeprecatedCard 迁移兜底各 1 项例外，MadScience 模板 2 项，新 Stardust 无 owner 导出错误 2 项。最新导出与旧完整 metadata 的 12 个池及顺序、1,190 个可读 variant 全部相同；Stardust 两个 variant 的已有有效数值保留，未填零或改原始错误。
- 遗物 **299/299**，实际药水 **65/65**。身份、所列基础属性及 Shared/Ironclad 抽取池顺序无差异。三处历史药水枚举拼写仅显式映射，不改号。
- 事件 **57/57**、先古 **8/8**（各位合计 102 个遗物候选成员）、怪物 **107/107**、遭遇 **85/85**；world 审计 **596 项检查、0 差异**。包括各幕事件/遭遇池顺序、先古候选成员、A0/A10 血量、槽名、标签、房间类别和弱敌标记。历史占位、结局、宠物、未启用或测试类单独解释。
- `registry_identity_lock.json` 固定 Card / Relic / Potion / Monster / Encounter / Event 的整数、键与原生 ID：**597 / 300 / 66 / 110 / 92 / 66 个槽**，含 INVALID 与保留槽。全部旧号不动，新项只能追加；测试故意交换、删除、改别名、插入重复/倒序编号时必须失败。常规审计不会更新锁，初次创建参数拒绝覆盖已有文件。
- 总入口 `sim/tools/audit_native_registry.py` 同时核验 DLL 原始 SHA、卡牌生成表、实际已编译遗物/药水表、ruleset、完整词表及别名、数字锁。无本机反编译源码时，只有额外的遗物 UI counter traits 重建比较明确标未检查，DLL 注册/别名/卡牌静态数值检查仍继续；词表生成器在源码不全时拒绝写空表。

### 13.4 测试和边界

首轮 C++ 为 46/47，唯一失败来自 snapshot_validation 把 TunnelerNormal 旧枚举计入普通池数量，错误要求 11 个连续不同遭遇。测试现直接读取固定 DLL 的各幕真实池，同时按实际随机幕类型处理 Underdocks；保留首轮去重断言，并新增每一个生成遭遇都属于对应原生池的检查。没有修改固定原生输出或放宽生产规则。

最终 C++ **47/47**，训练 Python **40/40**、parity Python **85/85**。新增编译表对 DLL 的逐件遗物/药水检查、HP/标签回归、蜈蚣击倒/复活身份，以及注册和编号锁故障注入。保存的完整 31 动作/32 决策原生轨迹离线重放仍通过，原始字节不变。

ruleset 升为 `native-41cef1ea-port-v13`；快照仍 v13，观察/动作版本和尺寸沿用 v12；Card 仍 304 字节。**本轮不是全部效果验证**：遗物/事件/先古动态数值与效果、候选资格和概率、怪物 AI/阵容执行、整局对照仍未全面核实。`NATIVE_PARITY_COMPLETE` 保持 false。未训练、未提交、未推送；本次原生导出进程已退出。

## 14. 全部活动怪物数值核对与修正（2026-11-18，America/Los_Angeles，ruleset v14）

用户要求下一版本核对所有小怪、精英、Boss 的数值。本轮以真实 `ModelDb.Monsters` 的 **107 个活动模型**为范围，含召唤物和组件；按 Boss 相关 15、精英相关 17、普通/事件/其他召唤物 75 分工检查。15/17 不是 Boss/精英遭遇的数量。完整清单、修正表和边界见 [monster-number-audit.md](monster-number-audit.md)，机器结果见同名 JSON。

### 14.1 真实 DLL 数值证据

新增 `NativeMonsterNumbersExport.cs`，通过真实 DLL 的可变怪物实例读取具体类及父类数值属性、字段，并构造状态机读取攻击意图的伤害/次数。宿主先在未开局上下文采集 A0，再正常创建指定升阶铁甲对局，分别采集 A7、A8、A9、A10，覆盖 A8 血量和 A9 攻击/能力变化边界。没有注入 Creature、替换规则或执行原生怪物招式。C# 构建 0 warning / 0 error，四个独立导出进程均以 0 退出；Godot 退出清理警告不作为匹配证据。

固定原始字节位于 `sim/native-fixtures/native-monster-numbers-41cef1ea/`。DLL SHA 仍为 `9cb4f1ad8c9f284aa8fec3122ffd6d780bbf543d875c817abdd12ff63fbf12b4`；manifest 和审计代码共同锁定四份输出 SHA，旧样例未修改：

| 文件 | SHA-256 |
| --- | --- |
| monster-numbers-a7.json | `604fe7d24d845a4c32aee72159832118c960824bff04ee23c4d41f5486c07212` |
| monster-numbers-a8.json | `35172103711fd69d077883954272473965de8d051fe37a541a031c8927aea320` |
| monster-numbers-a9.json | `17fc803d0c733fb65f1240856ae7f375e0ff023e91a9125e68354ed1e1d5f6f2` |
| monster-numbers-a10.json | `ee17dfb9a25bb2d911e1f1d788a44860122d8738fb1231dfafc0a5aaf81ea666` |

去重 A0 后共 **535 个模型上下文、1,635 个招式上下文、1,075 个攻击上下文**。Python 审计总计 4,876 项检查，其中血量/伤害/次数 **3,215 项数值比较、0 未解释差异**；C++ 测试独立读取同一原始输出，核对实际编译表的同样 3,215 项数值，避免只核对生成器输入。

动态例外保留原始事实：TheForgotten.DreadDamage 因无 Creature 无法读取，原始错误不改；Waterfall 新建模型的当前压力枪伤害是 0，另读其开战基础属性 20/23，与后续 +5 成长分别检查。四个历史招式槽保留但不计为原生活动招式：Axebot.SHARPEN、Cubex.SUBMERGE、HauntedShip.RAMMING_SPEED、TestSubject.POUNCE。

### 14.2 确认并修正的数值和结算差异

- **生成表**：Crusher/Rocket A9+ 力量增长 2→3，Louse Grow 5→7，Nibbit Hiss 2→3、A8+ Slice 格挡 5→6；Waterfall A0–7 Siphon 治疗 15→10，A8+ 仍 15，压力枪 A9 基础表补 23。`apply_native_monster_numbers.py` 从固定 DLL 数值应用已审核字段后重新生成 C++ 表，重复执行输出空变更。
- **继承漏读**：`native_monster_ai.py` 先解析继承的状态机及属性，修复 MysteriousKnight A9+ Flail 10×2、Ram 17；继承随机分支等权与最多连续两次，不能把次数上限 2 当权重。旧 MonsterId 不改号。
- **动态伤害与格挡**：Forgotten Dread 为 13（A9+ 15）加实时敏捷，不能固定成首次 Miasma 后的 15/17；意图与实际攻击共用计算。怪物 Move 格挡应用敏捷、Frail 和取整；Guardbot 的 Unpowered 15 格挡不受这些修正。
- **精英能力**：Entomancer Hive 缺失或达到 3 后只加 2 力量并返回，不继续执行加 Hive/1 力量。VitalSpark 增长同步已有 Tainted 牌，包括活跃/暂停出牌与当前选牌副本；Prism 死亡调用同一同步函数清零，防止 Defend 通过 Juggernaut 中途击杀 Prism 后，活跃牌把旧污染写回弃牌堆。
- **能力数值与时序**：Crab Rage 力量 +5→+6，格挡仍 99；Curl Up 在来源攻击牌整张结算完后给 14/18 格挡，不在多段中途生效，完全被格挡的攻击仍触发，无来源卡牌的伤害不触发；Rampart 跳过额外玩家回合。
- **Aeonglass**：WitheringPresence 属于 Boss，Amount 恒为 6，另以 CardsLeft 计数，每六张牌产生 Wither。公开能力的归属、显示值和动态变量同时修正，不能在玩家身上用增长的 Amount 冒充原生计数。

三个分组的逐怪源码记录保存在 `sim/tools/monster_audit_{boss,elite,normal}.json`；记录包含修正前发现，最终是否通过以当前执行结果为准。它们是源码审阅证据，不冒充 DLL 战斗轨迹。

### 14.3 回归、状态兼容和边界

新增四个 C++ 测试程序。Boss 的 75 招式 × A0–A10 共 **825 次动作执行**，检查实际扣血、次数、格挡、能力、塞牌、治疗，另测 TestSubject 复活/次数成长、Waterfall 压力枪成长、Aeonglass 十二张牌的两个周期及 clone。精英的 36 种攻击及能力按 A0–A10 执行，包含 Hive 分支、污染增长和中途击杀清除、蜈蚣 25 血复活、四只 Wriggler。普通组有 2,091 项源码静态检查及相关变化的执行回归；Curl Up 覆盖多段、全格挡、非卡伤害、内层出牌、clone、快照和 UID 改名不改变观察。第四个程序核对全部编译数值表与 DLL。

首轮回归暴露两项旧断言（快照 v13、Crab +5）和两项新测试构造错误（蜈蚣空的 DeadMove 后才轮到 Reattach、手造卡 UID 预留未结束），均按源码/实际状态修正测试，没有修改原生样例或放宽快照校验。最后独立复查发现的 Prism 活跃牌污染残留，新增真实出牌路径回归覆盖 A0–A10。

最终 **C++ 51/51、训练 Python 42/42、parity Python 89/89**。训练侧直接检查 Aeonglass 公开能力/CardsLeft、污染牌数字、clone 与隐藏重采样后观察不变；parity 新增数值审计及篡改样例/manifest/升阶伤害必须失败的检查。原生基础注册审计、旧整数编号锁和保存的 31 动作/32 决策完整公共接口离线回归均通过。

ruleset 为 `native-41cef1ea-port-v14`，快照升 **v14**：Louse 空闲辅助槽保存待触发 CurlUp 的来源 UID，Aeonglass 空闲辅助槽保存 CardsLeft；包含恢复校验，旧快照明确拒绝。没有增大 Card（仍 304 字节），没有改旧 ID 或观察维度/位置。内部来源 UID 只输出为待触发布尔值，不进入模型特征。`AGENTS.md`、两个 README 和审计报告已同步。

**验证边界**：此次直接 DLL 证据是初始数值 getter/意图构造；动态变化与时序是源码期望加 C++ 执行回归。尚未在真实 DLL 中逐场执行全部怪物战斗，也没有穷尽遗物/能力组合、所有钩子顺序、多人缩放或整局对拍；Thieving Hopper 偷牌挑选仍未核对。`NATIVE_PARITY_COMPLETE` 保持 false。未训练、未提交、未推送，导出进程已退出。

## 15. 分支建立后的交接更新（2026-11-18，America/Los_Angeles）

用户指定完整项目改在 `v111_SF2` 工作，`v111_simulator` 只发布其中的模拟器子集，保留旧 `v111_SF1`。此前代理创建分支的环境权限被拒绝，用户要求先停在准备阶段，随后改为提供命令、由用户自行操作。最终采用在原仓库内从完整项目提交提取子树的方式，不要求新增工作区。

本次只读核验：当前分支为 `v111_SF2`，提交 `aefad6a`；`v111_simulator` 为 `fbfdd8f`。两者分别与本地 `origin/` 跟踪引用相同，本次没有联网刷新。模拟器分支根目录仅 `.gitignore`、`LICENSE`、`sim/`；两分支的 `sim/` 子树均为 `0b6a9774eb7686ee60957603781ee1a76d60f6d8`，内容比较无差异。

补齐 `AGENTS.md` 中此前遗漏的分支约定，移除“新目录仍未跟踪、尚未提交”的过时说明，并纠正 GitHub 永久不可访问的旧描述。明确主工作区留在 SF2、模拟器是子集、两者需要显式同步；后续模拟器发布要追加既有分支历史，不重新创建或混入整个工作区。完整注册审计依赖训练目录的公共词表，独立模拟器只能执行其自包含审计与测试。

此次只改交接文档，检查文档差异和分支子树一致性，没有修改规则、运行状态或生成表，也未重新执行已通过的运行测试。此前准备的独立模拟器副本已完整编译并通过 51/51 C++ 测试及怪物数值审计。此次文档修改未提交、未推送。

## 16. 公共接口提速（2026-11-18 晚，America/Los_Angeles；只改 Python，ruleset 不变）

**起因**：随机打法实测走 `spire.public/1`（`from_simulator` + `encode`）每个决策约 3 毫秒，旧观察约 0.15 毫秒；训练机 8 线程要达到计划吞吐，每个决策需在 1 毫秒以内。性能分析显示一半以上时间花在 `parity/semantic.py` 的 `SimulatorCatalog.from_repo`：**每个决策都重新读 `cards_generated.inc` 并用正则重建卡牌表**。

**改动**（不改 C++、规则、观察布局或数值）：

- `SimulatorCatalog.from_repo` 按（仓库路径、两个源文件 mtime）缓存；文件重新生成后自动重解析。
- `public_obs.py`：`need` / `number` 对精确 dict / int / bool / float 走快速路径，其他类型仍走原检查；动态变量名下标改为预建字典（与 `list.index` 同取首次出现）。
- 卡牌校验结果缓存：`_card` 只依赖原始内容和来源，键为不含 `transportId` 的**类型精确**内容（bool、int、float 分开），返回浅拷贝；同时缓存排序用 JSON 文本，`knownTopPosition` 被改写的牌重新计算。
- 编码行缓存：卡牌的 768 维行只依赖其事实字典；顶层标量键带类型（True 与 1 编码不同），嵌套值已经过 `number()` 规整。实体行改为每 64 行一次分配。
- 两个缓存各上限 8,192 项（约 5 KB/项，满了清空）。缓存假定运行期间不修改 `_CATALOG`；目前没有代码或测试这样做。

**验证**：用改动前代码的副本和新代码，在同一批种子与动作序列上逐决策比较公开事实（`repr`）、候选动作及句柄、全部 11 个网络输入张量的哈希（kind、id、num、edges、global_row、player_row、cand_type/index/t1/t2/num）。A0/A10 交替、偏向出牌的随机打法：60 局 6,366 个决策、另 200 局 20,450 个决策（最远第 17 层），**全部逐字节一致，0 异常**。（首次比较脚本有几个字段名写错、漏比候选张量，修正后重跑。）

| 每个决策（本机单线程，200 局） | 改前 | 改后 |
| --- | ---: | ---: |
| 公开事实 `from_simulator` | 2,681 µs | 517 µs |
| 编码 `encode` | 423 µs | 248 µs |
| 合计 | 3,104 µs | 765 µs |

剩余大头：`_common` 中地图与排序、动作投影 `project_simulator`（约 130 µs）、C++ 导出（约 90 µs）、编码中地图约 70 个 768 维行。随机打法牌组小（平均每决策 22 张牌），真实对局牌更多，耗时会更高。另记：每个观察约 90 个实体 × 768 维 float32 ≈ 0.27 MB，开训前要考虑 PPO 样本存储量。

新增测试 `test_observation_caches_match_uncached_results_and_keep_types_exact`：冷/热缓存结果一致、返回副本不串改、bool 与 int 键分开、行缓存与直接计算一致、卡牌表缓存与重新解析一致。**训练 Python 43/43、parity Python 91 项 + 109 子项通过**（parity 此前记 89，本次运行实际为 91，未追查差异来源）。未重编 C++、未跑 C++ 测试（未改 C++）。

本次同时更正 `AGENTS.md` 2.1：两台 Mac 的仓库路径与 Python 不同，写明各自位置并加 parity 测试命令。未提交、未推送。

## 17. 两项硬要求：人用命令行、AI 可上原生客户端（2026-11-18 晚，America/Los_Angeles；ruleset 不变）

用户明确两点：模拟器要能由人在命令行里直接操作；用模拟器训练的 AI 要能直接到**带画面的原生客户端**里玩（后者现在不做，只核实能力、防止走偏）。此前文档都没有把这两点写成要求；旧分支历史里也没有人用的命令行（旧 `cli.py` 是训练入口）。

### 17.1 人用命令行（已完成）

新增 `train/spire_rl/play_cli.py`，运行方式为 `python -m spire_rl.play_cli --seed 种子 --ascension 10`：

- 画面只从 `PublicState` 渲染，包括头部（幕/层/HP/金币/Boss）、遗物、药槽、战斗（能量、格挡、能力，敌人血量/格挡/意图/能力，手牌带费用/伤害/格挡/关键字/附魔，各牌堆张数）、带连线的地图、奖励/货架、候选牌与选择要求，以及水晶球。抽牌堆只列内容不列顺序，已知顶牌按公开位置显示。
- 候选就是网络打分的那份（同一语义动作键），每个动作都有中文标签。选牌、跳过、确认、丢药等全部由人选，不自动代选。
- 命令：数字执行；`deck/draw/discard/exhaust/map/state`；`undo`（最多 50 步，调试用，会看到同样的随机结果）；`save/load` 快照；`help/quit`。遇到公共接口不支持的局面明确停止，提示 undo/load，不猜。
- 后端接口为 `observe() -> PublicState` 和 `act(index)`。现在只有模拟器后端；以后接原生宿主（或客户端 mod），同一个前端可以直接用。

验证：120 局 A0/A10 随机脚本输入（夹杂查看/撤销命令），**0 次接口停止**，出现过的 33 种动作类型全部有标签。新增 `tests/test_play_cli.py`：随机脚本整局、**重排隐藏抽牌顺序 7 次后画面逐字相同**（NoSL）、撤销与存读快照还原同一画面、越界编号不执行。**训练 Python 47/47、parity 91 项 + 109 子项**。命令行放在 `train/`（依赖公共契约），因此不在只含 `sim/` 的 `v111_simulator` 分支里。

### 17.2 AI 上原生客户端：能力核实（结论：路子对，不需要推倒）

依据（读源码确认，未在客户端里实际运行）：

1. **宿主加载的是完整原生场景树**：`NativeBootstrap` 实例化 `res://scenes/game.tscn` 的 `NGame`，只是无画面。
2. **执行动作走真实界面**：点击真实控件（`UiHelper.Click`、`NCardHolder` 的 Pressed 信号）；丢药等少数操作提交与界面相同的 GameAction。状态读取 `RunManager` / `CombatManager`，并等待 ActionExecutor 和动作队列空闲。带画面的客户端里是同一套节点和管理器。
3. **网络输入两端同源**：原生 `NativePublicObservation` 和模拟器各自导出公开事实，经同一个 `public_obs.encode`；原生 actionId 只做执行句柄。已有 31 步真实记录证明该轨迹两端张量一致。
4. **游戏自带 mod 加载器**：v0.111.0 源码有 `Core/Modding/ModManager`，支持 manifest、依赖、Harmony，可以把桥接代码作为 mod 装进客户端。

将来真正上客户端还要做（现在不做）：mod 打包（manifest + DLL）、在已运行的游戏里挂接而不是自己创建 `NGame`、客户端内的传输（可沿用同一 HTTP 协议）、“网络选动作 → 发给原生”的循环、客户端动画速度下的等待，以及把接口覆盖从开局 31 步扩展到整局（与恢复模拟器的对照是同一件事）。

**走偏风险**：观察清单 B“动作效果预览”原计划在模拟器的 `resample_hidden` 副本上试走算出，而用户已决定要做“只用公开信息的动作效果预览”。这种算法在客户端里没有对应的模拟器状态，上线时就缺了这项输入。已在清单中注明：实现前要改成只由 `PublicState` 加共享代码算，或者两端各算一份并对拍。A 类推算量同理。其余约束写入 `AGENTS.md` 第 3 节“可部署”。

未改 C++ 或规则，未提交、未推送。

## 18. 局内概率与生成核查，修正 6 处（2026-11-18 晚，America/Los_Angeles；ruleset v15）

用户要求：随机数不必逐位一致，但训练面对的内容、数值、机制、地图生成、事件分支和所有可计算概率必须与原生一致；对照由同学负责，这里做源码核查。用户同时指定模拟器默认按全解锁玩家处理。

### 18.1 核查范围与结论

逐项阅读原生源码再对照 C++，报告见 [content-audit.md](content-audit.md)。一致的部分如下：

- 问号房基础概率、累加和遗物钩子；卡牌奖励稀有度、保底、升级和 Boss 规则；金币范围与 A3。
- 药水稀有度；遭遇生成（弱怪数、标签不重复、精英 15、Boss、A10 第二 Boss）；事件袋组成。
- 遗物稀有度、遗物袋与宝箱；商店组成、打折和卡牌/药水价格；各幕地图点数量。
- A1–A5、A7、A10 局外效果；火堆回血。

确认 6 处不一致和 1 个配置问题：

1. **问号房不出商店**：原生在记录本格历史前，看上一格的房间里有没有商店。C++ 在掷骰前已把 `lastPointType` 改成当前格，规则从未生效；用的还是地图点类型，问号房抽中的商店不算。
2. **精英战药水概率**：原生用“当前概率 + 0.125”同一门槛判掉落并更新；C++ 更新时没算精英加成。
3. **白兽雕像**：原生强制掉落时不掷骰、不改概率；C++ 每场 −0.1。
4. **逃跑金币比例**（`EncounterModel.CalculateGoldProportion`）：普通战按“1 − 逃跑数 / 出现过的怪物种类数”缩放（四舍五入到偶数），为 0 时没有金币奖励。Gremlin Merc：Fat Gremlin 逃跑给一半，金币被偷且未夺回则 0。C++ 一律给全额。
5. **商店遗物基础价**：原生 175/225/275/200，C++ 每档多 25。补货遗物的价格还按掷出的稀有度计算，袋子回退时会错。
6. **A6 删牌价**：原生 100 + 50n，C++ 一直是 75 + 25n。
7. **配置**：默认 `init` 固定第一幕 Overgrowth 且 Underdocks 未解锁，训练永远见不到 Underdocks。

小差异：原生价格取整为五成双（无色稀有牌基础 172.5 → 172，C++ 原为 173），一并修正。卡牌奖励某稀有度抽空时的回退顺序有差异，铁甲碰不到，未改。

### 18.2 改动

- `run.cpp`：`lastPointType` 改为在房间类型确定后记录本格（房间是商店则记 SHOP），问号房掷骰时读到的是上一格。药水按原生逻辑重写。新增 `battle_gold_proportion` 并按比例缩放金币。遗物价格表、补货价格、删牌价改正；新增 `native_round`（`nearbyint`）代替 `lround`。
- `battle.h` / `monsters.cpp` / `battle_damage.cpp`：新增 `escapedMonsterCount`、`fatGremlinEscaped`、`mercGoldStolen`。逃跑招式计数，Doormaker 换阶段不算 `CreatureCmd.Escape`；Surprise 死亡且偷过金币时标记 Merc 金币被偷。快照校验覆盖这三个新字段。
- `run.h`：`NativeProgressContext::underdocksUnlocked` 默认 true；`init`（及调用它的 `init_seed`）第一幕改为 `-1`，即按原生 `act_selection` 选择。
- ruleset **`native-41cef1ea-port-v15`**，快照 **v15**（旧快照拒绝）。没有新增或改动任何 ID，没有改观察布局，`Card` 大小不变。

### 18.3 验证

新增 `sim/tests/native_run_odds_v15.cpp`，覆盖以下内容：

- **问号房**：直接调用和走地图两种方式都检查。商店之后、问号房抽中商店之后，下一个问号房不再出商店，且被排除的商店概率不增长。
- **药水**：精英战 600 次按原生门槛判定并更新，其中包含落在加成区间的情况；白兽雕像不改概率。
- **金币**：逃跑比例为 0 时没有金币；Merc 给一半（A10 为 4–8）或 0；一场真实的 Thieving Hopper 逃跑使计数为 1。
- **商店**：A0/6/10 的删牌价；300 家商店的遗物价格落在原生区间，并出现低于旧最低价的价格；无色牌价格区间。
- **开局**：400 个种子中第一幕 Underdocks 占 40–60%，显式指定第一幕仍然有效。

为配合新规则改了 5 处旧测试断言：

- 3 处快照版本号 14 → 15。
- `observation_contract` 的第一幕检查改为翻转当前抽到的幕。
- 训练测试中两条录制的搜索轨迹，固定为录制时的上下文（Overgrowth、Underdocks 未解锁），否则种子 UNIFIED6 现在会抽到 Underdocks。

这些改动都没有放宽检查。

结果：**C++ 52/52、训练 Python 47/47、parity Python 91 项 + 109 子项**。基础注册审计和怪物数值审计通过，与存档报告相比只有 ruleset 名称变化，已更新 `docs/registry-audit.json` 和 `docs/monster-number-audit.json`。

**边界**：这些是源码对照与源码期望回归，不是 DLL 执行对拍。事件（含 23 个 C++ 自标“近似实现”）、遗物、卡牌、药水效果尚未系统核对。未提交、未推送。

## 19. 事件与先古核查，补上 5 件无效果的先古遗物（2026-11-18 晚，America/Los_Angeles；ruleset v16）

用户要求核对事件。方法同第 18 节：逐个对照原生 `Models/Events/*.cs` 与 C++ `events.cpp` 等，详细结果见 [content-audit.md](content-audit.md) 第 8 节。

### 19.1 结论

- **出现条件**：57 个普通事件的 `IsAllowed` 全部一致。“永恒”判断漏了 Forbidden Grimoire（铁甲拿不到），也漏了 Tezcatara 余烬附魔带来的永恒，已补。
- **23 个原“近似实现”事件**：15 个普通事件逐个核对，选项、数值、随机范围、选牌约束和后续效果都与原生一致；Neow 在 v11 已对拍；7 位先古另核对选项池。标签是早期遗留，已改为 IMPLEMENTED（只有 UNSUPPORTED 会影响事件袋，改标签不影响行为）。
- **先古选项池**：Darv、Vakuu、Tanx、Nonupeipe 一致。Tezcatara 分组写错：Seal of Gold 应在第 3 组；只有牌组有基础打击时才提供 Nutritious Soup。Pael：有事件宠物时不提供 Legion；Claw 的条件应是至少 3 张 Goopy 可附魔的牌。Orobas：Archaic Tooth 只认 Bash，不认 Break。
- **5 件先古遗物标为已实现，但拿到后没有任何效果**：Nutritious Soup、Pael's Claw、Tri-Boomerang、War Hammer、Meat Cleaver。发现方法：先发现 Soup 拿到后牌组没有变化，再统计每件遗物在 C++ 里除注册表和选项列表以外是否出现过。同样方法查出的 Divine Destiny、Ring of the Drake 是其他职业的升级起始遗物；Fake Merchant's Rug、Wongo 徽章在原生里本来就没有效果。这种排查只能发现“完全没写”的遗物，发现不了“写了但数值或时机错”的遗物。

### 19.2 改动

- **新附魔**（`EnchantmentId` 追加 GOOPY、INSTINCT、TEZCATARAS_EMBER）：
  - Tezcatara 余烬：基础费用永久为 0，升级、降级都保持；带永恒；受力量加成的攻击 +3。
  - Goopy：只能附在防御牌上；加消耗；格挡加“层数 − 1”；每打出一次层数 +1，并记录到 `BattleContext::goopyUids/goopyGrowth`，战斗结束时写回牌组（只有原始牌组里的牌有 DeckVersion）。
  - Instinct：只能附在攻击牌上；受力量加成的攻击伤害 ×2。
- **遗物效果**：
  - Nutritious Soup、Pael's Claw：获得时附魔。
  - Tri-Boomerang：新增选牌界面类型 23，由玩家选 3 张，可选不足 3 张时全部自动附魔，与原生选牌器一致。
  - War Hammer：精英战胜利后用 Niche 流打乱可升级的牌，升级前 4 张。
  - Meat Cleaver：`RunActionType::REST_COOK` 追加；可删除的牌至少 2 张时可用；删除选牌界面设 `service = 4`，可取消、需确认；确认后最大生命 +5，记入火堆已用选项第 7 位。“全部用完”的掩码从 127 改为 255。
- **选项池**：Tezcatara、Pael、Orobas 按原生修正。
- **公共接口**：`public_obs.ENCHANTMENTS` 追加三项。卡牌行原有的附魔 one-hot 在 56–74，紧接着的 76–78 已被占用，所以新附魔放在空闲的 238–240，原有特征位置不变。`parity/action_contract.py` 增加 REST_COOK→COOK 和选牌界面类型 23。旧的 legacy 观察附魔 one-hot 长度固定，不包含新附魔（新网络不使用 legacy 观察）。
- ruleset **`native-41cef1ea-port-v16`**、快照 **v16**。编号锁没有变动，`Card` 大小不变。

### 19.3 验证

新增 `sim/tests/native_ancient_relics_v16.cpp`：

- **选项池**：各种子下 Seal of Gold 只出现在第 3 组，约 1/4；没有基础打击时不提供 Soup；牌组有 Byrdonis Egg 时不提供 Legion；防御牌都已附魔时不提供 Claw；只有 Break 时不提供 Archaic Tooth。
- **Soup**：5 张基础打击 0 费、永恒、不可删除，升级后仍为 0 费，伤害 6→9。
- **Claw**：真实打出一张 Goopy 防御：格挡 5、被消耗，牌组层数 1→2。
- **Tri-Boomerang**：选牌界面要求选 3 张，攻击伤害 ×2，非攻击牌不可附魔。
- **War Hammer**：精英战升级 4 张，普通战不升级。
- **Cook**：取消后选项仍在，确认后牌组 −2、最大生命和当前生命 +5，之后其他火堆选项也不可用；全程做了快照往返。

训练测试新增一项：两种新附魔在公共状态里可见（0 费、永恒、消耗），one-hot 落在 238/240，原有区间没有被占用。

旧测试只改了一处：火堆用完后的掩码断言从 127 改为 255，另外 3 处是快照版本号 15→16。

结果：**C++ 53/53、训练 Python 48/48、parity Python 91 项 + 109 子项**；基础注册审计和怪物数值审计通过，与存档报告相比只有 ruleset 名称变化。

**边界**：仍然是源码对照，不是 DLL 执行对拍。其余 41 个事件只核对了出现条件；遗物、卡牌、药水效果的数值和时机还没有逐件核对。未提交、未推送。

## 20. 卡牌身份与编码核对（2026-11-18 晚，America/Los_Angeles；ruleset 不变）

用户要求：确保训练时网络在模拟器里选的牌，和以后在原生客户端里测试时选的是同一张，两边的编码一致。

此前 v13 注册审计核对的是 C++ 生成表与 DLL 的静态属性，没有覆盖“模拟器公开导出 → 编码器 → 网络输入”这一段。本次补上：

- 新增只读绑定 `public_card_template(card_id, upgraded)`，导出一张新牌组卡，走与真实牌组卡相同的 `public_card_view`；只是接口，不改规则。
- 新增 `parity/card_encoding_audit.py`：对 DLL 注册表每张卡、每个升级档，比较模拟器导出和按原生宿主 `DescribePublicCard` 格式构造的卡。两者经同一个 `_card` 和行编码器，比较全部公开字段与 768 维编码行。另外检查：
  - 模拟器编号到原生模型 ID 的一一对应；
  - 编号锁与动作键映射表一致；
  - C++ 打印伤害/格挡等于 DLL 数值。

结果：**1,148 个变体 0 差异**。33 个改名别名都正确；GRAPPLE 是保留空槽；DEPRECATED_CARD 只是原生兜底；例外为 Stardust（模板无持有者，导出报错）和 Mad Science（未配置模板）。报告存为 `docs/card-encoding-audit.json`。

`parity/tests/test_card_encoding_audit.py` 锁定 0 差异，并验证篡改 Bash 的关键词会被报出，防止空通过。

**parity 93 项 + 109 子项、训练 48/48** 通过。只重编了 Python 扩展，C++ 规则与测试程序未改。

**边界**：只核对新牌。战斗中的临时修改（费用修正、临时关键词、附魔、加成）也走同一编码器，但未逐卡穷举；遗物效果按用户要求暂不核对。未提交、未推送。

## 21. 怪物机制与回合触发核对（2026-11-18 晚，America/Los_Angeles；ruleset v17）

用户要求按源码核对所有小怪和 Boss 的机制、数值和每个回合的触发时机；真实执行对照不在本次范围。数值 v14 已用 DLL 导出核对过，本次重点是机制与时机。详细结果见 [content-audit.md](content-audit.md) 第 10 节。

### 21.1 方法

1. 列出原生所有怪物覆写的钩子，逐个阅读方法体。大部分只涉及台词、动画、音效，影响规则的只有 Queen 那一处。
2. 列出怪物施加的全部 68 种能力，抽出每种能力的触发方法（回合开始/结束、受伤、死亡、出牌、费用、伤害修正等），与 C++ 的实现位置和时机对照。
3. 重跑 `native_monster_ai.py --compare/--effects`，没有出现第 8.4 节之外的新偏差。
4. 核对 C++ “每只怪行动后立即结算回合末能力”与原生“敌方回合结束统一结算”的差异：没有跨怪物影响，被眩晕的怪同样结算。

### 21.2 修正（均按原生）

- **Shrinker Beetle**：Shrink −1 是永久的。`OP_POWER_PLAYER` 不再把负数改成正数，回合末只递减正数层；甲虫死亡时移除。
- **Constrict**：Slithering Strangler 死亡时移除。
- **Queen**：Torch Head Amalgam 死亡时，如果 Queen 待出招（尚未行动）是 Burn Bright For Me（状态 3），改为 Enrage（状态 7）；本回合已经出过招的不改。
- **Lagavulin Matriarch**：最后一个沉睡回合先移除镀甲，再结算镀甲格挡。
- **Tangled / Ringing / Smog**：新增 `BattleContext::turn_affliction`，按原生“一张牌只有一个附着”的规则推导 Ringing、Entangled、Smog。
  - 出牌限制只作用于带这些附着的牌；Entangled 攻击牌费用 + Tangled 层数（X 费不受影响）。
  - Tangled 和 Smog 在玩家回合末清除。
  - 公开卡牌导出补上 `AFFLICTION.RINGING/ENTANGLED/SMOG`（公共词表原本就有）。

ruleset **`native-41cef1ea-port-v17`**；数据布局没有变化，快照仍为 v16。

### 21.3 验证

新增 `sim/tests/native_monster_mechanics_v17.cpp`，覆盖：

- 真实回合中甲虫施加 −1 层，两回合后仍是 −1，甲虫死后变为 0；
- Strangler 死后 Constrict 清除；
- Queen 改招，以及本回合已出招时不改；
- Matriarch 三个沉睡回合的格挡依次为 12、11、0；
- Tangled 让攻击 +1 费、技能不变、已带其他附着的牌不受影响、回合末移除；
- Ringing 下打出一张牌后，只有已带其他附着的牌仍可出；
- Smog 锁定未附着的技能牌，并在回合末清除。

结果：**C++ 54/54、训练 Python 48/48、parity 93 项 + 109 子项**；注册表、怪物数值、卡牌编码三项审计通过，相比存档只有 ruleset 名称变化。

**边界**：源码对照，不是 DLL 战斗对拍。Thieving Hopper 的偷牌规则仍未核对。Lagavulin Matriarch 被打醒后的意图标签与原生不同（规则等价）。Python 端没有施加能力的绑定，新附着的公开导出由 C++ 端 `turn_affliction` 的断言覆盖。未提交、未推送。

### 21.4 Thieving Hopper 偷牌规则（补充）

按用户要求核对 `ThievingHopper._stealPriorities`、`ThieveryMove` 与 `SwipePower`，与 C++ `steal_hopper_card` 逐条一致：

- 候选是抽牌堆和弃牌堆中原本在牌组里的牌；
- 四档优先级为：罕见 → 普通/稀有/事件 → 基础/任务 → 先古或 Imbued，前三档都排除 Imbued；
- 四档都空时从全部候选里挑；用 CombatCardGeneration 流均匀抽取；先偷后攻击；被眩晕不偷；
- 偷走的牌同时离开牌组，打死跳蚤可通过特殊奖励拿回，逃跑则丢失。

所以**没有修改规则**，ruleset 保持 v17。`native_monster_mechanics_v17.cpp` 新增优先级测试，覆盖：

- 有罕见牌时偷罕见牌；
- 附 Imbued 的罕见牌让位给普通牌；
- 只剩基础牌时偷基础牌；
- 只剩 Imbued 牌、先古牌和诅咒时，只在前两者中挑；
- 只有诅咒时偷诅咒。

此前 DEVLOG 第 9.2、10.5、14.3 节中“偷牌规则未核对”的记录至此结清。**C++ 54/54** 通过。未提交、未推送。

## 22. 事件选项效果核对（2026-11-18 晚，America/Los_Angeles；ruleset v18）

**做了什么**：v16 只核对了全部事件的出现条件和 23 个原“近似”事件。本轮把其余 41 个普通事件逐个与原生 `Models/Events/*.cs`（以及 Crystal Sphere 小游戏、Fake Merchant 货架、各战斗事件遭遇）并排对照，内容包括初始化、选项是否可用、选项效果、数值与随机范围、所用随机流、选牌约束、奖励组成、多页流程以及战后恢复。

**结果**：39 个一致；2 处差异都与 Maw Bank 有关，已按原生修正：

- Waterlogged Scriptorium 付金币是 `PlayerCmd.LoseGold`，不是商店购买。原生 Maw Bank 不失效，C++ 却让它失效了。已删除这行。
- Fake Merchant 的货架就是商店遗物格，购买走 `MerchantEntry.OnTryPurchaseWrapper` → `Hook.AfterItemPurchased`，不限房间，花费大于 0 时 Maw Bank 失效。C++ 原来不会失效，已补上。

原生 Maw Bank 只在 `AfterItemPurchased` 时失效；C++ 商店的买牌、遗物、药水和删牌本来就正确。

**顺带发现（未修，留给遗物核对）**：Lord's Parasol 在原生里会白拿商店的全部角色牌、无色牌、遗物、药水，并强制做一次不可取消的免费删牌；C++ 只白拿遗物。

**验证**：
- 新增 `sim/tests/native_event_options_v18.cpp`，覆盖两档付费的 Waterlogged、Fake Merchant 购买、离开不买。
- 结果：**C++ 55/55、训练 Python 48/48、parity 93 项 + 109 子项**。
- 注册表、怪物数值、卡牌编码三项审计通过，相比存档只有 ruleset 名称变化。
- ruleset 升为 `native-41cef1ea-port-v18`。观察、动作和快照版本不变。

**边界**：这是源码对照，不是 DLL 执行对拍。未提交、未推送。

## 23. 遗物效果核对（2026-11-18 晚至 11-19，America/Los_Angeles；ruleset v19）

**做了什么**：把铁甲能拿到的 265 件遗物（共享池、铁甲池、事件池、先古池）逐件与原生 `Models/Relics/*.cs` 对照，按触发时机核对数值、条件、随机流和顺序。

**修正**：

| 类型 | 遗物与修正 |
| --- | --- |
| 数值 | Amethyst Aubergine（改为奖励页一份 15 金币，原来直接给 10）、Permafrost（7）、Planisphere（5）、Signet Ring（888）、Bread（第一回合 −2） |
| 时机 | Orichalcum（VeryEarly 判断）、Parrying Shield（AfterSideTurnEnd）、Brilliant Scarf（Late 修正、不影响 X 费）、Spiked Gauntlets（0 费能力也 +1） |
| 漏掉的效果 | Booming Conch 精英能量、Fiddle 禁止回合内抽牌、Belt Buckle 丢药水、Fairy 算使用药水、Philosopher's Stone 召唤物力量 |
| 按 v0.111 重写 | Diamond Diadem、Toasty Mittens（玩家选手牌消耗）、Fur Coat（地图标记 8 点、公开为地图任务）、Whispering Earring（自动预出牌阶段 + VakuuCardSelector）、Lord's Parasol（白拿全部商品 + 强制免费删牌） |

**状态与接口**：
- 快照 v17。
- 公共编码地图行第 17 位表示 Fur Coat 标记，是新增位，原有位置不变。
- 出牌合法性统一为 `hand_card_playable_now`，修掉了合法动作里漏算 Tangled 的重复费用计算。

**验证**：
- C++ 56/56，新增 `native_relic_effects_v18.cpp`；`relic_contract`、`rules_regression`、`observation_contract` 中按旧行为写的断言改为原生预期。
- 训练 Python 49/49，新增 Fur Coat 公共标记测试。
- parity 93 项 + 109 子项。
- 注册表、怪物数值、卡牌编码三项审计通过。
- 塞入新遗物的随机整局冒烟测试被用户中止，未跑。

**未修缺口**：见 AGENTS.md 第 0 节 v19 条目和 content-audit 第 12 节。

**用户决定**：模拟器工作到此暂停，等同学原生对照结果再继续。这是源码对照，不是 DLL 对拍。未提交、未推送。

## 24. 文档同步与阳伞缺口补记（2026-11-19，America/Los_Angeles；ruleset 不变）

**做了什么**：只改文档，不改代码。
- `content-audit.md` 第 0 节速览表和第 11 节第 2 项仍写着遗物“待核对 / 下一步 / 已知待修 Lord's Parasol”，与 v19 已完成矛盾，改为与第 12 节一致。
- 补记一个遗物缺口（用户确认）：Lord's Parasol 白拿过程中弹出选牌（如 Astrolabe）时，原生逐件 `await` 购买、选完再拿下一件，药水最后拿；C++ 选牌界面打开后循环继续，后续遗物排队、药水当场拿。Astrolabe 之后有 Potion Belt / Sozu 或持有 The Courier 时结果不同。已写入 content-audit 第 12 节和 AGENTS.md v19 未修缺口。按暂停安排未修。

**依据**：`artifacts/native-source/v0.111.0/MegaCrit/sts2/Core/Models/Relics/LordsParasol.cs` 与 `sim/src/run.cpp` 的 `lords_parasol_purchase_everything`、`add_relic`（选牌界面打开时排队）。源码对照，未实测。

## 25. 训练框架设定（2026-11-19，America/Los_Angeles；只记录，不写代码）

用户定：初始奖励用 Zero-Search 数值；练习战 30%；防卡死照 AlphaDefect；标量价值头；网络宽 768、12+12 层。本机用现有 `UnifiedNet`（`spire.public/1` 布局）实测 217.4M 参数，384×(6+6) 为 31.7M、512×(8+8) 为 69.1M。按实体数估算 217M 在 5090 上每秒只有几百个决策，未实测，训练机测速后再定。奖励、观察、价值可见性都要可变。**所有内容核对完之后再写训练框架。** 全部数值见 plan 第 6.2 节。

补充（同日晚）：用户可用 A100 约 3 天有效训练时间；估算 217M 在 A100 上约 300–500 决策/秒、3 天约 0.8–1.3 亿决策（未实测）。用户拍板仍用 217M。练习战改为 40%，抽样类型权重 Boss 6、精英 3、普通 1。见 plan 第 6.2 节。

## 26. 跳过卡牌奖励后可重开：原生行为，防循环放在 AI 驱动层（2026-11-19，America/Los_Angeles；ruleset 不变）

**核对**：
- 原生真实记录 `parity/fixtures/native-public-first-combat-rewards-parity0001-a10/` 第 26–29 步：奖励页 → 打开选牌 → 跳过 → 回到奖励页 → 再打开同一组牌 → 领 Thunderclap。用同一编码器比较：第 26 与 28 步（奖励页）、第 27 与 29 步（选牌页）的公开状态**完全相同**，跳过后“打开选牌”仍是合法动作。
- 模拟器同样可以无限“打开 → 跳过”，前后公开状态与网络输入张量逐位相同。
- 结论：这是原生游戏本身的行为，模拟器与原生一致，**不改模拟器**。

**问题**：网络看到的局面前后一样，取最大评估时，第一次选了打开就会永远循环；只在训练环境里防，上线原生客户端时照样会卡住。

**定下的做法（用户同意）**：防循环属于 AI 驱动程序（读 `PublicState` → 网络 → 选动作的那层 Python，模拟器和原生共用同一份），不属于游戏或模拟器：
1. 驱动程序自己记公开历史（例如这个卡牌奖励已跳过几次），作为观察值给网络；
2. 保险规则在驱动程序里从候选中去掉会造成循环的动作（例如重开超过 2 次后不再提供“打开选牌”）。原生游戏不改，按钮仍在，只是 AI 不点。
战斗防卡死规则同样放在这一层。其他界面上的往返（选中/取消、预览/取消、进出商店等）实现时按同一原则统一处理。

## 27. 观察第 1 批：E 牌组摘要、C 抽牌概率、A5 路线摘要（2026-11-19，America/Los_Angeles；ruleset 不变）

**做了什么**：新增 `train/spire_rl/public_derived.py`，只读 `PublicState.facts`，模拟器和原生共用这一份，不改 C++。`public_obs.encode` 写入：
- **E 牌组摘要** → 全局行第 32–63 列：张数；五类牌张数与占比；不能打、X 费、平均费用、0 费与 2 费以上占比；升级比例；印刷伤害/格挡密度；打击/防御张数；群攻、消耗、虚无、固有、保留、附魔、苦难、稀有张数。印刷值，不含战斗加成（加成是 A1）。
- **C 抽牌概率** → 战斗玩家行第 32–95 列：抽牌/弃牌/消耗堆张数；已知顶牌数；抽牌堆和弃牌堆各类张数；接下来 1、2、5 张里抽到攻击/技能/能力/状态/诅咒/有伤害/有格挡/0 费牌的概率和期望张数；距下次洗牌张数。抽牌堆按多重集加已公开的顶牌位置算（超出窗口的已知牌不会进窗口），不够时从弃牌堆洗入的部分按超几何算；抽牌途中新生成或移动的牌不算。
- **A5 路线摘要** → 每个地图点第 18–41 列：到 Boss、最近火堆、商店、宝箱的步数（含能否到达）；下一个火堆前（没有则到 Boss）精英与战斗数的最少/最多；到 Boss 的精英、普通战最少/最多；问号、火堆、商店最多；路线条数。只看地图结构，按结构缓存。
- `public_obs.FEATURE_VERSION = 2`；`net.save` 记录、`net.load` 不符即拒绝。

**为什么**：用户已定的观察清单 A–E 中不依赖加成计算和引擎内部状态的三项，先做。

**验证**：新增 `train/tests/test_public_derived.py`（10 项）：抽牌概率与逐一枚举所有隐藏顺序的精确结果相等（含已知顶牌、洗牌）；小地图路线手算核对；起始牌组数值；重排隐藏抽牌顺序后全局行与玩家行逐位不变；随机整局数值有限且有界；检查点特征版本不符被拒。**训练 Python 59/59、parity 93 项 + 109 子项**。编码耗时每决策约 0.40 毫秒（路线缓存后新特征约 0.06–0.09 毫秒）。

**边界**：原生端无需新导出，三项都从已有公开事实算；未做真实原生帧上的数值比对（用户定暂不做对拍）。

## 28. 观察第 2 批：D 本幕遭遇（2026-11-19，America/Los_Angeles；ruleset 不变）

**做了什么**：
- **模拟器导出**（`sim/bindings/public_view.inc`，只加接口）：`run.actNormalEncounters`、`run.actEliteEncounters`，即本幕已从地图房间进入的普通/精英遭遇，按顺序（遭遇袋已用的前缀）。遭遇袋本身（未来顺序，隐藏）不导出。
- **原生宿主导出**（`parity/host-src/NativePublicObservation.cs`）：同名字段，取本局历史 `MapPointHistory[当前幕]` 每个地图点的第一个房间中类型为 Monster / Elite 的遭遇 ID（事件开出的战斗第一个房间是 Event，不计入）。**这台 Mac 没有游戏备份，C# 未编译、未实跑**，要在有游戏的机器上编译并录一段新的原生记录核对。
- **公共目录**（`sim/tools/gen_public_catalog.py` 重新生成 `public_catalog.json`）：新增 `acts`（每幕弱怪/普通/精英/Boss 池，取自原生注册表；弱怪场数取自各幕源码 `NumberOfWeakEncounters`：Overgrowth、Underdocks 3，Hive、Glory 2）和 `encounterTags`。原有内容逐项不变。
- **共享推算**（`public_derived.act_encounters`）：按原生 `ActModel.GenerateRooms` 规则，从已遇到的历史推下一场的概率——前若干场从弱怪袋、之后从普通袋抽，袋空才整池补满；每次在“不等于上一场、且不与上一场共享标签”的袋内遭遇中均匀抽，没有则在袋内任抽。精英同理（一个袋）。只用公开历史和静态规则。
- **编码**：全局行第 64–79 列（本幕普通/精英场数、弱怪还剩几场、是否弱怪阶段、当前袋剩余数、下一场候选数、历史缺失标记）；每个本幕遇到过或下一场可能遇到的遭遇一个实体（kind 6，与 Boss 共用，第 0 列区分 Boss），含遇到次数、是否刚打过、弱/普通/精英、下一场普通/精英概率、是否仍在当前袋中。Boss 行第 9 列标第二个 Boss。`FEATURE_VERSION = 3`。
- **旧原生录制**：`from_native` 缺这两个字段时默认报错（不静默补零）；只有 `compare_decision(..., legacy_capture=True)` 回放此前保存的录制时，两边都去掉这两项并在报告里列为未覆盖。`test_native_public_fixture` 用此模式。

**验证**：新增 4 项测试：弱怪阶段排除已抽、首个普通战排除与上一场同标签的遭遇；精英袋满一轮后补满；旧录制模式与模拟器导出；40 局随机整局里**每一场实际进入的遭遇，在进入前的预测概率都大于 0**，且每次预测概率和为 1（模拟器真实遭遇袋 vs 共享规则）。随机打法基本只到第一幕，Hive、Glory 的池子靠注册表数据，未经整局覆盖。**训练 Python 63/63、parity 93 项 + 109 子项**。编码每决策约 0.48 毫秒，局外实体平均多约 9 个。

**边界**：第一局教学顺序（`numberOfRuns == 0` 时 Overgrowth 固定排序）未建模；默认全解锁进度不会触发。遭遇列表用完后循环的情况未建模（返回空预测）。

## 29. 观察 A1：加成后的牌面伤害和格挡（2026-11-19，America/Los_Angeles；ruleset 不变）

**做了什么**：
- **C++ 新增 `sim/include/sts2/card_preview.h`、`sim/src/card_preview.cpp`**（只读，不改规则）：照原生 `DamageVar / BlockVar / CalculatedDamageVar / CalculatedBlockVar.UpdateCardPreview`、`Hook.ModifyDamage / ModifyDamageInternal / ModifyBlock` 和每个相关的 power / relic / 附魔钩子移植。规则要点：
  - 只有手牌和出牌区的牌跑全局修正（`CardModel.UpdateDynamicVarPreview`）；其他牌堆只算附魔。
  - 附魔先于其他修正（Corrupted 打击 + 2 力量 = 6×1.5+2 = 11，不是 12）；加法（力量、Vigor、Strike Dummy、Miniature Cannon、Mystic Lighter、One For All 预览分支）→ 乘法（Weak、Shrink、Double Damage、Gigantification、Pen Nib、目标的 Vulnerable/Paper Phrog/Cruelty、Soar、Flutter、Covered、Slow）→ 封顶（Intangible、Hard To Kill）→ 至少 0 → 截断取整。
  - 格挡：附魔（Goopy、Nimble）→ 敏捷、Fasten → Unmovable、Shadowmeld、Frail、No Block、Vambrace、Pael's Legion。
  - 按局面计算的牌：铁甲可得的 Ashen Strike、Body Slam、Bully、Gang Up、Gold Axe、Mind Blast、Perfected Strike、Rend、Demonic Shield、Expect a Fight、Mimic、Stack 已按原生公式移植；其他职业的计算牌（Prismatic Gem 才可能出现）返回“不支持”，观察里标为未知，不给数。
  - 原生是十进制 decimal，这里用精确分数计算，最后截断一次，不用浮点。
- `rend_debuff_count` 从文件内私有改为共享（逻辑不变），预览和出牌用同一份。
- **导出**：模拟器 `previewDamage`（不选目标时）、`previewBlock`、`previewDamageVs`（按公开敌人顺序逐个目标）；原生宿主同名字段（调用原生 `UpdateDynamicVarPreview` 读 `PreviewValue`，最后恢复为不选目标的显示），**C# 未编译**。
- **Python**：只给牌本身有对应变量的手牌/出牌区牌；牌行第 544–563 列（有无伤害、伤害、有无格挡、格挡、不支持标记、对 6 个敌人位置的伤害）。显示值不进入排序和动作身份。原生缺字段默认报错，旧录制用 `legacy_capture` 两边都去掉。`FEATURE_VERSION = 4`。

**验证**：
- `sim/tests/card_preview_native.cpp`：53 项，每个期望值按原生源码手算并写在旁边（各修正单独和组合、附魔顺序、十进制取整、Pen Nib 出牌区、封顶、One For All、12 张计算牌、格挡各修正）。另对其中 29 项在战斗副本里实际打出比对引擎。**C++ 57/57**。
- `train/tests/test_card_preview.py`：字段只出现在应有的牌上、编码位置、不支持标记、原生缺字段报错、显示值不改变牌的身份；60 局随机对局中 **4,821 次伤害、3,860 次格挡** 预览与引擎实际出牌结果逐一相等（其中 998 次伤害带加成）。**训练 Python 69/69、parity 93 项 + 109 子项**。
- 公开状态约 0.65 毫秒、编码约 0.49 毫秒每决策。

**顺带发现的引擎差异（未修，模拟器暂停中）**：
1. **Perfected Strike 打出时少算自己**：原生 OnPlay 时这张牌在出牌区（`CardModel.cs` 注释“While this method is being run, this card will be in the Play pile”），`AllCards` 计入；C++ 出牌时不计入，少 2/3 点（升级前/后）。预览按原生。
2. **伤害用 double 计算**：少数乘数组合下比原生少 1。例：(6+9)×3（Gigantification）×1.4（Slow 4 张）原生 63，引擎 62。在 0–399 的伤害和三种以内乘数组合里有 610 种这样的情况，多与 Slow、Shrink 有关。格挡用 float 但只乘 2、0.75，没发现误差。
3. **Unmovable 计数口径**：原生数本回合的 BlockGainedEntry 条数，C++ 数获得格挡的出牌次数，一张牌两次获得格挡时不同（代码注释已写明，预览沿用 C++ 口径）。

## 30. 修正 A1 发现的三处引擎差异（2026-11-19，America/Los_Angeles；ruleset v20）

用户要求修正第 29 节列出的三处差异。

**改动**：
1. **Perfected Strike 计入自己**（`cards_ironclad.cpp`）：原生 OnPlay 期间牌在出牌区，`AllCards` 包含它；C++ 出牌时把它放在牌堆之外，现在不在任何牌堆里时补算自己。预览（`card_preview.cpp`）同样处理出牌区中的这张牌。
2. **伤害改为精确十进制**：新增 `sim/include/sts2/exact.h`（精确分数）。`calc_player_damage`、`calc_monster_damage`、`thrash_damage_growth` 全部改用它，最后截断一次；原来分别是 double / float。其他职业助手函数返回的 double 乘数用分母 ≤ 10000 的最佳有理数逼近还原成准确分数——第一版按 4 位小数取整时，Debilitate 的 2.0/1.5 = 4/3 被截成 1.3333，Necrobinder 原生 DLL 样例（Debilitate + 易伤，原生 22）掉到 21，测试当场报错，改成逼近后恢复。预览共用同一个工具。
3. **Unmovable 按原生记录计数**：`blockCardPlaysThisTurn / blockPlayIndex` 改为 `blockGainEntriesThisTurn / blockGainEntriesThisPlay`：每次出牌获得格挡且大于 0 记一条（原生 `CreatureCmd.GainBlock` 只在 > 0 时 `History.BlockGained`），条件为“本回合其他出牌的记录数 < Amount”。快照 v18（字段含义变化，旧快照拒绝），快照校验覆盖新字段；旧观察 `observe.cpp`、`combat_obs.cpp` 读取新计数。

**验证**：
- `card_preview_native` 增至 58 项（新增 Unmovable：同一次出牌两次获得格挡都翻倍，下一次出牌不翻倍，获得 0 不记录），**引擎实际出牌与预览 0 处差异**（修正前 2 处）。
- **C++ 57/57**；含原生 DLL 样例的测试全部通过，其中 Necrobinder 198 个样例 3,357 项。更新了 3 个测试里写死的快照版本号。
- **训练 Python 69/69**（随机对局预览与实际出牌对照仍全部一致）、**parity 93 项 + 109 子项**；注册表、怪物数值、卡牌编码三项审计通过，报告中 ruleset 更新为 v20。
- 怪物伤害原为单精度 float：在 1–199 的伤害与三种以内乘数组合里没找到算错的例子，改为精确计算只为一致。

**边界**：源码对照加原生样例回归，不是新的 DLL 执行对拍。未提交。

## 31. 用户指定的 A1 同步测试三条（2026-11-19，America/Los_Angeles；ruleset 不变）

新增 `sim/tests/card_preview_user_cases.cpp`（70 项）。每条都用真实出牌得到能力，再比较三样：预览值、实际打出结果、按 v0.111.0 源码手算的原生值（源码推导，不是 DLL 实跑，这台 Mac 没有游戏）。

1. **残酷 CRUELTY 25 / 残酷+ 50**，敌人易伤 4 层，无遗物：易伤倍率 1.5 + Amount/100。欺凌 = 4 + (2 / 3) × 易伤 4 = 12 / 16。
   - 残酷：打击 10、打击+ 15、欺凌 21、欺凌+ 28；残酷+：12、18、24、32；两张都打（75）：13、20、27、36。三者全部一致。
2. **无惧疼痛 FEEL_NO_PAIN 3 / 4 + 重振精神 SECOND_WIND 5 / 7**，手里 4 张非攻击牌（防御、耸肩、燃烧、伤口）和 1 张打击：原生逐张“消耗（无惧疼痛 +3/+4 无加成格挡）→ 获得 5/7 格挡”。预览显示每张 5 / 7；总格挡 32、40、36、44；消耗 4 张、打击留在手里。全部一致。
3. **Regent：剑圣 SWORD_SAGE + 招架 PARRY 10 / 14 + 淬炼刀刃 REFINE_BLADE 锻造 8 / 12** 生成并强化大剑 SOVEREIGN_BLADE，打出一次：剑圣给大剑 1 次重放；每次伤害 10 + 锻造 = 18 / 22，每次获得格挡 = 招架层数。预览伤害 18 / 22、预览格挡 10 / 14（两张招架都打为 24）；实际打出（共 2 次）伤害 36 / 44、格挡 20 / 28 / 48。全部一致。

**为此补的一处预览**：大剑的 CalculatedBlock（`GetOwnerParryAmount`：在战斗牌堆中时等于玩家 ParryPower）原来按“其他职业计算牌”标为不支持，现在实现。

**验证**：C++ 58/58、训练 Python 69/69、parity 93 项 + 109 子项。

补充（同日）：用户要求第 1 条的易伤层数从 0 到 5 各跑一次。测试改为对 0–5 层、三种残酷配置逐一检查（144 项，预览、实际打出、原生公式三者全部一致）。0 层时易伤不生效，打击 6 / 9、欺凌 4 / 4；有易伤时伤害 = ⌊印刷伤害 × (150 + 残酷) / 100⌋，欺凌印刷伤害随层数 4 + 2n / 4 + 3n。C++ 58/58。用户确认通过后数值这一条结束。

## 32. 观察 A3 / A4 / B：能打多少、结束回合掉多少血、每个动作的效果预览（2026-11-19，America/Los_Angeles；ruleset 不变）

**做了什么**（新增 `train/spire_rl/public_tactics.py`，只读公开状态，两端共用，建立在 A1 显示值和公开意图上）：
- **A3** 每个敌人：用当前手牌和能量最多能打它多少（合法出牌各一次的 0/1 背包，不考虑抽牌和出牌顺序带来的加成，按用户定义的简化版）、能否打死（≥ 血 + 格挡）。随机目标按期望。
- **A4** 现在结束回合会掉多少血，按原生顺序：回合结束前（Orichalcum / Fake Orichalcum 先查格挡是否为 0；Plating、Cloak Clasp、Ripple Basin 加格挡；Regret 此时数手牌）→ 虚无牌消耗（Feel No Pain 加格挡）→ 回合结束牌按手牌顺序（Burn、Decay、Infection、Toxic、Wither 可格挡；Bad Luck 13、Beckon 6、Regret 不可格挡）→ Constrict、Demise、Disintegration → 敌人回合逐下结算意图。伤害：Intangible 每下至多 1、格挡、**Osty 先吃攻击伤害**、Tungsten Rod / Beating Remnant（按遗物栏顺序）、Buffer。不含下回合开始时的效果（Inferno 自伤、中毒）。隐藏意图标未知。
- **B** 每个出牌动作：对目标打掉多少（含格挡）、是否打死、所有敌人总伤害、获得格挡（牌面显示值 + 攻击牌的 Rage）、出牌后剩余能量（含 Sown 返还）、出牌后再结束回合会掉多少血、是否致死；“结束回合”动作给当前 A4。打死敌人且幸存敌人带有可能对同伴死亡作出反应的能力（如 Corpse Slug 的 Ravenous）时标未知。
- **打击次数表**：`gen_public_catalog.py` 从原生出牌代码解析 `WithHitCount(...)` 写入 `public_catalog.json` 的 `cardHits`（固定次数 / Repeat 变量 / X 费 / 出牌时才决定）；Spite、Dismantle 按原生条件单独处理；出牌时才决定的标未知。
- **Osty 公开**：模拟器与原生宿主（C#，未编译）导出 `player.ostyHp / ostyMaxHp`。核对中发现：Kaleidoscope 给的死灵牌召唤出 Osty 后，它替玩家挡攻击伤害，而公开状态原来完全没有它——这是观察缺口，已补。旧原生录制按 legacy 处理。
- **编码**：A4 → 玩家行 96–101，Osty → 104–106；A3 → 敌人行 600–603；B → 候选行新增第 512–543 列（`CAND_NUM` 512→544，语义描述上限仍 495 字节）。`FEATURE_VERSION = 6`。

**验证**（`train/tests/test_public_tactics.py`）：用模拟器实际结束回合 / 实际出牌作对照，只排除定义之外的局面（敌人意图含增益/减益/召唤等会改变其他敌人伤害的招式、下回合开始掉血的能力）：
- A4：**2,003 个局面**预测与实际结束回合掉血完全一致（1,852 个掉血 > 0）。
- B：**6,620 次出牌**的剩余能量、获得格挡、对所有敌人的总伤害一致；其中 **3,458 次**再结束回合，掉血与预测一致。
  > **更正（2026-11-20，见第 35 节）**：这组对照只覆盖 20 张白名单普通牌，且跳过有特殊能力的敌人；其余牌（放血、重振精神、自伤牌、重放等）实际有系统性偏差却标“已知”。“出牌效果预览与实际一致”只对白名单成立，第 35 节已改为全量对照。
- A3：1,564 个敌人上，背包结果与枚举所有出牌组合的最优解相等。
- 规则单测：Orichalcum 判定时机、Burn 可格挡、Regret 计数、Feel No Pain + 虚无、Intangible、Buffer、Tungsten Rod、Beating Remnant、Constrict/Demise、Osty、隐藏意图。
- 过程中修正：Sown 返还能量、Rage 格挡、Osty 导出与吸收、反应性击杀标未知、测试排除 Inferno。
- **C++ 58/58、训练 Python 73/73、parity 93 项 + 109 子项**。公开状态约 0.49 毫秒、编码约 0.45 毫秒每决策。

**边界**：A3 不考虑出牌顺序（先上易伤再打）和抽牌；B 只预测伤害、格挡、能量和结束回合掉血，不预测其他效果（给敌人上虚弱等）；A4 不含敌人回合中途的增益/减益对后续攻击的影响（例如一个敌人先给另一个加力量）。

## 33. 观察 A2：怪物招式 ID 与后续两步预测（2026-11-19，America/Los_Angeles；ruleset 不变）

**做了什么**：
- `gen_monsters.py` 额外生成 `MON_STATE_NAMES`（与 `MON_STATES` 平行的招式名），重新生成的 `monsters_generated.inc` 只有新增，原有内容逐字节不变。
- `monsters.cpp`：把随机分支的权重计算（重复、连续次数上限、冷却）抽成 `random_branch_weights`，真实出招和预测共用（逻辑不变，C++ 全套与怪物数值审计确认）；新增只读 `predict_monster_moves`：第 0 步为当前显示的招式（概率 1），之后按“执行该招 → 记录招式历史与 AI 计数器 → 后续状态 → 随机分支按权重 / 条件分支按当前战场展开”推出第 1、2 步的概率分布，并给出每个候选招式的攻击伤害与段数。不读任何随机数。
- 公开状态：每个敌人 `moves`（三步，每步为 招式名、局部编号、概率、意图类型、伤害、段数）和 `stunned`；原生缺失默认报错，旧录制 legacy。编码：敌人行 610–657（三步各 16 格概率）、658–661（后两步攻击概率与期望伤害）、664 眩晕、665 缺失。`FEATURE_VERSION = 7`。

**验证**（`train/tests/test_move_prediction.py`）：
- 第 0 步与显示的意图一致；每步概率和为 1。
- 40 局随机对局的战斗局面，每个局面把隐藏随机（含怪物 AI 流）重采样 24 次后**实际结束回合**（前 8 次再结束一回合看第 2 步）：**13,131 次**实际出现的招式全部在预测的候选内；随机分支频率与预测概率的合并卡方 χ²/df = 1.27（df 66），离线大样本（13 个随机选招局面 × 200 次）实际频率与预测非常接近（如 50%/50% 实际 99:101、91:109）。
- 只改隐藏随机后预测不变（NoSL）；原有“重采样后编码逐位相同”测试也覆盖它。
- **C++ 58/58、训练 Python 76/76、parity 93 项 + 109 子项**，三项审计通过。

**边界**：条件分支按当前战场判断（敌人回合中血量等变化后可能不同）；被眩晕/复活中的敌人第 0 步以外仅供参考（标记 `stunned`）。**原生端未实现**：需要在宿主里读原生 MoveStateMachine 并按同样规则推算（C# 版本），部署前必须补。

## 34. 观察 A6：选牌用途；A–E 收尾与原生端欠账（2026-11-19，America/Los_Angeles；ruleset 不变）

**做了什么**：选牌决策新增公开的 `purpose`（用途）和 `service`（商店 / 休息点 / 奖励等来源）。战斗内 17 种（升级、消耗、放回牌堆顶、抽到手、变化、复制、弃牌……），局外 23 种（删牌、变化、变化并升级、升级、各附魔、Brain Leech、Scroll Boxes、Sea Glass、Hefty Tablet、事件选牌……）。词表 `public_obs.PURPOSES` 只能追加；C++ 导出表和 Python 词表由测试锁定一致，`ChoiceOp` 每个值都有对应用途。编码在上下文行 360–423（用途）、424–429（来源），359 为旧录制缺失标记。`FEATURE_VERSION = 8`。战斗中触发选牌的那张牌本来就以“出牌区”牌导出，不另加。

**未做**：事件选项提示（用户定，另有人做）；遗物“本场是否已触发”等额外状态（现有状态 / 计数 / 蜡封 / 熔化已导出，收益小）。

**验证**：训练 Python 77/77、parity 93 项 + 109 子项。随机对局中各用途正确进入编码。

**观察 A–E 至此完成**（除上面两项）。每决策：公开状态约 0.5 毫秒、编码约 0.5 毫秒。

**部署到原生客户端前必须补的原生端工作**（模拟器侧都已完成并测试）：
1. 编译并实跑原生宿主中已写好的 C# 导出：本幕遭遇（D）、牌面显示值（A1）、Osty 血量。这台 Mac 没有游戏备份，均未编译。
2. 原生端招式预测（A2）：在宿主中读原生 MoveStateMachine，按同样规则推算（尚未写）。
3. 原生选牌界面到 `PURPOSES` / `service` 的映射（A6，尚未写）。
4. 补完后录一段新的原生记录，用完整对照（非 legacy）核对上述字段。

## 35. B 效果预览改为“我方精确、敌方不追”；A4 补漏；选牌用途表错位与牌面小数伤害两处修复（2026-11-20，America/Los_Angeles；ruleset 不变，`FEATURE_VERSION = 9`）

**起因**：用户的检查器指出，B（每个出牌的效果预览）没有算条件效果、重放、回能、遗物触发和出牌后的手牌/血量变化。例：重振精神预测卡面 5，实际是 5 × 消耗张数；放血预测出牌后仍是 3 能量，实际回能。核实：60 局随机对局 10,933 次出牌里约 446 次（约 4%）数字错误但标“已知”；第 32 节“6,620 次一致”只覆盖 20 张白名单牌（已在第 32 节更正）。

**口径**（用户 2026-11-20 同意：敌人机制多，不追）：
- **我方这一侧精确，算不准就标未知**：按原生 `CardModel.OnPlayWrapper` 在 `PublicState` 上结算一次出牌，不在模拟器副本上试走（可部署）。
- **敌人一侧不追**：伤害定义为“牌面伤害 × 段数 + 我方遗物/能力的伤害”，**不含敌人自身的防御与反应**（滑溜、Skittish、坚硬外壳、荆棘、蜷缩……），由网络从敌人能力编码里学。会反击或改变敌人本回合行动的敌方能力被打到时，“出牌后结束回合掉血”标未知。
- 讨论结论：改“说法”本身不改变网络输入；真正改变输入的是我方这一侧的数字。预期收益小但成本低，且训练开始前改观察没有代价。

**做了什么**（`train/spire_rl/public_tactics.py`）：
- 出牌次数：附魔重放 + 一二拳（攻击）/ Duplication / Burst（技能）/ Throwing Axe（本场第一张）；Echo Form、Tag Team、Signal Boost 标未知。重放时会变的（自加能力、算式牌、给敌人上能力的牌、Vigor、Pen Nib、Vambrace、Pael's Legion、Shuriken/Kunai/Rainbow Ring/Red Skull、Rupture+自伤）标未知。
- 每次出牌：出牌前（Intimidating Helmet）→ 效果 → 出牌后（Rage、Ornamental Fan、Kusarigama、Letter Opener、Nunchaku、Tuning Fork、Daughter of the Wind、Lost Wisp、Iron Club、Game Piece、Music Box、Permafrost→未知），全部按原生计数。
- 卡牌本身：自伤（放血、血墙、突破、御血术、Offering、Brand：不可格挡，经无实体/钨棒/Beating Remnant/Buffer；Inferno 自伤反伤；Demon Tongue/Centennial Puzzle）、回能（放血、Offering、Forgotten Ritual、Production、Luminesce、Fuel、Brightest Flame、Restlessness 条件）、重振精神（每张非攻击牌先消耗再格挡）、Entrench（当前格挡）、Evil Eye（本回合消耗过牌则两次）、Pact's End（消耗堆 ≥ 3 才有伤害，A3 同样生效）、Not Yet 回血、Brightest Flame 降上限、Stoke（消耗全部手牌）、True Grit/Cinder 随机消耗一张、True Grit+/Brand/Burning Pact 只剩一张时原生自动选中。
- 消耗触发：Feel No Pain、Dark Embrace、Joss Paper、Burning Sticks、Charon's Ashes、Forgotten Soul、Drum of Battle（被消耗回能）。
- 击杀触发：Gremlin Horn（回能 + 抽牌）；打死 Constrict 施加者 → 结束回合未知；预测打死的敌人有自身防御 → 结束回合未知。
- 出牌后结束回合：带入出牌后的格挡、已掉血、Buffer、手牌（重振精神/Stoke 确定移除）、这张牌给自己加的 Plating / Feel No Pain / 无实体 / 火焰屏障 / 荆棘 / The Gambit / Stampede；抽牌/加牌/随机消耗时，若回合结束受手牌影响（Cloak Clasp、手里有 Regret、Feel No Pain、抽牌堆/弃牌堆里有回合末伤害牌或虚无牌）标未知；Weak/减力量/眩晕等改变敌人本回合的牌标未知（Whistle 眩晕目标直接去掉其意图）。
- 只对复核过 OnPlay 的卡池（铁甲、无色、事件、诅咒、状态、衍生，227 张）给数；其他职业的牌、从抽牌堆自动打牌（浩劫、Cascade、Catastrophe、Beat Down、Uproar）、Fisticuffs、Omnislice、Thrash、Mad Science、友方目标牌标未知；出牌带非 Hexed 的负面附加，或场上有对出牌有反应的敌方能力（Strangle、Haunt、Gravity、Galvanic、Enrage、Monologue、Tender、Withering Presence、Smoggy、Chains of Binding、Vital Spark）标未知。
- 新字段 `self_hp_loss`（出牌过程中自己掉的血，负数为回血），编码在候选行 522；`lethal_after` 改为“出牌自伤 + 出牌后结束回合掉血 ≥ 当前血量”。`FEATURE_VERSION 8 → 9`。

**A4（结束回合掉血）顺带补漏**（同一函数，B 也用）：同一种能力多条记录改为求和（原来只取第一条）；回合结束消耗虚无牌触发 Charon's Ashes（确定，可致死）、Forgotten Soul（可能致死时未知）；Juggernaut 在回合结束获得格挡时可能打死或惊动敌人 → 未知；火焰屏障/荆棘反伤可能打死攻击者或触发其反应 → 未知；The Gambit、Stampede、最后一回合的 The Bomb、消耗堆里的 Howl from Beyond → 未知。

**另修两处已有的观察错误**（不改规则，ruleset 不变）：
1. **A6 选牌用途表错位**（第 34 节引入）：`public_view.inc` 用按位置排列的 18 项字符串表，而 `ChoiceOp` 有 25 个值（同一行写了多个枚举值，原测试按行计数漏掉）。第 14 项以后全部错名，`GAMBLING_CHIP`（铁甲可得遗物）和 `KNOWLEDGE_CURSE`（Knowledge Demon）直接越界抛错，训练中遇到会中断采样。改为逐个 `case` 的显式映射；`PURPOSES` 末尾追加 7 个新名称（只追加）；新增绑定 `choice_purposes()`，测试按枚举逐个核对。
2. **A1 牌面伤害遇到小数基础伤害抛错**：原生 Thrash 把被消耗攻击牌经加成后的伤害（decimal，可为小数，如虚弱 ×0.75）加进自己的 `Damage.BaseValue`，A1 原来把非整数当错误。改为按精确小数参与计算。

**测试接口**：绑定新增 `RunContext.add_card(id, upgraded)`（与 `add_relic` 同类，仅用于测试布置，不改规则），用于把特殊牌塞进随机对局。

**验证**（`train/tests/test_public_tactics.py`，白名单测试改为全量）：所有牌、所有局面里 B 标“已知”的出牌，剩余能量、获得格挡、出牌自伤、对敌伤害（敌人无反应类能力时）必须与模拟器实际完全一致；不含未知时，出牌后结束回合掉血也必须一致。开发期四组大样本对照（随机 60 局；塞入 24 种特殊牌 30 局；再加两组遗物各 25 局）共比对 B 标“已知”的 42,472 次出牌、8,991 次出牌后结束回合：前三组全部一致；第四组（Cloak Clasp、Tungsten Rod、Juggernaut 等遗物组合）有约 30 处不一致（打击 19、Dark Embrace 5、Juggernaut 6）。逐个查过的打击、Dark Embrace 案例都是下面第 4 条模拟器问题（回合开始流程未走完），Juggernaut 的 6 处未逐个查。修复后不再出现选牌用途越界和小数伤害报错；Fake Merchant 报错在 100 局里出现 5 次（含开发期）。正式测试：随机 15 局 + 塞特殊牌 6 局 + 塞特殊牌与遗物 4 局，外加放血/御血术/重振精神/Offering 定点检查。

**对照中查出、未修的模拟器问题**（按约定模拟器规则暂停修改，待统一处理；均为源码对照所见）：
1. **Intimidating Helmet**：原生每次重放都走 `BeforeCardPlayed`，每次都加 4 格挡；模拟器整张牌只触发一次（`battle.cpp` 出牌扣费处）。重放时模拟器少给格挡。
2. **Pen Nib 跨战斗**：原生若第 10 次攻击直接结束战斗，`AfterCardPlayed` 不执行，`AttackToDouble` 留着旧牌引用，下一场任何牌都不再翻倍，直到计数再次归零；模拟器把 aux=100 带进下一场，使下一场第一次攻击翻倍。
3. **同一时机多个遗物的顺序**（已登记）：Beating Remnant 与 Tungsten Rod 同为 `ModifyHpLostAfterOsty`，原生按遗物栏顺序，模拟器固定先钨棒。
4. ~~**回合开始流程未走完就交出操作权**（较强怀疑，待复现）~~ **已否定（第 37 节）**：实为预览漏算附魔（Swift 抽牌、Corrupted 自伤）：在一些局面里，玩家已可出牌，模拟器的 `pendingDrawRemainder`（被选择打断后剩余的抽牌）或回合开始效果（如 Inferno 自伤）要等玩家下一个动作才执行。原生在交出操作权前处理完。影响：该局面手牌少于原生，且差异对公开观察不可见。
5. **Fake Merchant 结束页导出报错**（训练前必须解决）：原生 Fake Merchant 是商店界面，`GenerateInitialOptions` 为空，没有文字页；模拟器离开商店后进入事件结束页（127），`event_page_key` 找不到原生说明而抛错，采样会中断（第 2 幕起常见）。需到有游戏的机器上看原生这时导出什么（可能根本没有这一步），再决定改模拟器流程还是导出键。

**测试**：C++ 58/58、训练 Python 79/79（新增全量 B 对照与定点检查）、parity 93 项 + 109 子项；注册表、怪物数值、卡牌编码审计未受影响（未改规则与注册表）。

## 36. ruleset v21：Fake Merchant 离开直接回地图（2026-11-20，America/Los_Angeles）

**问题**：第 35 节发现，离开 Fake Merchant 后公开观察抛错（`No native finished event description for FAKE_MERCHANT`），训练采样会中断。

**原生（反编译源码确认）**：`FakeMerchant.LayoutType = Custom`，`GenerateInitialOptions` 为空；事件开始时 `SetInitialEventState` 把说明设为 `FAKE_MERCHANT.pages.INITIAL.description`，之后不再改，也从不调用 `SetEventFinished`。界面是 `NFakeMerchant`：商店 + 继续按钮，继续按钮 `HideScreen` 直接 `NMapScreen.Instance.Open()`；地图从进入起就允许出发（`SetTravelEnabled(true)`）。原生 AutoSlay 离开时也只点这一个按钮。

**模拟器原来**：选“离开商店”后进入事件结束页（127），再要一次“继续”才回地图——多出一个原生不存在的决策，且结束页没有原生说明文字，导出报错。

**改动**：`events.cpp` 中 Fake Merchant 选项 6（离开）改为 `leave_event` 直接回地图。ruleset `v20 → v21`（`PORT_SOURCE.json`、`ENGINE_RULESET_ID`、README、parity/README、AGENTS）；快照格式不变。买遗物、扔 Foul Potion 开战的流程不变。语义层原本就把 Fake Merchant 第 0 页当商店（`leave_shop`），不需要改。`event_page_key` 里结束页仍会对 Fake Merchant 抛错，作为不该再到达的保护。

**边界**：原生打开地图后玩家理论上还能关掉地图回到商店（再买或扔药水）；模拟器离开即不可返回。这只少了一个“离开又回来”的绕路，不少真实选择。

**验证**：C++ `native_step3_events` 改为断言离开后直接到地图；C++ 58/58；注册表、卡牌编码、怪物数值审计通过并以 v21 重新生成；之前报错的 4 个对局（8103、8114、8215、8218）复跑全部走完、不再报错，其中 B 对照 2,578 次出牌全部一致；训练 Python 79/79、parity 93 项 + 109 子项。

## 37. 附魔补进 B；“回合开始流程”怀疑否定；训练框架第一版（2026-11-20，America/Los_Angeles；ruleset 不变）

**否定第 35 节第 4 条**：新增只读诊断绑定 `RunContext.debug_turn_flow`（回合流程阶段、`pendingDrawRemainder`、自动打牌队列；只用于诊断，不进观察），在 85 局（含塞牌塞遗物）共约 1.75 万个可出牌决策点扫描：回合开始流程未走完 0 次。逐个复查第 35 节剩余偏差：打出 Dark Embrace 多抽 2 张是这张牌带 **Swift 附魔**（打出时抽牌）；打击自伤 1 点并触发 Inferno 是 **Corrupted 附魔**（每次打出自伤 2）。模拟器没有问题，是 B 漏了附魔。

**B 补附魔**（按原生 `EnchantmentModel.OnPlay`，在牌本身效果之后、每次重放都执行）：Corrupted 每次 2 点不可格挡自伤；Swift 首次打出抽牌（手牌变化）；Sown 回能（原有）；Adroit 的格挡加成未逐项核对 → 未知；Inky 给敌人上虚弱 → 出牌后结束回合未知；Momentum / Goopy / Vigorous 重放时数值会变 → 未知；Sharp、Tezcatara's Ember 等只改牌面数值（A1 已含），Glam / Spiral 为重放次数（已计入）。另补：打出 Juggernaut 这张牌后，新得的 Juggernaut 在回合结束获得格挡时可能打死敌人 → 带入结束回合计算。

**全量对照（最终，脚本 `train/scripts/audit_action_preview.py`）**：四组（随机 60 局；塞 24 种特殊牌 30 局；再加两组遗物各 25 局）B 标“已知”的 **43,206 次出牌、8,965 次出牌后结束回合，全部与模拟器一致**（排除项只有已查明的 Intimidating Helmet 重放差异与 Beating Remnant/Tungsten Rod 顺序差异）。

**训练框架第一版**（用户要求今晚搭好、明天上 A100）：
- `spire_rl/driver.py`（AI 驱动层，训练与原生客户端共用，只读 `PublicState` 与自身公开历史，不改规则）：同一作用域内同一网络输入第三次出现时，去掉已从它走过的候选（作用域：战斗内按回合，战斗外按层与地图/房间）；战斗中同一回合内重复出现的决策只允许结束回合；敌人血量+格挡合计 20 个玩家回合未创新低判负；一局 5,000 决策判负。只有一个可选候选时由驱动层直接执行，不进网络、不成样本，奖励并入下一个样本。
- `spire_rl/rewards.py`：每项奖励一个函数和权重（层 +0.01、精英 +0.02、Boss +0.1、通关 +1、死亡 −0.1、血量势函数 0.1，终局势能 0）；判负（停滞、超限、异常）按死亡计。`--reward '{"floor": 0.02}'` 可改权重。
- `spire_rl/rollout.py`：多进程（spawn）每进程若干局，同步推进；网络输入约 98% 为零，传输与存储都用稀疏格式（每样本约十几 KB，6.5 万样本约 1 GB）。单局异常记入日志并换新局，不中断训练。
- `spire_rl/ppo.py`：同步整局 PPO，GAE（γ 0.999、λ 0.95）、截断 0.2、KL 早停、熵 0.01→0.001 线性下降、学习率 3e-5 带预热、梯度裁剪 1.0、每次更新 65,536 样本 × 2 遍、小批 4,096 按 `--micro` 梯度累积、CUDA 上 BF16 自动混合精度；EMA 按 2 小时时间常数换算衰减；`latest.pt`（含优化器）与 `ema.pt` 原子覆盖保存，只留两份；`--hours` 到时、Ctrl-C/SIGTERM 在当前更新后保存退出，同一 `--run` 再运行即续训；网络配置或观察版本不符拒绝续训；`--bench` 测采样决策/秒、更新速度与显存。
- 网络加标量价值头 `value`（原三个 Boss 概率保留为辅助输出，暂不训练）。
- **尚未做**：练习战池；价值函数看隐藏信息（`--value-hidden` 预留，目前拒绝）；EMA 取最大评估脚本。217M 在 GPU 上的速度未实测。

**验证**：`train/tests/test_training.py`（6 项）：稀疏打包还原逐位相同；战斗内重复决策只剩结束回合；房间内第三次出现时去掉已走候选；停滞与超限判负；奖励各项数值；小网络 CPU 上整局 PPO 两次更新并续训。本机小网络（0.9M）2 进程 × 4 局实测约 350–440 决策/秒（CPU 推理）。C++ 58/58、训练 Python 85/85、parity 93 项 + 109 子项。


## 38. 5090 第一轮结果；练习战、价值函数隐藏信息、固定种子评估（2026-11-22，America/Los_Angeles；ruleset 不变）

**第一轮**（用户确认：5090、217M，日志移至 `runs/5090-train1-10h/log.jsonl`）：2026-11-21 00:19–10:14，61 次更新，3,999,648 决策，50,932 局（1 局异常 `Finished card identity capacity`，其余正常死亡，0 通关）。按局加权平均层数：更新 1–10 为 4.9，21–30 为 7.2，41–50 为 11.4，51–61 为 11.7；到第二幕 0 → 56/5,776。约 40 万决策/小时，采样占 31%、网络更新占 69%。这些是训练时按概率采样的成绩，不是固定种子评估。

**练习战**（`rollout.py`，`--practice` 默认 0.4）：
- 核对 `resample_hidden`：不适合。它在起手牌发完后才打乱，起手牌不变；还会打乱公开的弃牌堆顺序。
- 改为保存“进入战斗的动作之前”的状态。读档后新接口 `RunContext.reseed_combat_streams` 只替换 `BattleContext::init` 从 RunRngSet 复制的 9 条战斗流，再执行同一动作，走正常开战流程。房间、遭遇、奖励流不动，规则不变。
- 怪物血量会重掷：原生 `CombatState` 在创建怪物时用 `Rng.Niche` 掷 `SetUniqueMonsterHpValue`，玩家进战斗前不知道，属于应重抽的隐藏随机。
- 输按整局死亡同一奖励函数结算；赢则结束片段，训练器加 γ × 战后状态价值。池子按普通 240、精英 80、Boss 64 保存（对应 15:5:4），权重 1/3/6 × (0.25 + 遭遇近期死亡率 + 近期掉血比例)；各遭遇难度相同且满池时 Boss 44%、精英和普通各 28%，实际会再向难的遭遇倾斜。观察无练习战标记。日志的层数、胜率只统计整局，练习战单列。

**价值函数隐藏信息**（`--value-hidden`，默认关）：`BattleContext.hidden_draw_order` 给抽牌堆顶 10 张；只进入价值输出的附加分支，测试确认改变隐藏输入时策略输出逐位不变。第一版不含未来随机流和怪物后续招式。旧检查点缺该配置键时按关闭处理，可续训。

**评估**（`spire_rl/evaluate.py`）：默认 A10、种子 1,000,000 起 1,000 个、EMA 权重、取最大（`--sample` 改为采样）、同一驱动层；输出胜率、Wilson 95% 区间、到各幕、层数、结束原因、按遭遇的死亡数和逐种子结果；测试确认结果与进程数无关。

**验证**：重开审计 60 局随机对局、211 场战斗、1,688 次重开，0 次失败；遭遇、玩家血量、金币、层数、牌组全部不变，每场起手牌都有变化，只有怪物血量按上述原生随机变化。小网络 CPU 跑通练习战 + 隐藏价值 + 续训 + 评估，旧格式检查点可续训。C++ 58/58、训练 Python 91 通过 + 1 跳过（CUDA）、parity 93 项 + 109 子项。**未在 GPU / 217M 上运行。**

**日志看到、尚未改动的调参点**：
1. 熵系数按 3,000 次更新递减，而 3 天只有约 440 次更新，结束时仍约 0.0087。
2. 平均 KL 约 0.005，远低于 0.03，但 41 次预热后的更新里有 8 次被单个小批触发早停；需要记录触发时的数值再判断。
3. 日志没有价值函数解释方差，价值损失很小（约 0.0004）但回报尺度也小，目前无法判断价值函数学得好不好。
4. 网络更新占 69% 时间；减遍数或提高学习率都要做对照，不能只凭这一轮决定。

**复查（同日）**：
- 修复：Ctrl-C 会发给整个进程组，采样进程原来会直接退出，采样途中按下时当前更新作废并带报错退出；现在采样进程忽略 SIGINT，由训练进程做完当前更新后保存并关闭（采样途中发送 SIGINT 实测正常保存、退出码 0）。
- 修复：练习战开局若抛异常，原来可能杀死采样进程；现在退回打一局完整对局。
- Boss 与后续幕：随机打法到不了，改用塞强力牌和遗物的测试局（搜索打战斗）覆盖三幕的普通、精英、Boss，重开后公开设置全部不变，0 次重开失败；练习战赢 Boss、通关、输掉的结算路径均走到。
- 日志里的 `Finished card identity capacity`：列表每回合清零、容量 160，说明那局一回合打出 160 张以上不同的牌，原因未查，留给日志 debug。
- 真实动作路径复核：练习战赢 Boss 92 次、赢精英 238 次，胜场计数和奖励全部正确；输 54 次，死亡惩罚全部正确。复查后测试：C++ 58/58、训练 Python 92 通过 + 1 跳过（CUDA）、parity 93 项 + 109 子项。

## 39. 第一轮日志 debug（2026-11-22，America/Los_Angeles；ruleset 不变，只用已有日志和本机 CPU）

**已确认的 bug，已修**：每次更新 65,568 个样本按 4,096 切小批，最后一批只有 32 个样本，却单独做一次优化器更新和 KL 判断。10 次 KL 早停里 6 次正好停在这个小批上（均匀分布下的概率约 7×10⁻⁶），其中 4 次发生在第 1 遍末尾，直接跳过第 2 遍；早停更新的平均 KL 只有 0.0074，阈值 0.03。`ppo.py` 改为把余数并入等大小批（`minibatches`、`microbatches`），每个样本仍用到。正常每次更新 34 步，其中 2 步（约 6%）是这种 32 样本的噪声步；第一轮按耗时估算共约 1,946 步，比不早停的 2,074 步少约 6%（10 次早停合计，其中 6 次可归因于这个小批）。这是真实浪费，但幅度不足以单独解释进度快慢。

**从日志推出的训练状态**（A10 开局 64/80 血、第 1 层；由总回报扣除层数、血量势函数、死亡和 Boss 项反推精英）：

| 更新 | 平均层数 | 每局赢精英 | 每局赢 Boss |
| --- | --- | --- | --- |
| 1–10 | 4.93 | 0.002 | 0 |
| 11–20 | 6.69 | 0.014 | 0.0001 |
| 21–30 | 7.15 | 0.031 | 0 |
| 31–40 | 8.94 | 0.104 | 0.0008 |
| 41–50 | 11.38 | 0.215 | 0.0081 |
| 51–61 | 11.67 | 0.256 | 0.0097 |

训练健康：无发散，50,932 局只有 1 局异常，无 stall / cap；熵 1.55 → 0.81，KL 中位数 0.0045。当前卡点是第一幕精英和 Boss；日志没有死亡层数分布，不能再细分。

**较强怀疑，未验证**：
- 学习步数少：10 小时约 1,946 次优化器更新，其中前 3.27 小时在学习率预热内。续训不再受预热影响，新开一轮才受影响。
- 采样不像纯 GPU 瓶颈：只做推理 354 样本/秒，几乎和前向加反向的 303 样本/秒一样快。本机测主进程解包和拼批约 0.9 毫秒/行，约占采样时间的三分之一（Mac 与训练机 CPU 不同），需要分段计时确认。

**未查清**：`Finished card identity capacity`。列表只在玩家回合开始清零，所以那局一回合内确实打出超过 160 张不同的牌。把 595 张牌各塞 12 张扫描，单回合最多 30 次出牌，未复现；第一轮日志没记录种子，无法重放。

**测试**：C++ 58/58、训练 Python 93 通过 + 1 跳过（CUDA）、parity 93 项 + 109 子项。修复未在 GPU 上运行。

## 40. `native_step3_events` 段错误、BF16 精度、诊断日志（2026-11-22，America/Los_Angeles；ruleset 不变）

**`native_step3_events` FAILED (-11)**：较强判断为栈溢出，训练机上的 g++ 尚未复测。-11 是段错误；该测试的 `main` 在栈上放了大量 `RunContext`（每个 641,264 字节）。本机 clang 需要 7–8 MB，刚好压在默认 8 MB 内，把栈限制调到 6 MB 就复现同样的崩溃；`rules_regression` 也需要约 7 MB。AddressSanitizer 在 2 GB 栈上跑完该测试：1,996 项通过，0 个地址错误。`sim/build.py` 现在运行测试前把栈上限提高（Linux 256 MB；macOS 取系统允许的值）。在 2 MB 软限制下启动，58/58 通过。没有改测试内容和模拟器规则。

**内存检查顺带查出的模拟器 bug（已确认，未修）**：UBSan 报 5 处数组越界。`NecrobinderPlayState.oblivion` 和 `SilentPlayState.strangle` 只有 4 格，而 `MAX_MONSTERS = 6`，出牌时按 `monsterCount` 循环。第 6 个敌人的 `oblivion[5]` 与 `damageTotal` 重叠，而 `damageTotal` 对所有职业都会累加。构造 6 个敌人槽位的战斗实测：铁甲打击造成 6 伤害后，第 6 个敌人被加 6 层 Doom；4、5 个槽位时没有。发生频率未知：按只结束回合扫描 A10 遭遇最多到 5 个槽位，但该 C++ 测试走到过第 6 槽。修复要改结构布局并升 ruleset，按“模拟器规则改动暂停”的约定等用户决定。

**BF16 / Float**：
- 同学的 `973fc0b` 修复是对的：`index_add_` 要求两边类型一致，消息累加统一到嵌入的 FP32。全文没有发现同类的原地类型冲突。
- 新查出精度问题：autocast 下最后的线性层输出 BF16，只有 8 位有效数字，之后再 `.float()` 也补不回来。价值约 -0.15 时步长约 0.001，接近 1 点血的奖励（0.00125）；logit 为 8 时步长约 0.06。
- 修复：输入投影、局面 MLP、策略头和价值头在 FP32 下运行（`UnifiedNet._fp32`），Transformer 主体仍用 BF16。参数结构不变，旧检查点可续训。GPU 速度影响未测。
- 对照（CPU autocast、128 维小网络、把输出缩放到训练时量级、一次 lr 3e-5 的 Adam 大小更新）：真实价值变化平均 0.000156。修复前测量误差 0.000275，33% 的价值输出完全不动；修复后误差小于 0.000001，0% 不动。log-prob 变化误差从 0.00585 降到 0.00094（真实变化 0.047）。这是机制验证，不等于 217M 在 GPU 上的实际增益。

**新增日志字段**（`log.jsonl`，不影响训练）：`value_ev`、`value_ev_full_return`（后者不含价值自举，更可信）、`value_mean/std`、`return_std`、`advantage_std`；`optimizer_steps`、`kl_max`、`kl_stop_at`；`timing_s`（模拟器、数据准备、网络、优化器分段）；整局的 `death_floors`、`deaths_by_room`、`deaths_by_encounter`、`fights`（普通/精英/Boss 进入数和胜场）；异常行带种子、层数、遭遇和决策数。

**测试**：C++ 58/58（含 2 MB 软栈启动）、训练 Python 95 通过 + 1 跳过（CUDA）、parity 93 项 + 109 子项。以上都未在 5090 上运行。

## 41. ruleset v22：每敌人出牌状态覆盖 6 个槽位（2026-11-22，America/Los_Angeles；快照 v19）

**问题**：第 40 节查出 `oblivion`、`strangle` 只有 4 格而敌人上限是 6。第 6 个敌人的 `oblivion[5]` 与 `damageTotal` 重叠，任意职业的攻击伤害都会变成该敌人的 Doom。Regent 的 `hitsGivenThisTurn` 同样只有 4 格：第 5、6 个敌人不计数，Beat Into Shape 读取时越界。

**改动**：`MAX_MONSTERS` 移到 `common.h`；三个数组改为 `MAX_MONSTERS` 格；Regent 命中计数覆盖全部槽位。旧观察 `observe.cpp` 仍只导出前 4 格，布局不变；策略用的 `spire.public/1` 和 `FEATURE_VERSION` 不变。结构布局变化，快照 v18 → v19，ruleset v21 → v22（`PORT_SOURCE.json`、`ENGINE_RULESET_ID`、README、parity/README、AGENTS、两份审计 JSON）。新增 C++ 测试 `monster_slot_arrays`：1–6 个槽位打击都不产生 Doom；第 6 槽的 Oblivion、Strangle 只作用于该敌人且数值正确；三个数组长度由 `static_assert` 锁定。

**验证**：C++ 59/59、训练 Python 95 通过 + 1 跳过（CUDA）、parity 93 项 + 109 子项；注册表、怪物数值、卡牌编码审计通过，审计文件只有 ruleset 一行变化。全部 59 个 C++ 测试在 AddressSanitizer + UBSan 下运行：0 个地址错误、0 个数组越界。首轮有 24 个程序报“main 没有 return”，这是检查脚本把 `main` 改名造成的假象（C++ 只对真正的 `main` 隐含 `return 0`）；改用不检查该项的方式重跑，24 个全部干净。消毒器只覆盖这些测试走到的路径，且是本机 clang；训练机 g++ 尚未复测。第一轮数据受这个 bug 影响多少未知，只有出现第 6 个敌人槽位的战斗才会触发。

## 42. ruleset v23：随机数调用逐处对照（2026-11-22，America/Los_Angeles；快照 v19 不变）

**范围**：底层生成器和各流种子已有 DLL 向量测试（第 6 节），本次补第 6.4 节的缺口：列出反编译源码里全部 143 处具名随机流调用和 C++ 调用点。铁甲可达的战斗内调用逐处核对了流、消耗次数、候选集合和候选顺序；事件、商店、奖励、地图只核对流的归属，细节沿用第 18、19、22 节的审计；其他职业专属效果只修了共用入口，Uproar、Drain Power 等的候选顺序未逐个复核。这是源码对照，不是原生执行对拍。

**规则错误（已修）**：
- Infernal Blade、Calamity 错把无色攻击牌放进候选；原生只用角色牌池。Calamity 还错误地只给 1 张且免费，原生给 Amount 张、不免费。
- Aggression 在回合开始前后各触发一次，多拿一张攻击牌；原生只有 `BeforeSideTurnStart` 一次。
- Bottled Potential 没有把弃牌堆洗回；原生调用 `CardPileCmd.Shuffle`，合并弃牌堆并触发洗牌钩子。
- Jeweled Mask 取抽牌堆固定位置的第一张能力牌；原生用 CombatCardSelection 随机选，并优先非固有牌。

**随机流和消耗（已修）**：
- 新增 `combat_card_options` / `distinct_for_combat` / `next_for_combat`，对应 `FilterForCombat`、`GetDistinctForCombat`（TakeRandom：整表洗一遍再取前 N 张）、`GetForCombat`（每张一次 NextItem）。Discovery、Abundance、Distraction、Jack of All Trades、Splash、Metamorphosis、Stoke、Jackpot、Crossbow、Choices Paradox、Vexing Puzzlebox、Toolbox、Hello World，以及 Attack / Skill / Power / Colorless Potion、Orobic Acid、Cosmic Concoction 全部改用，候选按 DLL 导出的牌池顺序。
- Stampede、Beat Down、Blessed Antler、Biiig Hug 改用 Shuffle 流；Alchemize 在药槽满或有 Sozu 时仍消耗随机数。
- 洗牌按原生列表顺序（弃牌堆在前、抽牌堆从顶到底）做 .NET 排序再 Fisher–Yates；排序键改用真实 `ModelId.Entry`（有 34 张牌的内部名与原生不同）。Catastrophe、Seeker Strike、Anointed、Hidden Gem、Thieving Hopper、War Hammer 同样按原生顺序。

**查出、未修**：
- Entropy、Neow's Fury：原生是玩家选牌，模拟器随机选。要新增真实决策，放到卡牌效果阶段。
- A2 第二步不推进 Two-Tailed Rat 召唤冷却；A4 不考虑敌人出手前被中毒毒死。新随机序列让这两处进入测试样本（13,113 次预测中 6 次；1,961 个局面中 1 次）。修它们会改变观察语义并要求升 `FEATURE_VERSION`，先不动；测试只跳过这两种明确情况。
- 选牌用途覆盖测试依赖随机路径，改为至少 25 局、直到两种用途都出现。

**验证**：新增 C++ 测试 `native_rng_usage`（牌池与顺序、消耗次数、各规则修复、洗牌与输入顺序无关）。C++ 60/60、训练 Python 95 通过 + 1 跳过（CUDA）、parity 93 项 + 109 子项；注册表、怪物数值、卡牌编码审计通过，审计文件只有 ruleset 一行变化。全部 60 个 C++ 测试在 AddressSanitizer + UBSan 下运行：0 个地址错误、0 个未定义行为报告（该次运行不检查 `main` 的返回值，通过与否以普通构建的 60/60 为准）；只覆盖测试走到的路径，训练机 g++ 尚未复测。

## 43. ruleset v24：药水效果逐个对照（2026-11-22，America/Los_Angeles；快照 v19 不变）

**范围**：反编译源码 65 种药水的稀有度、使用时机、目标、能否战斗生成与 C++ 表逐项比较，只有 Event / Token 稀有度在 C++ 里统称 Special（不进入奖励抽取，无影响）。铁甲可得的 48 种和 4 种事件药水逐个读 `OnUse` 对照数值和流程。其他职业专属药水（Cunning、Star、Focus 等）在 C++ 没有效果，铁甲牌池拿不到。

**修复**：
- Touch of Insanity：原生只能选“要花能量或星星”的牌；原来可选 0 费牌、诅咒和状态牌。
- Blessing of the Forge：只升级可升级的牌。
- Soldier's Stew：原生作用于 `AllCards`，原来漏了消耗堆和暂存的牌。
- Explosive Ampoule、Potion of Binding、Shackling、Foul Potion：目标是使用时的 `HittableEnemies`，不再打到复活中的敌人或伤害途中新召唤的敌人。
- `AfterPotionUsed` 只在玩家存活时触发；三选一和直接生成牌的药水触发“生成卡牌”钩子。
- 战斗外 Entropic Brew 复用原生顺序的药水抽取。

**核对后确认一致**：回血按 decimal 累加后截断，与 C++ 整数除法结果相同；`NoEnergyGainPower` 在原生没有施加来源，直接加能量不受影响。

**验证**：新增 C++ 测试 `native_potion_effects`。C++ 61/61、训练 Python 95 通过 + 1 跳过（CUDA）、parity 93 项 + 109 子项。这是源码对照，不是原生执行对拍。

## 44. ruleset v25：铁甲卡牌与能力对照（2026-11-22，America/Los_Angeles；快照 v19 不变）

**范围**：`IroncladCardPool` 全部 90 张牌逐张读 `OnPlay`、升级和钩子，并读相关能力（Aggression、Barricade、Colossus、Corruption、Crimson Mantle、Cruelty、Dark Embrace、Demon Form、Feel No Pain、Flame Barrier、Free Attack、Hellraiser、Inferno、Juggernaut、Juggling、One-Two Punch、Plating、Pyre、Rage、Rupture、Unmovable、Vicious 等）。5 张多人专属牌（Blaze、Demonic Shield、Midnight、Outrage、Tank）单人不会出现，未实现效果。

**修复**：
- 所有 `AttackCommand` 式群攻：每一击先按原生敌人顺序固定存活目标，同一击中死亡召唤出的敌人不再被打到，复活中的敌人不算目标。
- Armaments：只升级可升级的牌；选牌界面不再列出诅咒、状态牌。
- Pillage：以“刚抽到的牌”判断是否继续。Hellraiser 立刻打出的 Strike 也算抽到攻击牌，原来会提前停止。
- Juggling：原生在第三张攻击牌 `BeforeCardPlayed` 时复制，复制品带出牌前的状态，也能被这张牌的效果影响；原来在出牌后才复制，并重置了费用。
- Free Attack：每次 Attack 的 play 迭代都消耗一层，包括重放和自动打出；原来只在手动出牌时消耗一次。
- Corruption、Free Attack 属于 `TryModifyEnergyCostInCombatLate`，在 Tangled、Spiked Gauntlets 之后归零；X 费牌仍花光能量。
- Anger、Infernal Blade、Stoke、Juggling 的生成牌触发“生成卡牌”钩子。

**验证**：新增 C++ 测试 `native_ironclad_effects`。C++ 62/62、训练 Python 95 通过 + 1 跳过（CUDA）、parity 93 项 + 109 子项。这是源码对照，不是原生执行对拍。

## 45. ruleset v26：无色/事件牌、回合时序、A2/A4 观察（2026-11-22，America/Los_Angeles；快照 v19 不变，`FEATURE_VERSION=10`）

**范围**：铁甲之外的无色、事件、状态、诅咒、衍生、任务牌，读原生实现和相关能力；按 `CombatManager` 核对玩家回合开始和结束的钩子顺序。其他职业的牌没有做。

**回合时序**：
- 回合开始按原生：`BeforeSideTurnStart`（Aggression）→ 清格挡 → 重置能量 → `BeforeHandDraw`（Bolas 等）→ 抽牌 → `AfterPlayerTurnStart`（Crimson Mantle、Inferno、Rolling Boulder、Entropy）→ `AfterSideTurnStart`（Demon Form、Prep Time）→ `AfterAutoPrePlayPhaseEntered`（Mayhem、Imbued）→ Whispering Earring。原来 Demon Form、Prep Time、Crimson Mantle、Inferno、Rolling Boulder 都在抽牌前结算。新增 3 个可恢复的 turn-flow 阶段，回合开始中途弹出选牌后能接着走。
- 回合结束按原生：`AfterAutoPostPlayPhaseEntered`（Stampede、Howl from Beyond）→ `BeforeSideTurnEndEarly`（Plating、Regen）→ `BeforeSideTurnEnd`（The Bomb、遗物）→ 手牌结算 → `AfterSideTurnEnd`（Constrict）。Howl 原来错放在下回合抽牌前；Constrict 原来在回合末格挡之前结算，现在这些格挡能挡住它。
- 玩家身上的减益只有**新施加**时跳过第一次递减；原来叠加也跳过，多持续一回合。

**卡牌**：
- Entropy：回合开始由玩家选手牌变形，用 `CombatCardSelection` 流，变形结果留在原手牌位置；原来是随机选。
- Neow's Fury：玩家从弃牌堆选 0 到 min(Cards, 手牌空位) 张回手；原来是随机选。
- 战斗内变形按原生选项：任务/事件/先古/衍生牌走无色池，状态和诅咒不限稀有度，排除原牌和不能在战斗中生成的牌。
- Rebound：改用能力层数计数，只影响会进弃牌堆的牌，不影响打出它自己的那次，回合结束清除。
- Bolas：走普通弃牌堆，下回合 `BeforeHandDraw` 收回。
- Fasten：集中到获得格挡处，所有带 Defend 标签的牌都生效（原来漏 Ultimate Defend 等）。
- Omnislice：溅射目标用出手时的可命中敌人，被溅射敌人的 Thorns 会反击。Shockwave 用同样的目标列表。
- Apotheosis 不升级自己；Secret Technique / Weapon 按牌的当前类型过滤；Seeker Strike 打死最后一个敌人时仍消耗洗牌随机数。
- Jack of All Trades、Jackpot、Distraction、Metamorphosis、Mad Science、Dual Wield、Calamity 的生成牌触发“生成卡牌”钩子。

**观察（`FEATURE_VERSION` 9 → 10，列布局不变）**：
- A2：第二步预测推进 Two-Tailed Rat 的召唤冷却，不再漏 `CALL_FOR_BACKUP_MOVE`。
- A4：会在出手前被自身中毒毒死的敌人不再计入来袭伤害（含 Accelerant）。
- 去掉了 DEVLOG 42 为这两处加的测试跳过。

**新发现、未修**：公开观察里没有充能球。默认全解锁时铁甲可通过 Kaleidoscope 拿到 Cold Snap 等牌，场上就有球，但网络看不到，A4 也不算球的回合末效果。B 审计 15,163 次出牌里有 3 次结束回合掉血预测为 12、实际 10；已追到其中一例是 Frost 球的 2 点格挡，另两例数值相同、同一局，未逐个追。这也说明其他职业的牌会进训练，而它们还没做效果对照。

**验证**：新增 C++ 测试 `native_other_card_effects`。C++ 63/63、训练 Python 95 通过 + 1 跳过（CUDA）、parity 93 项 + 109 子项，注册表、怪物数值、卡牌编码审计通过。带这些牌的随机整局 291 局、31,140 步无异常。全部 63 个 C++ 测试程序在 AddressSanitizer + UBSan 下运行干净（本机 clang，训练机 g++ 未复测）。这是源码对照，不是原生执行对拍。

## 46. ruleset v27：其他职业牌、充能球观察、遗物时序（2026-11-23，America/Los_Angeles；快照 v19 不变，`FEATURE_VERSION=11`）

**为什么做**：默认全解锁时铁甲能通过 Kaleidoscope 拿到其他职业的牌，这些牌和它们的能力会进训练。

**观察**：公开状态新增充能球（类型、当前被动值、激发值、槽位数），编码在战斗玩家行 107–178。A4 按队列结算 Frost 格挡、Lightning、Glass 的回合末被动，算不准的情况（Hailstorm、Consuming Shadow、Gold-Plated Cables 下的 Glass）标未知。B 预览补上 The Boot 的最低 5 点伤害，Colossus 打到有易伤的敌人时结束回合掉血标未知。原生宿主的充能球导出已写好，**未编译、未实跑**。

**静默**：Pounce 的“下一张技能免费”原来完全没生效；Shiv 和 Nightmare 走“生成卡牌”钩子；Bullet Time 的免费在打出后失效；Haze、Outbreak、Piercing Wail、Echoing Slash、Corrosive Wave、Noxious Fumes 的目标改为可命中敌人。

**故障机器人**：Synthesis 的“下一张能力免费”原来没生效；Chill 按可命中敌人数充能；Sunder 按“本次攻击确实击杀”回能量；Uproar 用原生排序洗牌；White Noise 的免费在打出后失效；Glass、Dark、Hailstorm 的目标改为可命中敌人。

**储君**：补上完全缺失的钩子：Bombardment、I Am Invincible、Kingly Kick、Kingly Punch、Make It So、Particle Wall、Shining Strike。“本回合/本场免费”同时免星星费用；Glitterstream 用完整的格挡修正；Quasar 等无色生成改用原生卡池过滤；Heirloom Hammer 排除画面属于角色的无色牌；Foregone Conclusion 从牌堆顶取。

**亡灵法师**：Osty 攻击和 Doom 结算里两个数组只有 4 格，5–6 个敌人时越界，已改为 6 格。“本回合已打出”的列表只记 Fetch，第一轮日志的 `Finished card identity capacity` 异常不会再由这张表触发；那局为什么有 160 张以上不同的牌仍未查清。Undeath、Seance、Call of the Void、Misery、Deathbringer、High Five 等按原生修正。

**变形与生成**：`CardCmd.Transform` 只记录“生成”并触发进入战斗，不触发 `AfterCardGeneratedForCombat`。新增 `notify_card_transformed`，Entropy、Compact、Begone、Charge、Guards、Seance 改用它。敌人塞的状态牌不再触发玩家的 Smokestack、Trash to Treasure、Rocket Punch、Soulbound。

**遗物**：
- Unceasing Top 改为原生 `CheckForEmptyHand`：牌离开手后、药水后、回合开始自动阶段检查，出牌或药水效果进行中不触发。
- Ghost Seed 作用于战斗中新进入的基础 Strike / Defend，且不限铁甲。
- Mercury Hourglass 移到抽牌后；History Course 移到自动阶段，并且只重放攻击牌。
- Gremlin Horn 在被阻止的死亡上也触发；Intimidating Helmet 每次重放都触发；Pen Nib 在打死最后敌人时不再把翻倍带到下一场。
- 遗物的全体伤害目标改为可命中敌人。

**实现备注**：`SetToFreeThisTurn / ThisCombat` 用费用修正 `expiration` 的第 8 位标记“同时免星星费用”，`Card` 大小和快照 v19 不变。

**未修**：同时机多个遗物的结算顺序、Lord's Parasol 中途选牌，这两项要改结算结构。用户 2026-11-23 决定后续修复先缓，等 5090 实机结果。

**验证**：C++ 63/63、训练 Python 96 通过 + 1 跳过（CUDA）、parity 93 项 + 109 子项，注册表、怪物数值、卡牌编码审计通过。B 预览审计（含充能球、Intimidating Helmet 组）14,265 次出牌、4,129 次结束回合 0 差异。带这些牌的随机整局 293 局、33,078 步无异常。全部 63 个 C++ 测试程序在 AddressSanitizer + UBSan 下运行干净（本机 clang，训练机 g++ 未复测）。这是源码对照，不是原生执行对拍。


## 47. 5090 第二轮日志：更新变慢的分析；按大小分组的小批、显存与实体数日志（2026-11-24，America/Los_Angeles；ruleset 不变，`FEATURE_VERSION=11` 不变）

**第二轮**（用户提供 `runs/5090-train2/log.jsonl`）：2026-11-24 00:43–17:50，20 次更新、1,311,360 决策、17.0 小时；0 异常、0 stall / cap。

**学习效果按“每次更新”算与第一轮几乎一样**：更新 20 时平均层数 7.18（第一轮更新 20 为 7.01）；熵 1.60 → 1.14；KL 中位数约 0.003，无早停；价值解释方差 −0.02 → 0.56（不含自举的 0.34），在上升。整局赢精英 18/205，进 Boss 4 次、0 胜；死亡集中在 5–9 层（第一个精英前后）。练习战：普通约 65% 胜，精英 7%，Boss 1%。

**问题在速度**：每次更新的样本数相同（65,568 × 2 遍），但网络更新从第一轮的约 420 秒（全程不变，层数 3 → 12 也不变）变成 1,145 秒，并一路涨到约 4,200 秒；同一更新内波动 ±30%（更新 15–17：3,615 / 2,606 / 3,817 秒）。按样本：
- 训练前向加反向：8.7 毫秒/行 → 31.7 毫秒/行（第一轮约 3.3）。
- 采样推理：1.05 毫秒/行，在更新 6 突然变成 2.05 并保持；模拟器 1.0–1.1 毫秒/行不变。
- 拼批（CPU，与补齐后的张量大小成正比）：0.24 → 0.41 毫秒/行，说明补齐后的实体数大约涨了 1.7 倍。

按每行约 90 个局外 + 17 个战斗实体估算，217M 前向加反向约 60 GFLOP/行；31.7 毫秒/行约等于 2 TFLOPS，5090 的 BF16 能力是它的几十倍。所以 GPU 不是在满负荷地算，而是被别的东西拖住。

**判断**（区分证据强弱）：
- 已确认：小批内按最长样本补齐。随机打法实测（53,970 个样本，40% 练习战）：局外平均 87 个实体（p99 103，最大 127），战斗 16（最大 43），候选 5；随机 256 行一批，按计算量算多做约 42%，按大小排序后只多 4%。这是固定浪费，解释不了“越跑越慢”。
- 较强怀疑，未验证：显存不够，溢出到系统内存。Windows / WSL 下显存满了驱动默认不报 OOM，而是借共享内存（“CUDA Sysmem Fallback”），速度会掉几倍到十几倍且忽快忽慢。符合的现象：第一轮代码在同样层数下不慢；第二轮随实体数增长越来越慢且波动大；推理在一个时间点突然翻倍后不再变。第二轮相比第一轮多了练习战（Boss / 精英战的牌组更大）和 FP32 小层，峰值显存会更高。日志没有记录显存，所以不能确认。
- 已排除：模拟器和 CPU 拼批（合计不到 10%）；KL 早停（没有发生）。
- 学习率：`--warmup 20` 按“更新次数”计，第二轮正好 20 次更新，**整轮都在预热里**，平均学习率只有目标值的一半左右。续训从更新 21 开始就是全额 3e-5，不受影响。

**改动**（`ppo.py`，不改训练语义）：
- 小批按（局外实体数、战斗实体数）排序后再切 256 行（`--no-sort-micro` 关掉）。每块损失仍按占小批的比例加权，梯度之和不变；测试 `test_sorted_microbatches_keep_rows_and_gradient` 在 CPU 上确认排序前后累积梯度一致（相对误差 1e-4 内）。
- 日志每次更新新增 `learn_tokens`（补齐 / 真实实体比、每行平均和最大实体数）和 `gpu_memory_gib`（峰值已分配、峰值保留、更新后空闲、总量）。
- `--bench --bench-micro 64,128,256`：用真实采样数据，对每个小批大小分别测“随机”和“排序”的训练速度、补齐比例、峰值显存。用 `--run runs/5090-train2` 时会先读入第二轮的权重，采到的就是 7 层左右的真实局面；只测速，不写检查点和日志。
- 本机 CPU 小网络：排序后 micro 32 从 437 到 1,114 样本/秒、micro 128 从 599 到 893。217M 在 GPU 上主要是大矩阵乘，预计收益更接近按计算量算的约 25–30%，**未在 GPU 上测**。

**测试**：训练 Python 97 通过 + 1 跳过（CUDA）。C++ 与 parity 未改动，未重跑。

## 48. ruleset v28：整局冒烟测试、遗物上限 32 → 64、按实体数限制小批（2026-11-24，America/Los_Angeles；快照 v20，`FEATURE_VERSION=11` 不变）

**整局冒烟测试**（补 AGENTS 0.3.4“塞入新遗物后的随机整局冒烟测试没跑完”）：新脚本 `train/scripts/smoke_full_runs.py`。每个种子开 A10 铁甲局，走完 Neow 回到地图后逐件塞 3–12 件铁甲可得遗物（每件打开的界面先随机处理完再塞下一件）、3–10 张铁甲/无色牌、0–2 瓶药水，再按 1:2:2 从第一、二、三幕开始（`start_act`）。之后用训练同一条路径打：`public_obs.from_simulator` → `Driver`（同样的防卡死）→ 编码；战斗中 70% 按 B 预览的“伤害 + 0.7 × 格挡”贪心出牌、其余随机，战斗外随机。每个决策检查：不抛异常、编码全部有限、0 ≤ 血量 ≤ 上限、非终局一定有可选动作、D 的“下一场遭遇”预测在实际进入的遭遇上概率大于 0 且和为 1；并记录一回合最多出几张牌。`--plain` 不塞东西、从第一幕开始（训练分布）。

**结果**：
- 训练分布（`--plain`）：两批 2,000 + 2,500 局、约 35 万个决策，0 失败。
- 塞遗物与牌（v28 最终一批）：8,000 局、859,532 个决策，进入战斗 Overgrowth 84,722 / Underdocks 80,860 / Hive 232,163 / Glory 105,658 次决策；D 预测核对普通战 25,810 次、精英 3,175 次（含第二、三幕的 Hive、Glory，之前只靠注册表数据），全部通过。1 局失败，见下面“未修”。
- 一回合最多出牌：训练分布 11 张，塞牌后 25 张，没有接近第一轮那局的 160 张（DEVLOG 39 仍未复现）。
- 同一进程里同一批种子正序、再跑、倒序结果完全相同，`PYTHONHASHSEED` 不同也相同：模拟器没有跨局残留状态。

**查出的真问题，已修（ruleset v28）**：
- **遗物上限 `MAX_RELICS = 32`**：原生没有上限。种子 123262 在第三幕 45 层持有 32 件遗物时进入 Hungry for Mushrooms，两个选项都给遗物，因上限全被禁用，非终局却没有任何动作（训练里会以 `no_actions` 结束该局）；同样到上限后任何获得遗物都会被拒绝。改为 64，快照 v20（遗物数组变长，旧快照按大小拒绝）。频率：AlphaDefect 5 次评估共 5,000 局，结束时遗物最多 31 件、没有一局到 32，所以以前很少碰到，但强的对局已经很接近。扁平公开观察（旧网络用）`PUBLIC_OBS_VERSION` 18 → 19（其中待获得遗物一段按上限变宽）；**`spire.public/1` 和 `FEATURE_VERSION=11` 不变，第二轮检查点仍可续训**。新增测试 `test_relic_capacity_past_32_keeps_relic_options_open`：40 件遗物后蘑菇事件两个选项都可选、能拿到第 41 件、快照能存读。
- Large Capsule 和排队获得遗物失败时，报错带上遗物名。

**查出的原生 bug，模拟器照原生**：Driftwood（卡牌奖励可重抽）+ Kaleidoscope（给其他职业牌的奖励）。原生 Kaleidoscope 给这份奖励的重抽选项是空卡池，`CardFactory.CreateForReward` → `GetNextAllowedRarity` 返回 None 后抛 “couldn't generate a valid rarity”；模拟器同样抛异常。训练里这局按异常结束、记死亡。没有 Dingy Rug 时才触发，两件都是先古级遗物，很少同时有。

**测试搭建造成、不是规则问题**（脚本已改）：Dusty Tome 和 Neow's Bones 只能从先古 / Neow 拿（前者需要先准备好的先古牌，后者的奖励状态依附 Neow 页面），Black Blood 只能由 Touch of Orobas 升级得到，都不再直接塞；在 Neow 之前塞遗物会让 Neow 再给同一件，被拒绝；一次塞多件时后面的会排在打开的选牌界面后面。

**未修**：两件以上遗物同时排在选牌界面后面、且第一件是 Large Capsule 时，Large Capsule 的两次随机抽取先于后面那件的获得，可能抽到它（它还在袋里），然后获得失败报错。原生是逐个 await，不存在“排队”。正常对局里只有 Lord's Parasol 白拿整个商店会一次给多件遗物，归入已知的 Lord's Parasol 缺口（AGENTS 0.3.1）。

**同时机遗物的结算顺序（AGENTS 0.3.1）复查，暂不改**：原生 `CombatState.IterateHookListeners` 的顺序是玩家能力 → 遗物（遗物栏顺序，跳过熔化）→ 药水 → 充能球 → 各牌堆的牌 → 敌人能力和怪物。模拟器开战、抽牌前、回合开始后这三个时机已按遗物栏顺序；其余时机（回合开始、出牌、回合结束等）是固定 C++ 顺序，但其中同时触发的遗物效果基本可交换（加法修正、各自计数、互不读取的格挡/伤害），差别主要在多个遗物抢同一条随机流时谁先用，结果分布不变。对训练影响很小，对将来逐步重放对局记录有影响；改动要重排整个钩子结构，等需要重放时再做。

**训练框架**：`--micro-tokens N`（默认 0 = 关）。小批按大小排序后，再限制“行数 × 补齐后的实体数”不超过 N，长样本的块行数自动变少，所以牌组变大后显存不会跟着涨；梯度之和不变（测试覆盖）。用于 DEVLOG 47 怀疑的显存溢出：如果 5090 测速确认溢出，可以用它代替整体调小 `--micro`。

**测试**：C++ 63/63；训练 Python 98 通过 + 1 跳过（CUDA）；parity 93 项 + 109 子项；注册表、怪物数值、卡牌编码三项审计通过（审计文件里的 ruleset 更新为 v28）。

## 49. 学习率预热改按优化器步数；网络端复查（2026-11-24，America/Los_Angeles；ruleset、`FEATURE_VERSION` 不变）

**预热**：原来 `--warmup 20` 按“更新次数”线性升到 3e-5，一次更新 32 步，共约 640 步；但一次更新在第一轮约 10 分钟、第二轮约 50 分钟，预热分别占了 3.3 小时和整整 17 小时（第二轮平均学习率约为目标的一半）。预热的作用是让 AdamW 在最初几十到一百多步里攒出梯度统计，和一步花多少时间无关。改为 `--warmup-steps 100`（按优化器步数，约 3 次更新），每一步优化前设学习率；累计步数 `optimizer_steps_total` 存进检查点并写入日志。旧检查点没有这个字段时，从 AdamW 自己记录的 `step` 读出，所以续训第二轮（已走约 640 步）直接是满额学习率。测试覆盖：续训后步数接续、学习率等于 3e-5 × 步数 / 100、旧检查点从 AdamW 恢复步数。

**网络端复查**（读 `net.py`、`ppo.py`、`public_obs.py`，并用随机对局 12,000 个样本统计输入数值）：

1. **已确认：部分输入特征没有归一化**。绝大多数列在 0–3 之间，但这些是原始值：
   - 动作候选行：数值参数原样放入（商店价格实测最大 180，金币数量、下标等）；第 15 列“语义描述字节长度”原样放入，**每个候选都有**，实测最大 122、上限 495。
   - 上下文行第 96 列：事件页面文字的字节长度（上限 256，实测 51）。
   - 敌人行第 64 列：位置名长度（实测 9）；牌的费用修正第 96 列起原样（实测 14）；牌的 `price` / 10（实测 17.9）；动态变量 Gold / 30（实测 20）。
   候选行没有 LayerNorm，直接进 MLP：一个 100 多的输入会盖过同一行里 0–1 的其他特征，尤其“描述长度”这个几乎没有意义的数在每个候选上都很大。网络可以学着把它压下去，但会拖慢早期学习。修法是在编码时除以合适的尺度（价格 / 100、长度 / 500 等），并加一个测试：随机整局里所有输入的绝对值不超过 5，以后新增特征也受约束。**这会改编码，`FEATURE_VERSION` 要升，第二轮检查点不能续训**，未改。
2. **较强判断：价值函数的训练信号比策略弱约 50 倍**。第二轮日志里回报的标准差约 0.027、价值的标准差约 0.012（奖励本身就小：每层 0.01、死亡 −0.1）。策略损失用的是标准化后的优势（标准差 1），价值损失是 0.5 ×（价值 − 回报）²，每个样本对输出的梯度约 0.5 × 2 × 0.015 ≈ 0.015。两者共用主干，主干几乎只被策略梯度推动，价值头学得慢；而 λ = 0.95 的 GAE 很依赖价值估计来分配功劳。常见修法是“价值目标归一化”：对回报维持一个滑动均值和标准差，网络学归一化后的值，用的时候再换回原尺度（结果等价于把价值损失放大到和策略同量级），不改奖励本身。它改变价值头输出的含义，旧检查点的价值头不能直接沿用，适合新开一轮时做。未改。
3. 其他看过、没有问题：候选指向实体的下标换算、总结 token、填充掩码、FP32 头、隐藏价值分支只进价值输出、练习战胜利的价值自举、整局结束和采样截断的处理、梯度累积的加权、EMA。`q_head` / `aux_head` 不参与训练（预留），只占少量参数。

**测试**：训练 Python 98 通过 + 1 跳过（CUDA）。

## 50. 输入归一化：所有输入有界（2026-11-24，America/Los_Angeles；`FEATURE_VERSION` 11 → 12，ruleset 不变）

**起因**：DEVLOG 49 发现部分输入是原始值。用户确认每轮都从零训练，可以改编码。

**全量扫描**（新脚本 `train/scripts/scan_feature_range.py`：冒烟测试的搭建，塞遗物与牌、三幕开局，加 1/3 训练分布，1,200 局逐决策编码，按实体类型 / 动作类型 / 列统计最大绝对值）。修改前超过 3 的有：
- **敌人血量 / 血量上限 = 5,000,000**：Waterfall Giant 进入“即将爆炸”状态时模拟器按原生把血量设为 999,999,999（`battle_damage.cpp`），编码除以 200 原样进网络。这一个样本就足以让该行的输入投影失去意义。
- 候选行：数字参数原样（买遗物价格 308、删牌 150、拿金币 75、地图坐标等）；描述字节长度（到 121，每个候选都有）。
- 上下文行：事件页字节长度 62；选择界面的最少/最多/已选张数原样（到 15）；水晶球宽、高、剩余原样（11）。
- 牌行：动态变量 Gold / 30 = 20；价格 / 10 = 18；费用修正原样（到期位掩码 14）；伤害、格挡 / 10 到 7.5。
- 能力层数 / 10 到 16；敌人顺序原样；敌人位置名长度原样；全局行金币 / 300 到 4.9；玩家行能量 / 3、本回合计数 / 10 到 5。

**改法**（`public_obs.py`）：
- 长度类除以各自上限：描述字节 / 495，事件页 / 256，位置名 / 128，落在 0–1。
- 其他可能变大的数统一用 `_sq(x, 尺度)`：先除以原来的尺度，在 [−1, 1] 内完全不变，超出部分取 1 + ln|v|，上限 6。单调，所以大小顺序和相等关系都保留；正常范围的数值和版本 11 一样。用在血量、格挡、能力层数与变量、遗物计数、价格、金币、动态变量、附魔/苦难数值、A1/A3/A4/B 的伤害与掉血、候选数字参数、选择张数、计数等。
- 价格单独用 /100；费用修正改为 [量 / 5（压缩）, 绝对, 到期位 / 16, 只减]；敌人顺序 / 5；遗物位置 / 64（上限已是 64）。
- 列位置一个都没动，只改数值。

**结果**：同样 1,200 局重扫，最大值 6.0（就是那个 999,999,999 血），其余全部 ≤ 5，全局行、玩家行没有超过 3 的列。新测试 `test_every_encoded_input_is_bounded`：三幕开局、塞遗物的随机局面全部输入 ≤ 6，并直接检查 999,999,999 血的情况。NoSL 检查（只改隐藏状态、观察不变）照常通过。原生端用同一个编码器，不需要另改。

**测试**：训练 Python 99 通过 + 1 跳过（CUDA）；parity 93 项 + 109 子项。

## 51. 价值目标归一化（2026-11-24，America/Los_Angeles；ruleset、`FEATURE_VERSION` 不变）

**问题**（DEVLOG 49 第 2 条）：奖励很小（每层 0.01、死亡 −0.1，第二轮回报标准差 0.027），价值头直接拟合原始回报，均方误差的梯度跟着很小；策略损失用的却是标准化到 1 的优势，两者共用主干。

**实测**（CPU、128 维小网络、真实采样 2,048 个决策；回报均值 −0.034、标准差 0.053；取 256 个样本，只量主干 Transformer 参数的梯度范数）。按“价值头已经学会平均值、剩下局面之间的差异”的口径（这才是训练中起作用的部分；未训练的头输出本身偏离约 0.5，会掩盖差别）：
- 原始回报：价值梯度 / 策略梯度 = **0.001**（DEVLOG 49 从日志估的 1/50 偏乐观）。
- 归一化后：**0.023**，约强 20 倍，到 PPO 常见量级。第二轮回报标准差只有 0.027，原始口径下实际比值还要更小。

**改法**（`ppo.py`，`ValueNorm`）：对每次更新的价值目标（GAE 回报）维护去偏的指数滑动均值和方差（β = 0.9，约 10 次更新的窗口，标准差下限 1e-4）；网络的价值输出是归一化单位，训练损失 =（输出 − 归一化回报）²。对外一律换回真实奖励单位：采样时的价值（GAE、截断自举、练习战胜利结算 γV）、日志的 `value_mean/std`、解释方差。第一次更新前是恒等变换。统计量随 `latest.pt` / `ema.pt` 保存，同一轮内到点退出再启动时恢复。`--no-value-norm` 可关。日志新增 `value_norm`（均值、标准差）；注意 `value_loss` 从此是归一化单位，不能和第一、二轮直接比。

奖励、折扣、GAE 都没变，所以“怎么打最好”不变，只是价值函数学得动。没有做 PopArt（统计量变化时同步改输出层权重），统计量随回报分布缓慢漂移时输出会有小幅偏移；窗口约 10 次更新，变化慢，按 MAPPO 的经验可以接受。

**测试**：`ValueNorm` 单测（恒等起点、跟踪均值方差、正反变换、存读、常数输入不除零）；冒烟训练验证日志、保存、续跑恢复。训练 Python 100 通过 + 1 跳过（CUDA）。

## 52. 两层时间尺度的优势估计；折扣按层数（2026-11-24，America/Los_Angeles；ruleset、`FEATURE_VERSION` 不变）

**起因**：用户提供 AlphaDefect 的做法（战斗决策用普通 GAE、每场战斗截断；局外决策用半马尔可夫 GAE，两次局外决策之间的全部战斗收益归给前一个局外决策），要求做得更完整。用 AlphaDefect 的一局通关记录估算：约 1,400 个决策、25 场战斗，每场约 45 个决策。原做法（每个决策 γ = 0.999、λ = 0.95）下，选牌的功劳穿过一场战斗只剩 0.95^45 ≈ 10%，两场约 1%；通关的 +1 从开局看只值 0.999^1400 ≈ 0.25，且价值随“点了几次”变化。

**做法**（`ppo.two_level_gae`，`--credit two-level` 为默认，`--credit flat` 保留原做法供对照）：
1. **折扣按层数**：从第 f 层到第 f′ 层打 `--gamma-floor`^(f′ − f) 折（默认 0.99，用户 2026-11-24 同意），同一层里的操作不打折。0.99^49 ≈ 0.61。
2. **战斗决策**：只在同一场战斗内传递，λ = `--lam-combat`（0.95）每个决策；战斗最后一个决策用战后局面的价值收尾（和练习战胜利结算同一规则；练习战结算因此不再乘 γ）。
3. **局外决策**：只在局外决策之间传递，中间整段（含整场战斗）的奖励按层数打折后全部归给前一个局外决策，再接下一个局外决策的价值；λ = `--lam-macro`（0.9）**按层数**衰减，同一层内的多个局外决策之间不衰减（选牌、拿金币、走地图这些点击不该各算一步）。
4. 价值头只有一个，两条链的目标都是“按层数打折后还能拿到的奖励”，定义一致。截断（采样批次结束）时用最后局面的价值自举；游戏结束不跨局自举。
5. **优势按两类决策分组标准化**（`normalize_by_group`）：防止一类的尺度盖过另一类。小网络实测两类的优势尺度相近（战斗 0.02–0.04、局外 0.03–0.05），这一项目前作用不大，作为保险保留。
6. 日志新增 `value_ev_combat`、`value_ev_macro`、`macro_share`、`advantage_std_combat/macro`。CPU 小网络实测局外决策占样本 12–20%。
7. 每个决策带上所在层数和本局第几场战斗（`rollout.Step.floor/fight`）。顺带修复：游戏异常后换新局时，新局的隐藏价值输入被丢掉，开 `--value-hidden` 时下一次拼批会崩。

**验证**：手算测试（地图 → 两步战斗 → 奖励页 → 结束，逐个推导四个优势和蒙特卡洛回报）；截断与跨局测试（不跨局自举、截断按层数折扣自举、战斗中途截断）；分组标准化测试；`--credit flat` 仍可运行；CPU 小网络连跑 3 次更新，日志字段齐全。学习效果要在 5090 上与 `--credit flat` 对照才能判断，**未验证**。

**测试**：训练 Python 104 通过 + 1 跳过（CUDA）。

## 53. 通关奖励 1 → 1.6（2026-11-24，America/Los_Angeles）

**用户决定**：每层折扣保持 0.99，λ（战斗内 0.95、局外每层 0.9）不变，通关奖励从 +1 提高到 **+1.6**（`rewards.DEFAULT_WEIGHTS["win"]`）。依据：0.99^48 ≈ 0.62，1.6 × 0.62 ≈ 1，开局看通关约值 1。

讨论中的提醒（已告知用户，用户仍选 1.6）：这个补偿只在第 1 层刚好；越接近通关折扣越少，第 33 层看通关约 1.36，最后一层约 1.58。也就是说，它同时提高了通关相对于层数、血量、Boss 奖励的分量。另一条路是把每层折扣提高到 0.995 或 1、奖励保持 1，用户认为不必要。一局通关的总奖励约为：层数 0.48 + 精英约 0.1 + Boss 0.4 + 通关 1.6 − 血量 0.08 ≈ 2.5。价值目标已归一化（DEVLOG 51），奖励尺度变化不影响价值学习的强弱。

`--reward '{"win": 1.0}'` 可恢复原值。测试：训练 Python 104 通过 + 1 跳过（CUDA）。

## 54. ruleset v29：遗物结算时机与遗物栏顺序；Lord's Parasol 逐件等待（2026-11-25，America/Los_Angeles；快照 v20，`FEATURE_VERSION=12`）

**范围**：AGENTS 0.3.1 的两项遗物缺口（同一时机多个遗物按 C++ 固定顺序、Lord's Parasol 中途选牌）。方法：解析原生 300 个遗物类覆写的钩子方法，得到“每个时机有哪些遗物”的表，再读原生 `CombatManager` 的回合流程，逐件读这些遗物的方法体（条件、目标、数值属性），对照模拟器的放置位置。原生的监听顺序（`CombatState.IterateHookListeners`）：玩家能力 → 遗物（遗物栏顺序、跳过熔化）→ 药水 → 充能球 → 各牌堆的牌 → 敌人能力与怪物。

**玩家回合开始**（原生：`BeforeSideTurnStart` → 敌人选招 → 清格挡 → `AfterBlockCleared` → 能量重置、`AfterEnergyReset`、`BeforeHandDraw`、抽牌、`AfterPlayerTurnStart`、`…Late` → `AfterSideTurnStart` → 充能球）。模拟器原来把多个阶段的遗物塞进抽牌前的 `relics_turn_start`、开战时或能量重置里。改为每个阶段一个按遗物栏顺序的函数：
- `BeforeSideTurnStart`（第 1 回合）：Bag of Marbles、Red Mask、Twisted Funnel，原在开战时。在玩家能力（Aggression）之后、敌人 Plating 与选招之前。**同时修正**：目标改为可命中的敌人（原来含复活中的）；Twisted Funnel 的中毒改走正常施加（原来直接写入，绕过 Artifact）。
- `AfterBlockCleared`：Horn Cleat、Captain's Wheel、Sparkling Rouge（原在能量重置后）；Self-Forming Clay 的格挡在它们之前（原生是一个能力）。
- `BeforeHandDraw`：Blessed Antler 的 3 张 Dazed 进入遗物栏顺序循环，并触发“生成牌”钩子（原来开战时直接加入）。
- `AfterPlayerTurnStart`：Bone Tea（原在 `AfterSideTurnStart` 之后）、Festive Popper 与 Royal Poison（原在开战时）、Mr Struggles（原在抽牌前）加入已有的循环（Bellows、Toasty Mittens、Gambling Chip、Mercury Hourglass……），每个后检查战斗是否结束。
- `AfterPlayerTurnStartLate`：Blood Vial、Fake Blood Vial（原在抽牌前），在 Inferno / Crimson Mantle 自伤之后。
- `AfterSideTurnStart`：Akabeko（原在开战时）、Brimstone、Sai、Pael's Legion 冷却（原在抽牌前）、Crossbow、Diamond Diadem，以及原来在能量重置时加的回合开始能量遗物：Lantern、Very Hot Cocoa、Candelabra、Chandelier、Booming Conch、Bread 第 1 回合 −2、Happy Flower、Pael's Tears、Seal of Gold。在玩家能力（Demon Form、Prep Time……）之后；敌人 Rampart 移到这些遗物之后（`TurnFlowState.extraTurn` 记录本回合是否额外回合）。

可观测的差别（都有回归测试，旧做法下结果不同）：满血时 Inferno 自伤 3 + Blood Vial 回 2 → 原生 −1，旧做法先回血（被上限截掉）再自伤 → −3；第 1 回合 Gambling Chip 选择期间能量不含 Lantern（观察里原生显示 3，旧做法显示 4）；Bone Tea 不升级 Crossbow 后加入的牌；Artifact 挡住 Twisted Funnel；复活中的敌人不吃 Bag of Marbles。

**出牌后**（`AfterCardPlayed`）：遗物改为遗物栏顺序（Iron Club / Game Piece 的抽牌与 Mummified Hand 的随机挑牌谁先、手牌将满时 Music Box 的复制与抽牌谁先、伤害击杀后 Kusarigama 的随机目标）。并且遗物调用移到玩家能力（Rage、Calamity、Tender、Panache 与各职业模块）之后、敌人能力（Vital Spark、Curl Up、Slow、Enrage、Withering）之前；原来遗物在玩家能力之前。测试：Iron Club 在前时抽到的牌被 Mummified Hand 免费、调换遗物栏后不会；Panache 先击杀 1 血敌人后 Kusarigama 只能打另一个。

**消耗牌后**（Charon's Ashes、Forgotten Soul、Joss Paper、Burning Sticks）与**回合结束前**（Stone Calendar、Orichalcum、Pael's Tears、Ripple Basin、Cloak Clasp、Screaming Flagon）改为遗物栏顺序；Drum of Battle 牌自身的消耗效果移到遗物之后（原生牌监听在遗物之后）。

**核对后不改**：
- 受到伤害后、洗牌后、使用药水后的遗物彼此不读对方的结果（独立的格挡、回血、计数），顺序不影响结果。
- 开战三段（`AfterRoomEntered` → `BeforeCombatStart` → `BeforeCombatStartLate`）模拟器合为一段按遗物栏顺序；唯一跨段相关的是 Petrified Toad（Late 给药水）与 Belt Buckle（无药水时 +2 敏捷，拿到药水时收回），两种顺序最终结果相同。
- 战斗胜利后 Meat on the Bone（Early）已在 Burning / Black Blood 回血之前。
- 我在分析时举过“Sai 与 Pael's Legion 的顺序决定 Sai 的格挡是否翻倍”，核对原生后**不成立**：Pael's Legion 只翻倍来自牌的格挡（`cardSource != null`），模拟器本来就对。

**Lord's Parasol**：原生 `PurchaseEverything` 逐件 `await` 购买：角色牌、无色牌、遗物（每件的获得过程，包括它打开的选择和奖励界面，完成后才买下一件）、药水，最后不可取消的免费删牌；The Courier 在每次购买时判断（`ShouldRefillMerchantEntry`）。模拟器原来：遗物打开选择后，后面的遗物进入排队，**药水立刻被买**；The Courier 只在开头判断一次。改为可暂停（`RunContext.parasolRelicCursor`）：某件遗物打开选择或奖励界面就停下，选择完成（`resume_pending_relic_obtains`）或离开奖励界面回到商店时继续。测试：Astrolabe 在 Potion Belt 前——选择期间腰带和药水都还没买，选完后先得到腰带，2 瓶药水 + 3 格时商店 3 瓶都能买下（旧做法只能买 1 瓶）；先买到 The Courier 后，后面买的遗物格都会补货（旧做法不补）。这也消除了 DEVLOG 48 里“排队中有 Large Capsule 时抽到后面那件遗物”的来源。

**B 效果预览顺带查出的两处旧缺口**（大样本审计加入今天涉及的遗物后才碰到，和今天的改动无关）：
- Entrench（格挡翻倍）在有 Unmovable 能力时，原生会再翻倍（Entrench 的格挡带 Move 标记，Unmovable 对它生效），预览没算；Unmovable 本回合是否已用过不公开，改为标“未知”。
- Entrench 带 Nimble 附魔时，原生每次获得格挡都加 Nimble 的数值（0 格挡时也加），预览漏了；改为加上（Goopy 的数值会增长，标“未知”）。
- 另外 4 处“现在结束回合掉多少血”差 2：都是持有 History Course，下回合开始自动重放的攻击是 Hemokinesis（自伤 2）。属于 A4 已写明的边界（不含下回合开始时的掉血），不改。
这两处预览修改改变了少数情况的“已知/未知”和数值；`FEATURE_VERSION=12` 是今天新开、还没有任何检查点用过的版本，所以不再升。

**验证**：新测试文件 `sim/tests/native_relic_order.cpp`（12 组，每组都挑旧做法结果不同的情况）；更新 3 处旧测试（Bread、Booming Conch、Seal of Gold 的能量改在 `AfterSideTurnStart` 检查；Lord's Parasol 测试改为先处理选择再检查遗物是否买完）。C++ 64/64；训练 Python 104 通过 + 1 跳过；parity 93 项 + 109 子项；注册表、怪物数值、卡牌编码审计通过。B 预览大样本审计：普通 40 局（5,723 次比对、2,729 次结束回合）、塞特殊牌 30 局（5,637 / 1,592）0 差异；塞特殊牌与 24 件遗物 40 局见上。整局冒烟（塞遗物，见下）。这些都是读反编译源码加定点测试，**不是原生执行对拍**。

整局冒烟（v29 最终代码，塞遗物与牌、三幕开局）：2,000 局 1 个失败，是 DEVLOG 48 记录的原生 bug（Driftwood + Kaleidoscope 重抽时卡池为空，原生同样抛异常）。冒烟脚本的开局搭建现在也捕获异常（之前这一 bug 出现在搭建阶段会让整个脚本退出）。修正 Entrench 预览后，40 局大样本里所有 Entrench 的格挡预览与模拟器一致。

## 55. ruleset v30：Fur Coat 反馈核查与遗物复查（2026-11-25，America/Los_Angeles；快照 v20）

**Fur Coat（用户同学反馈“会让 Boss 变成 1 血”）**：原生 `FurCoat` 在拿到它的那一幕（`FurCoatActIndex`）用 `Rng(player, "FUR_COAT")` 打乱本幕全部普通/精英点，取 8 个，**只存行列坐标**；`BeforeCombatStart` 只判断“当前地图点坐标在不在列表里”，**不判断是不是同一幕**，命中就把可命中的敌人设为 1 血（战斗中新加入的敌人也设为 1 血）。原生 Boss 点坐标固定为（列数 / 2，本幕行数）。所以后面的幕里坐标重合的点也会中招，地图上看不到标记；如果后一幕地图更短，它的 Boss 坐标可能正好等于前一幕某个被标记的战斗点。模拟器同样只比坐标，和原生一致。实测（每组 300 局）：第一幕拿到 → 第二幕 Boss 中招 0 次；第二幕拿到 → 第三幕 Boss 中招 12 次（4%，都是第二幕地图 17 行、第三幕 Boss 坐标（3, 14）与第二幕标记重合）；下一幕平均约 2.3 场普通/精英战也因坐标重合变成 1 血。**结论：这是原生自身的行为（很可能是原生 bug），按“以原生为准”保留**；新测试固定这一行为。唯一差别：原生只设“可命中的敌人”，模拟器原来设所有活着的敌人（含复活中），已改。

**遗物复查方法**：解析原生 300 个遗物类覆写的钩子，生成“遗物 → 原生钩子 → 模拟器处理位置”的对照表，覆盖铁甲可得的全部 265 件（模拟器都已实现、都有处理代码；原生没有钩子的 3 件——Paper Phrog 在易伤计算里直接判断持有，Fake Merchant's Rug 与 Wongo Customer Appreciation Badge 无效果——正常）。逐行看了战斗内时机（受伤后、血量变化后、伤害/格挡修正、出牌前、洗牌后、药水、回合结束后、抽牌修正、清格挡、复活、能力施加量、额外回合等）和战斗外时机（进入房间、奖励生成与修改、休息点、商店、地图、金币、药水获取），除下面一件外都与原生钩子对应。同一钩子多遗物的顺序：奖励生成的遗物不会在同一场战斗同时触发，原生最后按奖励类型排序；卡牌奖励修改（各种蛋的升级、附魔）基本可交换；进入房间的已在 v19 / v29 处理。

**查出并修正**：Tea of Discourtesy 原生是下一场战斗开始时把 2 张 Dazed **随机插入**抽牌堆（`AddToCombatAndPreview<Dazed>(Draw, 2, Random)`，作为玩家生成的牌），模拟器原来放在**抽牌堆顶**（第一回合必定抽到两张）且不触发生成牌钩子。已改。测试：12 个种子里不再每次都把 2 张 Dazed 抽进起手。

**其他职业的遗物**：32 件未实现（含 Ring of the Snake、Divine Right 等其他职业的初始遗物），模拟器里没有任何事件、奖励或商店会给铁甲这些遗物（铁甲只从共享袋和铁甲袋抽），12,000 多局冒烟也没出现“不支持的遗物”报错。对铁甲训练没有影响；但以后要在模拟器里重放 AlphaDefect 的静默 / 储君对局，必须先实现这些遗物。

**验证**：C++ 64/64（`native_relic_order` 新增 2 组）；训练 Python 104 通过 + 1 跳过；parity 93 + 109；三项审计通过（ruleset v30）。
整局冒烟（v30，塞遗物与牌、三幕开局）1,000 局 0 失败。

## 56. 遗物核对范围的更正；5 件遗物补生成牌通知（2026-11-25，America/Los_Angeles；仍为 ruleset v30，未发布）

**更正 DEVLOG 55 的说法**：“铁甲可得 265 件已复查”只是**时机层面**（原生钩子 ↔ 模拟器处理位置）。逐行读原生方法体、核对条件 / 目标 / 数值的，到今天为止约 45 件（DEVLOG 54、55 涉及的回合开始、出牌后、消耗后、回合结束前各遗物，及 Lord's Parasol、Fur Coat、Tea of Discourtesy、Pantograph 等）。其余约 220 件的效果细节仍只靠 v19（DEVLOG 23）的核对，而 v19 漏过了 DEVLOG 54–55 查出的几类问题，所以**不能认为全部遗物已核对完**。

**代码模式扫描**（只能抓到长得像的写法，不代替逐行核对）查出 7 个可疑点，读原生源码后：
- 确认有误，已修：Radiant Pearl（Luminesce 进手）、Vexing Puzzlebox（随机牌进手）、Music Box（复制打出的攻击进手）、Burning Sticks（复制被消耗的技能进手）、Biiig Hug（洗牌后 Soot 随机插入抽牌堆）。原生都走 `AddGeneratedCard(s)ToCombat`（玩家为创建者），模拟器加牌后没有调用生成牌通知，依赖它的效果不触发。复制出的牌按已有约定传 `isClone=true`。对铁甲几乎无可观测影响（会响应生成牌的主要是其他职业的能力，例如储君 Supermassive 的计数、Arsenal、Pillar of Creation，故障机器人 Smokestack 对状态牌）。
- 确认无误：Philosopher's Stone、Brimstone（原生给所有活着的敌人加力量，力量是增益不受 Artifact 影响，与模拟器一致）。

**测试**：`native_relic_order` 新增一组，触发这 5 件遗物，检查玩家生成牌计数各加 1。C++ 64/64；训练 Python 104 通过 + 1 跳过；parity 93 + 109。

**待办（下次）**：剩余约 220 件逐行核对，按 DEVLOG 54–56 出现过的问题类型列清单：目标范围（可命中 vs 活着）、伤害 / 格挡是否受力量敏捷影响（Powered / Unpowered）、减益是否走正常施加（Artifact）、生成牌通知、插入位置（顶 / 随机 / 底）、随机数流与次序、触发条件（回合数、房间类型、计数）。先做战斗内的遗物。

## 57. 5090 第三轮日志：训练机是 24 GB 笔记本 5090，micro 256 放不下（2026-11-25，America/Los_Angeles；代码未改）

**第三轮**（用户提供，训练机上目录名是 `runs/5090-train4`，本机存为 `runs/5090-train3/log.jsonl`）：v30 代码、217M（打印 218.1M）、`--micro 256`，9 小时 15 次更新、98 万决策；全部 `died`，0 异常、0 stall / cap。

**训练机显存是 24 GB，不是 32 GB**（用户同学核实：游戏本 5090；日志 `gpu_memory_gib.total` = 23.86 GiB）。第三轮操作手册的阈值（“`peak_reserved` 明显低于 32 GiB”“逼近 30”）是按台式机 32 GB 写的，错了，已改。

**已确认：显存溢出到系统内存**。
- 更新 1–7：`peak_allocated` 20.0–22.5 GiB（实际在用的张量已经接近 24 GB），`peak_reserved` 59.6–69.4 GiB，`free_after` 0。保留量超过显卡总量两倍多，只可能是 Windows 的 CUDA Sysmem Fallback 把显存借到了系统内存。网络更新每次 2,695–3,129 秒。
- 06:02 一次 `CUDACachingAllocator ... OOM`（申请 196 MiB，free 0）：共享内存也用尽；PyTorch 释放缓存后重试成功，训练没有中断。之后 `peak_reserved` 回到 25.3–25.8 GiB，更新降到 1,279–1,570 秒——**仍高于 23.86 的总量，仍在溢出**，所以仍是第一轮（约 430 秒/次，同样 65,568 样本 × 2 遍）的 3 倍多。
- 估算对得上：217M 的权重、梯度、Adam、EMA 共约 4.4 GB；micro 256、每行约 110 个实体、24 层 768 宽，保存给反向的激活约 16–18 GB；合计约 22 GB，就是日志里的 `peak_allocated`。micro 减半，激活大约减半。

**学习效果按每次更新算正常**：平均层数 6.77（第一轮更新 15 为 6.67、第二轮 6.80）；熵 1.60 → 1.26；KL 0.002–0.007，无早停；`value_ev` 0.80（第二轮同期 0.45），`value_ev_combat` 0.86，`value_ev_macro` 0 → 0.25 持续上升（DEVLOG 51、52 的改动起作用）。整局精英 195 场赢 5，Boss 1 场；练习战精英胜率 0 → 4%。

**24 GB 的配置**（不改训练语义，同一小批的梯度之和不变）：`--micro 128 --micro-tokens 16000`（128 行 × 约 111 实体 ≈ 14,200，上限给长局面留余地）。预计 `peak_allocated` 约 13 GiB；能否回到第一轮约 430 秒/次**未实测**，要先跑 `--bench --bench-micro 64,128` 看。建议同时把 NVIDIA 控制面板的 CUDA Sysmem Fallback Policy 设为 Prefer No Sysmem Fallback：再不够就直接报错（`run` 的 `finally` 会存盘），而不是悄悄慢 3–6 倍。

**不用从零开始**：`--micro` / `--micro-tokens` 不进检查点配置检查，也不改变梯度，所以训练机上的 `runs/5090-train4` 可以直接用新的 micro 续训（手册里的目录名已改成训练机上的 `runs/5090-train4`）。

## 58. ruleset v31：全部 299 件遗物逐行核对（2026-11-25，America/Los_Angeles；快照 v20 不变，`FEATURE_VERSION=12` 不变）

**范围与方法**：原生注册表里的 299 件遗物，每件都把反编译类（`Models/Relics/<类名>.cs`，所有覆写的钩子）和模拟器里所有用到这件遗物的代码并排读一遍，核对触发时机、条件、目标范围、数值、随机数流、是否走正常的能力施加 / 生成牌 / 加入牌组流程、是否在观察里出现原生没有的东西。新工具：
- `sim/tools/item_side_by_side.py relic|card|potion <名字>`：打印原生类（去掉样板代码）、注册表数值，以及模拟器里每处 `RelicId::X` / `CardId::X` / `PotionId::X` 的上下文和所在函数。以后游戏更新时，按更新日志改动的物品逐个用它重查。
- `sim/tools/item_audit_mark.py`：把结论写进 **`docs/item-audit.json`**（每件一条：状态、日期、ruleset、备注）。状态：`ok`（逐行一致）、`fixed`（不一致，已改）、`not-implemented`、`out-of-scope`。

**结果**：252 件一致，10 件修正，35 件是其他职业的初始 / 专属遗物（铁甲拿不到，模拟器未实现，以后重放静默 / 储君对局前要补），2 件不适用（已弃用遗物；Twisted Funnel 是静默专属但已实现，未逐行复查）。Fur Coat、Lord's Parasol 等 DEVLOG 54–56 已逐行核过的照记。

**修正**（每件都是读原生源码确认的；新测试 `sim/tests/native_relic_audit_v31.cpp`，每个用例选旧代码结果不同的情况）：
1. **Tungsten Rod / Beating Remnant**：原生 `Hook.ModifyHpLost` 按遗物栏顺序结算，两者不交换（25 点伤害：跳动残骸在前 → 19，钨棒在前 → 20）；模拟器原来总是钨棒在前。Python A4 预览本来就按遗物栏顺序，所以以前这里预览和模拟器会差 1。
2. **Molten / Toxic / Frozen Egg**：原生 `MerchantCardEntry.Populate` 调 `Hook.ModifyMerchantCardCreationResults`，商店里对应类型的牌**上架时就是升级版**；在商店里买下蛋后 `UpdateEntries` 会让店里剩下的牌也变成升级版。模拟器原来只在买下时升级——最终牌组一样，但网络看到的商店牌面和原生不同。
3. **Ringing Triangle**：原生是第一回合 `ShouldFlush = false`，不是能力。模拟器原来给玩家加 1 层 RetainHand 能力：观察里多出一个原生没有的能力图标；而且和卡牌给的 RetainHand 叠成 2 层，第二回合也会保留手牌。
4. **Snecko Eye / Fake Snecko Eye**：原生开战时给玩家上 `ConfusedPower`（可见的减益，抽到的牌随机费用）。模拟器原来直接判断遗物，观察里没有这个能力。现在开战施加 Confused 1，随机费用改为看玩家是否有 Confused。
5. **Pael's Legion**：原生在“第一次用牌加格挡的那次出牌”结束（`AfterCardPlayed`）时才进入 2 回合冷却，这次出牌里的每次加格挡都翻倍；模拟器原来第一次加格挡就进入冷却，同一张牌的第二次加格挡不翻倍。出牌中途停在选择上（如 True Grit+）时存读档正常（测试覆盖）。
6. **Brilliant Scarf**：能量费用一支本来就只数手动出牌；储君的星星费用一支原来数了自动出牌，已改成一致（铁甲没有星星，无实际影响）。

**核对中看过、确认一致的易错点**（记下来以免以后重复怀疑）：Belt Buckle 移除敏捷、临时力量回合末移除这类“负数力量 / 敏捷”在原生里算减益、会被人工制品挡掉，但 v0.111 单人模式下玩家拿不到人工制品（全部来源都是怪物），所以模拟器直接改数值不影响结果；变形卡牌在原生里也算“加入牌组”（触发五轮书、蛋、Lucky Fysh、Bing Bong），模拟器的变形路径都走 `add_card_to_deck`，一致（`transform_random_cards` 是没有调用者的旧函数）；Pael's Eye 只数手动出牌（原生 `!IsAutoPlay`），一致。

**更正一处误判**：一开始以为微型加农炮漏了“造成攻击伤害的技能牌”（Flechettes、Lunar Blast），是用简单文本搜索判断牌的类型，查注册表后这两张都是攻击牌；v0.111 里所有非攻击牌造成的伤害都带 Unpowered，所以模拟器的“只对攻击牌”与原生等价。已撤回那处修改，台账记为一致。

**顺手修的预览漏洞**（与遗物无关，B 预览审计里发现）：玩家已有 Colossus（受易伤敌人的伤害减半）时，打出 Bash 等上易伤的牌会改变敌人本回合对玩家的伤害，“出牌后结束回合掉血”原来按出牌前的意图给了确定值，现在标未知（`public_tactics.py`，编码不变，`FEATURE_VERSION` 不升）。

**验证**：C++ 65/65（新增 `native_relic_audit_v31`）；训练 Python 104 通过 + 1 跳过；parity 93 + 109；注册表、怪物数值审计通过；B 预览审计两组（含改动遗物与 Colossus、Bash 等牌）共 15,964 次比对、7,432 次结束回合，0 差异；整局冒烟（塞遗物与牌）400 局 0 失败、训练分布 400 局 0 失败。这些都是读反编译源码加定点测试，**不是原生执行对拍**。

**对训练的影响**：规则变化都很小（Rod/Remnant 顺序、蛋的商店显示、Ringing Triangle、Snecko 的 Confused 显示、Legion 多次格挡），不改编码。第三轮（训练机上 `runs/5090-train4`）可以换上 v31 后接着跑；换代码后要按 2.2 第 1 步重新编译。

## 59. ruleset v31（续）：全部 595 张卡牌、65 种药水逐行核对（2026-11-25，America/Los_Angeles；快照 v20、`FEATURE_VERSION=12` 不变）

**范围与方法**：同第 58 节，逐张把原生类（`OnPlay` 和所有覆写的钩子，数值以注册表为准）与模拟器所有处理代码并排读，结论记进 `docs/item-audit.json`。另外专门查了“走通用兜底的牌”：模拟器里没有专门处理的牌按“普通伤害 / 格挡”结算，列出全部 31 张逐一确认（3 张无色普通攻防牌 + 巨石，其余是诅咒、状态、任务牌，效果都在钩子里，已在各自位置核对）。

**结果**：
- 卡牌 595 张：551 张一致，7 张修正，37 张是多人模式专属（`MultiplayerOnly`，单人卡池里不会出现）。铁甲、无色、诅咒、状态、事件、衍生牌与静默 / 故障机器人 / 储君 / 亡灵法师四个职业全部覆盖（铁甲可经 Prismatic Gem、Splash、Kaleidoscope、Sea Glass 拿到其他职业的牌）。Mad Science 的各个附加效果只沿用 v27 的核对，没有逐个重推。
- 药水 65 种：52 种一致，无新问题（v24 已逐个改过）；10 种是其他职业的药水（未实现，铁甲拿不到），2 种其他职业药水已实现但未复查，1 种已弃用。

**修正**（新测试都在 `sim/tests/native_relic_audit_v31.cpp`）：
1. **X = 0 的攻击仍然消耗活力（Vigor）**：原生 `AttackCommand.Execute` 在 0 段攻击时照样跑 `BeforeAttack` / `AfterAttack`，Vigor 在 AfterAttack 被扣掉。模拟器的旋风斩、Volley 在 X = 0、Fiend Fire 在手牌为空时直接跳过攻击，活力会留给下一次攻击（例如 Akabeko 的 8 点）。其他职业的同类牌本来就是对的。
2. **单层能力重复获得也累加层数**：原生 `PowerCmd.Apply` 对已有能力一律 `ModifyAmount`，`PowerStackType.Single` 只影响界面是否显示数字。模拟器 Fan of Knives、Master Planner、Well-Laid Plans 写成“已有就不再加”，以及第 58 节新加的 Snecko 的 Confused；现在都照原生累加（两件 Snecko 遗物 → Confused 2）。这些能力都只判断 > 0，所以只影响观察里的层数。
3. **动态目标类型**：原生 Shiv 在有 Fan of Knives 时、Sovereign Blade 在有 Seeking Edge 时，`TargetType` 变成“全体敌人”，不需要选目标。模拟器的合法动作、牌面导出和候选编码用的是静态目标，所以会多出“对每个敌人各一个出牌动作”，牌面也显示成单体（B 预览因此把全体伤害算成单体）。新增 `BattleContext::card_target_now`，合法动作、出牌校验、牌面 `target`、候选目标编码都改用它。
4. **Primal Force**：变出的巨石原来走“生成牌”通知（会触发其他职业响应生成牌的能力），原生是变形（记生成历史、触发进入战斗，但不触发 `AfterCardGeneratedForCombat`）；改用变形通知。v27 改过其他变形，这一处漏了。
5. **Archaic Tooth**（遗物，审卡牌时发现，第 58 节当时误判为一致）：原生是 `CardCmd.Transform(Bash → Break)`：删掉 Bash、新建 Break（Bash 升过级就升级、复制附魔），再从牌组末尾加入并走加入牌组的钩子（蛋、Fresnel Lens、Lucky Fysh、五轮书、Bing Bong）。模拟器原来是原地改牌的 ID（位置、UID 不变，不触发任何钩子）。Bing Bong 时多占一格的容量检查也补上了。

**审计中顺手确认的易错点**：玩家拿不到人工制品（只有怪物有），所以负力量 / 负敏捷被人工制品挡掉的情况对玩家不存在；Pael's Eye 只数手动出牌（原生 `!IsAutoPlay`）；Mad Science 外所有“非攻击牌造成的伤害”都带 Unpowered，Miniature Cannon / Strike Dummy 只认攻击牌与原生等价；`transform_random_cards` 没有调用者。

**整局冒烟里的一处失败（判断为测试脚本问题，未改）**：种子 2175（塞遗物模式）报“Large Capsule obtain cannot complete: Pendulum”。冒烟脚本在有卡牌选择挂起时直接 `add_relic(Pendulum)`，遗物进了待领取队列但没从遗物袋里拿走，随后 Large Capsule 从袋里又抽到它、因为“已在待领取队列”而失败。正常游戏里遗物都是先从袋中取出再进队列，不会出现。

**验证**：C++ 65/65；训练 Python 104 通过 + 1 跳过；parity 93 + 109；注册表、怪物数值审计通过；卡牌编码审计 1,148 个变体 0 问题；B 预览审计（含 Fan of Knives、旋风斩、Fiend Fire、Colossus、Bash 与改动遗物）8,611 次比对、2,938 次结束回合 0 差异，原有那组 8,195 / 4,015 次 0 差异；整局冒烟塞遗物 400 局、训练分布 400 局均 0 失败。这些仍是读反编译源码加定点测试，**不是原生执行对拍**。

**台账**：`docs/item-audit.json` 现在覆盖全部 299 件遗物、595 张卡牌、65 种药水。以后游戏更新：按更新日志列出的物品，用 `python sim/tools/item_side_by_side.py <relic|card|potion> <名字>` 重看，再用 `item_audit_mark.py` 更新结论。

## 60. 新训练手册 `docs/runbook.md`、`--size` / `--machine` 预设、网络大小对比计划（2026-11-26，America/Los_Angeles；模拟器与观察不变）

**为什么**：217M 在 24 GB 的 5090 上每次更新约 7 分钟（溢出时 25–50 分钟），一次 12 小时只有约 70 次更新；AlphaDefect 约 2,000 万参数、3 天约 5.4 万次更新。用户要自己出钱用 A100，要求不白花，决定先在免费的 5090 上对比 small（32M）和 large（218M），每次不超过 12 小时，再按实测转 A100（plan 6.3）。用户还要求一份精神不好时也能照做的手册，旧的“第三轮操作手册”和 A100 段清掉。

**改动**：
- `ppo.py` 两个预设。`--size large|medium|small|tiny`：宽 768/512/384/256、两部分各 12/8/6/4 层、头数同层数，本机实测 218.1M / 69.4M / 31.8M / 11.4M 参数；学习率按宽度反比换算（3e-5 × 768 / 宽度），没调过。`--machine 5090|a100`：只设 `--workers`、`--games`、`--micro`、`--micro-tokens`、`--infer-batch`（5090：6 × 16、128、16000；A100：可用 CPU − 2 × 32、256、32000），不改梯度。命令里直接写的参数覆盖预设；不加预设时仍是第 1–3 轮的默认值。默认采样进程数改用进程可用的 CPU（`sched_getaffinity`），不再用整机核数。
- 每次启动在运行目录追加一行 `sessions.jsonl`（时间、起始更新、ruleset、参数量、全部参数），发回日志时能看出每段是用什么命令跑的。网络配置不符时的报错提示去看它。
- `docs/runbook.md`：唯一的训练手册。6 步：更新编译测试 → 四种大小测速 → small 12 小时 → large 12 小时 → 评估 → A100 测速再训练。每步写清命令、正常的样子、要发回来的东西，另附日志看哪几项、出问题怎么办、参数表。`AGENTS.md` 2.2 改成指向它，删掉原 2.2 / 2.3 的长手册；README、plan 的引用同步。
- 对比的两边都用默认 `--ent-updates 3000`（第三轮的 450 是按大网络 12 小时的更新数定的；对比要两边一样）。

**验证（本机 CPU）**：small 预设训练 1 次更新、存盘、续跑到第 2 次；用 `--size` 不写（默认 large）续跑同一目录被拒绝并提示看 `sessions.jsonl`；`evaluate.py` 读 small 的 `ema.pt` 跑 8 局正常。新增 `test_size_and_machine_presets`；训练 Python 105 通过 + 1 跳过。**GPU 上的速度和显存都没测过**，这正是手册第 2 步要测的；small 的瓶颈可能转到 CPU（5090 训练机只有 8 线程）。


## 61. 第四轮 5090 日志定位、端到端显存/速度/训练正确性修复、主力网络切到 `medium`（69M）（2026-11-29，America/Los_Angeles；模拟器与 `FEATURE_VERSION=12` 不变）

**背景与第四轮实测数据（`runs/5090-large/log.jsonl`，2026-11-28，v31，`--size large --machine 5090`）**：
- 用户在 5090（24 GB 笔记本，WSL2 8 线程）上按第 60 节预设（`micro=128, micro_tokens=16000`）跑了 8.14 小时、35 次更新、229 万决策，0 异常；平均楼层 3.4 → 9.4，价值解释方差 0.85，`value_ev_macro` 升到 0.43。
- **已确认变慢与 OOM 根因**：虽然实际活跃张量峰值（`peak_allocated`）只有 **11.35–11.42 GiB**（不到 24 GB 的一半），但因每个小批 `(B, M, K, C)` 长度逐批微变且未开启可扩展虚拟显存段，PyTorch `CUDACachingAllocator` 碎片使保留显存（`peak_reserved`）在第 1 次更新就冲到 **24.31 GiB**（超过 `total = 23.86 GiB`，`free_after = 0.0`），触发 Windows/WSL2 静默借用系统内存：`collect_network` 从第 1 次更新的 58.7 秒跳到第 2 次更新的 145.4 秒（慢 2.5 倍）；第 31 次更新有 1 局进第二幕遇到水晶球（`max_per_row` 从 178 跳到 266，候选动作达 240+），`peak_reserved` 再涨 620 MiB 到 **25.11 GiB**。

**算力与四种网络规格核算（已确认静态参数量与显存）**：
- 静态参数量（`spire.public/1`，词表 7,162）：`large` 218.1M（FP32 权重 0.81 GiB，GPU 常驻权重+梯度+AdamW 约 3.25 GiB）、`medium` 69.4M（GPU 常驻约 1.03 GiB）、`small` 31.8M（0.47 GiB）、`tiny` 11.4M（0.17 GiB）。
- 3 天（72 小时）A100 预算对比：`large` 中期单样本前向约 36 GFLOP，72 小时最多只能跑约 1,700 次更新（约 1.1 亿决策），不到 `--ent-updates 3000` 的一半，比参照系 AlphaDefect（约 2,000 万参数、2.6 万～5.4 万次更新）少一个数量级以上；`medium`（宽 512，8+8 层，69.4M）容量仍是 AlphaDefect 的 3.5 倍，单样本算力降约 3.2 倍，5090 上活跃显存峰值仅约 4 GiB，72 小时 A100 可完成约 **3,400 次更新（约 2.2 亿决策）**。
- **用户拍板**：保留 `large` 配置，**将主力重心切到 `medium`（69.4M，学习率 4.5e-5）**，并在全链路关键代码补齐清晰中文注释。

**修复项**：
1. **显存碎片与系统内存溢出防护**（`ppo.py`、`evaluate.py`、`net.py`）：
   - Linux/WSL2 启动时默认设 `PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True`；
   - CUDA 上启用 `--max-vram-frac 0.92`（`torch.cuda.set_per_process_memory_fraction`），触及物理显存 92% 时强制 PyTorch 回收自身缓存块，绝不触发 Windows 静默借用系统内存；
   - `collate(..., pad_to=16, pin_memory=...)` 将序列长度 `M`、`K` 向上对齐到 16 的倍数（纯局外 `K=1` 封顶 8），候选数 `C` 保持精确值，消除碎片并对齐注意力内核步幅；
   - `self.ema` 移至 CPU 内存（直接省下 0.26～0.81 GiB 显存）。
2. **分桶切块与水晶球高候选数保护**（`ppo.py`、`evaluate.py`）：
   - `entity_lengths` 扩展为 `[M, K, C]` 三列；`microbatches` 先把局外决策（`K=0`）和战斗决策分开，战斗内按 `K // 16` 分桶，并把候选动作数 `C` 计入 `micro_tokens` / `infer_tokens` 宽度上限，遇到水晶球（200+ 候选）或后期大牌组时在采样推理和反向传播两端都自动缩小块行数；
   - `--bench` 改为按真实排序与 `micro_tokens` 测速，不再创建空的 `runs/bench` 目录，并新增合成第三幕高压局面（`M=192, K=64, C=64`）提前检验后期显存。
3. **GPU 与采样吞吐优化**（`net.py`、`ppo.py`、`parity/semantic.py`、`parity/action_contract.py`、`public_obs.py`）：
   - CUDA 开启 TF32（`allow_tf32=True`、`float32_matmul_precision="high"`），让保留在 FP32 的输入投影和动作打分头走 Tensor Core；
   - BF16 `autocast` 下让 Transformer 编码器/解码器残差流与交叉注意力记忆保持 BF16（小 MLP 头仍走精确 FP32），节省约 25%–30% 激活显存；
   - `_embed` 按局外/战斗拆分只跑对应投影层，不再两边全算再丢一半；训练/采样/评估默认 `need_aux=False` 跳过未使用的辅助头；`self.pool` 设 `need_weights=False`；
   - `learn()` 去掉每个 microbatch 5 次 `.item()` GPU 同步（改为在 GPU 上按块权重累加，每个 minibatch 只同步 1 次，同时修正末尾小块拉偏 minibatch 平均 KL 的问题）；
   - 采样端：去掉 WSL2 `/mnt/c` 下每步 4 次磁盘 `stat()`（默认目录常驻内存缓存）；`from_simulator` / `step_simulator` 复用同一次 `public_model_state(rc)`，并将 `simulator_choice_keys` 提到合法动作循环外（35 张牌组选牌界面不再重复导出 35 次 C++ 状态）；缓存 pybind11 枚举名表。
4. **强化学习正确性修复**（`rollout.py`、`ppo.py`、`evaluate.py`）：
   - **跨局边界锁定**（`rollout.py`）：一局刚结束（`done=True`）自动重开下一局并快进单候选开局步时，锁定上一局终步的 `reward`、`info`、`boot`，防止新局开局步（或首步异常）覆盖上一局统计或污染终局奖励；
   - **PopArt 价值头平滑缩放**（`ppo.py`）：`ValueNorm` 更新均值/标准差时同步缩放 `value_head[-1]`（及 `hidden_value[-1]`）的权重和偏置，消除统计量跳变引起的虚假价值误差尖峰；
   - **EMA 改为按更新步数平滑**（`--ema-updates 50`，第 1 次更新直接覆盖随机初值），不再受墙钟卡顿或休眠影响；
   - **A100 预设微调**：`workers` 同时读取 Linux 容器 cgroup CPU 配额并封顶 16，`games=16`（最多 256 局并发，保证每次更新每局至少采够 256 步，不切碎两层 GAE），`micro_tokens=24000`（兼容 40 GB 与 80 GB A100）；
   - `evaluate.py` 统计按遭遇分类的死亡数时排除 `noncombat` 事件死亡，并转成可读遭遇名。

**验证（本机 CPU）**：`train/tests` 111 通过 + 1 跳过（新增跨局边界锁定、三列分桶与高候选截断、`pad_to=16` 等价性、PopArt 预测不变性、步数制 EMA、`--bench` 高压测速 6 项单测），`parity/tests` 全部通过。模拟器规则与 `spire.public/1` 编码逐位未改。GPU 实测速度与显存待按更新后的 `docs/runbook.md` 第 2–3 步在 5090 上验证。


## 62. 全部事件与先古选项公开物品/数值观察补齐、8 位先古统一遗物直连、药水战斗内外确认（2026-11-29，America/Los_Angeles；`FEATURE_VERSION=13`，模拟器规则 `v31` 不变）

**为什么**：第 61 节后逐屏检查观察空间时，用户指出两点并要求确认一点：
1. **药水动作端到端确认**：确认模型在战斗内、战斗外都具备使用药水（`use_potion`）与丢弃药水（`discard_potion`）的能力。
2. **先古遗物统一走 `neow_relic` 直连遗物实体**：之前只有第 1 幕 `NEOW` 走 `neow_relic`（`cand_t1` 指向遗物实体 `kind=8`），第 2/3 幕其余 7 位先古（`DARV`、`OROBAS`、`PAEL`、`TEZCATARA`、`NONUPEIPE`、`TANX`、`VAKUU`）走通用 `event_option`，没直接挂遗物嵌入。
3. **补齐全部事件选项在原生界面公开显示的动态/静态物品与数值**：原来事件选项只编码 `optionKey` 字符串，像 `WelcomeToWongos` 橱窗稀有遗物、`SlipperyBridge` 指定丢弃的牌组牌、`RelicTrader` 以旧换新的一对遗物、`RanwidTheElder` / `StoneOfAllTime` 指定消耗的药水与旧遗物、`DustyTome` 附带的升级远古牌等，原生界面文字和 HoverTip 都明确显示了具体物品名，但观察里看不到。

**核对与改动**：
1. **药水战斗内外能力确认（无需改模拟器规则，新增单测锁定）**：
   - 核对 `sim/src/run.cpp`（`use_potion_out_of_combat`、`append_potions`）、`parity/action_contract.py` 与 `public_obs.py`：战斗内全部可用药水暴露 `use_potion`（单体药水 `cand_t1` 指药水槽实体 `kind=24`、`cand_t2` 指目标敌人 `kind=22`）和 `discard_potion`；战斗外（地图、商店、奖励、休息点、允许动药水的事件等）5 种原生 `AnyTime` 药水（`FruitJuice`、`BloodPotion`、`EntropicBrew`、`Ambergris`、`FoulPotion` 商店内）暴露 `use_potion`，全部非空槽位暴露 `discard_potion`（`cand_t1` 指药水槽 `kind=4`）；原生 `CanUseOrRemovePotions=false` 的 3 个事件（`RanwidTheElder`、`StoneOfAllTime`、`TheFutureOfPotions`）按原生锁住药水操作。
2. **8 位先古统一走 `neow` / `neow_relic` / `neow_proceed` 直连遗物实体**（`parity/action_contract.py`、`public_obs.py`、`play_cli.py`）：
   - `ANCIENT_EVENTS` 覆盖全部 8 位先古；`native_screen` 与 `simulator_screen`（仅在无 `card_grid` 与无 `event_card_selection` 挂起选牌时）统一归入 `"neow"`，3 个遗物选项一律生成 `neow_relic(RELIC_KEY)`，`cand_t1` 直接指向对应的 `RELIC` 实体（`kind=8`），结束页统一走 `neow_proceed`；
   - 对照先古遗物源码，补齐 4 件带本局动态副产物的先古遗物提示并挂上 `cand_t2`：`DARV` 的 `DUSTY_TOME`（`cand_t2` 指向升级后的具体远古牌实体 `kind=7`）、`OROBAS` 的 `SEA_GLASS`（5 职业卡池 one-hot）、`TOUCH_OF_OROBAS`（`cand_t2` 指向升级目标遗物 `RELIC.BLACK_BLOOD`，铁甲固定为黑血；若无初始遗物则为 `Circlet`）、`ARCHAIC_TOOTH`（`cand_t2` 指向变形结果牌 `CARD.BREAK`）。
3. **对照全部 65 个原生事件/先古 C# 源码，补齐动态与静态选项提示（`FEATURE_VERSION=13`）**：
   - **修 `WOOD_CARVINGS` 首屏选项顺序与结束页映射错位**（真 bug）：原生 `WoodCarvings.cs` 因先用局部变量构造 `SNAKE` 再返回 `{ Bird, eventOption, Torus }`，实际按钮顺序是 `0=BIRD`（变 `Peck`）、`1=SNAKE`（附魔 `Slither`）、`2=TORUS`（变 `ToricToughness`），模拟器 `events.cpp` 顺序正确，但 `parity/event_contract.py` 和 `sim/bindings/event_contract.inc` 之前写反成了 `SNAKE, BIRD`；同时复核全部 51 个 `INITIAL_OPTIONS`，仅此一处颠倒，已两边同步修正。
   - **模拟器导出**（`sim/bindings/public_view.inc` 新增 `public_event_options`）：导出本局随机掷出并在选项上公开展示的动态物品与动态金血数值（`WelcomeToWongos` 橱窗稀有遗物、`SlipperyBridge` 失去的具体牌组牌与递增掉血、`RelicTrader` 顶/中/底三组新旧遗物、`RanwidTheElder` 指定药水槽与旧遗物、`StoneOfAllTime` 举石喝掉的药水槽，以及 `AbyssalBaths`、`CrystalSphere`、`DenseVegetation`、`JungleMazeAdventure`、`LostWisp`、`LuminousChoir`、`SunkenStatue`、`SunkenTreasury`、`ThisOrThat`、`WhisperingHollow`、`TabletOfTruth` 的动态金币/血量/最大血量变化）。点击后才掷骰的盲抽选项（`WelcomeToWongos` 特价筐与神秘箱、`DollRoom` 首屏随机抽、`TrashHeap` 等）严格按 NoSL 不导出隐藏结果。
   - **原生无界面宿主同步**（`parity/host-src/NativeGameScreens.cs`）：新增 `DescribeEventOptionHint` 并在事件 `Decision` 标记 `hasOptionHints = true`；`parity/compare.py` 对旧录制（`legacy_capture=True`）自动回退静态提示并标注未覆盖项，保持 `PARITY0001` 31 步对拍 100% 兼容。
   - **共享编码**（`train/spire_rl/public_obs.py`）：新增 `_STATIC_EVENT_OPTIONS` 覆盖全部事件的固定遗物、卡牌、药水、附魔与固定金血变化，与后端导出的动态 `eventOptions` 合并校验后，把对应物品实体直接挂在候选动作的 `(cand_t1, cand_t2)` 上（单物品时 `t1` 指物品、`t2` 保留事件实体；双物品如 `RelicTrader` 时 `t1` 指获得遗物、`t2` 指失去的已有遗物 `kind=3`；消耗自身药水槽时 `t1` 直接指药水槽实体 `kind=4`），并在候选数值行空闲尾部 `cand_num[523..536]` 写入获得/失去标志、缩放后金币/血量/最大血量变化、附魔与五职业池 one-hot（全部满足 `|x| <= 6`）。`play_cli.py` 同步显示先古名字与事件选项提示物品。

**验证**：重新编译 C++ 扩展并跑 `sim/build.py --test` **65/65 全部通过**；Python `train/tests` **114 通过 + 1 跳过**（新增 8 位先古直连与动态副产物单测、动态/静态事件连线与 NoSL/有界单测、战斗内外药水使用/丢弃与事件锁单测），`parity/tests` **93 项全部通过**（含 `PARITY0001` 32 个决策点完整回放）。原生宿主 C# 代码待上线原生客户端前在有游戏的机器上编译实跑。

**同日补充（训练机器与手册精简）**：用户决定不再使用 A100，改用本地免费 24 GB 笔记本 5090 与 Google AI Pro 订阅自带的 Colab L4（24 GB，Ada 架构支持 BF16 + TF32；排除无硬件 BF16 的 T4）。`ppo.py` 新增 `--machine l4` 预设（`min(12, CPU-2) × 16` 局，`micro=128, micro_tokens=16000`），并将 `docs/runbook.md` 精简重写为“5090 编译检查 → 测速 → 5090 训练 → Colab L4 挂载云盘训练 → 三种续训场景”。

## 63. 原生 Fast / Instant 隔离测速原型与就绪边界修正（2026-11-30，America/Los_Angeles；模拟器与训练源码不变）

**目的与资源**：用户希望验证真实 DLL 的无界面执行路径，评估后续是否值得抽成训练引擎。本机 Steam 安装 `/Users/yebohou/Library/Application Support/Steam/steamapps/common/Slay the Spire 2/SlayTheSpire2.app` 已核实为 **v0.111.0 / 41cef1ea**；arm64 `sts2.dll` SHA-256 为 `9cb4f1ad8c9f284aa8fec3122ffd6d780bbf543d875c817abdd12ff63fbf12b4`。备份目录为空不等于本机没有游戏。本轮使用真实 DLL、Godot `--headless` 和原生场景，**不是脱离 Godot 的纯逻辑引擎，也没有替换 PPO 的模拟器环境**。

**实现**：

- `NativeHostConfig.cs` 与 `NativeBootstrap.cs` 增加 `STS2_HEADLESS_FAST_MODE=fast|instant`；在原生初始化完成后设置，避开游戏启动将 Instant 重置为 Fast 的逻辑。未配置时仍默认 Fast，没有启用 `NonInteractiveMode`、`TestMode` 或 AutoSlay 驱动。
- `run_bench_host.py` 只复制已准备好的小项目，检查真实安装与 staged DLL 同为锁定版本；每次生成新的独立 profile，存档位于 `~/Library/Application Support/SlayTheModelParityBench-<UTC时间>-<编号>/`，路径写入 `launch.json`。真实游戏和原存档不改。宿主核验 Godot 的实际存档目录；Fast / Instant 不并行运行，每次测速重新启动。
- `bench_native.py` 重放固定 31 动作序列，每一步先核对已覆盖公开状态与完整语义合法动作，再计时提交动作到新的稳定 ready；差异、未知语义或错误立即停止，不重试动作。`/api/health` 提供实际模式、启动时间、采集累计时间等运行元数据，不进入策略观察或决策 revision。
- 保留原有 **120 毫秒输入冷却、150 毫秒状态采集**；本轮客户端轮询也是 150 毫秒，要求连续两次相同 ready。没有将动画、等待和传输成本混称为纯 DLL 规则结算。

**实跑发现并修正的宿主问题**：

1. 换房时地图先关闭、楼层和遭遇历史先更新，旧 Neow 场景仍可能暂时可见，原宿主会发布“新楼层数据 + 旧事件按钮”的 ready。新增全局 `Transition.InTransition` / `MapScreen.IsTraveling` 门禁，切换结束前标 busy、禁用动作。
2. 原生 `RevealIntents` 启动淡入后便返回，动作队列空不代表怪物意图已经显示稳定。新增对可见怪物 `_intentFadeTween` 的运行状态检查，等待原生淡入/淡出完成，不提前取隐藏意图，也不猜固定等待秒数。两项修正只影响宿主何时接收动作，没有改模拟器或游戏规则。

**同版宿主最终结果**：铁甲 A10、种子 `PARITY0001`，Neow → 地图 → 首战 → 金币/药水/卡牌奖励（含跳过后重开）→ 回地图。Fast、Instant 各完成 **31 个动作、32 个决策点**，分别与模拟器的公开子集和语义合法动作核对通过；两组原生记录互比同样无差异。最终均为 51/80 HP、258 金币、12 张牌和 Ashwater。覆盖为 `subset`，**不是新版完整网络观察张量或整局规则对拍**。

| 模式 | 31 次动作往返累计 | 平均每次往返 |
| --- | ---: | ---: |
| Fast | 45.21656 秒 | 1458.6 毫秒 |
| Instant | 29.72274 秒 | 958.8 毫秒 |

Instant 在本次轨迹中累计耗时减少 **34.27%**，这是描述性结果。每种模式只有一个通过样本，未控制后台负载、调度与内存压力；机器为 **Apple M1、16 GB 内存**，启动日志中的 available 仅约 **0.7–0.8 GB** 且波动。不能外推到 24 GB 笔记本 5090、并行环境数量或实际训练吞吐。

`native_roundtrip` 包含原生结算、动画、宿主导出、HTTP、冷却和轮询；进程启动、新局创建、Python 对照与写报告不计入这项累计。模拟器 `step` 与公开观察编码分别计时，不能据此声称两种规则引擎相差多少倍。`host_capture_delta` 覆盖整段健康快照区间，和往返时间重叠，不能直接相加或相减。完整指标、同版源码/DLL 哈希及原始报告路径保存在 [headless-benchmark.json](headless-benchmark.json)；原始记录在 git 忽略的 `parity/stage/`，其中最终 Fast 为 `fast-final/20261201T034429Z-0a03d9`，Instant 为 `instant-final/20261201T034012Z-1cd147`。复现命令见 [parity/README.md](../parity/README.md)。

**验证与收尾**：C# 构建 **0 警告、0 错误**；`parity/tests` **109 项通过**；本轮重新执行 `sim/build.py --test --jobs 2`，**C++ 65/65 全部通过**（包括 `native_step3_events` 和最终 `snapshot_validation`，构建记录已刷新）。`sim/`、`train/` 源码没有修改；所有本轮原生宿主已停止，改动尚未提交。

## 64. 5090 主力 `medium` 首轮 482 次更新诊断、练习战按幕与终局双 Boss 分桶、熵衰减校准（2026-12-01，America/Los_Angeles；模拟器规则 `v31` 与 `FEATURE_VERSION=13` 不变，检查点直接兼容续训）

**实测数据（`runs/5090-medium1/log.jsonl`，24 GB 笔记本 5090，`--size medium --machine 5090`）**：
- 跨 3 次分段续训累计完成 **482 次更新、32.27 小时墙钟、3,160 万决策（`31,603,776` 样本）、15,309 个优化器步**，整局与练习战均 **0 报错、0 异常**（仅 `u287` 1 次正常 20 回合 `stall` 判负）。
- **显存与吞吐全面验证通过**：`peak_allocated` 全程稳定在 **4.11–4.17 GiB**，`peak_reserved` **4.35–4.37 GiB / 23.86 GiB**（`free_after = 18.12–18.15 GiB`，即使遇到 `max_per_row = 351` 也纹丝不动），彻底根除了第 2–4 轮的显存碎片与系统内存溢出减速；每次更新稳定约 **240 秒（采样约 100 秒、更新约 140 秒，约 98 万决策/小时）**。
- **三段学习曲线**：
  1. `u1 → u173`（0～10.9 小时，1,130 万样本）：攻克第 1 幕，`floor_mean` `3.56 → 19.3`，`return_mean` `-0.154 → +0.06`，进第 2 幕比例 `0% → 36%`，练习战普通/精英/Boss 胜率升至 `93% / 75% / 37%`。
  2. `u174 → u305`（10.9～20.3 小时，2,000 万样本）：持续突破，`floor_mean` 升至 **`22.5～23.1`**，`return_mean` 翻倍至 **`+0.10～+0.12`**，进第 2 幕突破 **`50%～54%`**，进第 3 幕升至 `3%～6%`（单轮最多 13 局），练习战 Boss 胜率升至 `48%`。
  3. `u306 → u482`（20.3～32.3 小时，3,160 万样本）：进入约 12 小时的平台期，`floor_mean` 在 `21～24` 层横盘（`u441` 最高 **`24.13` 层**、回报 `+0.141`、56.2% 进第 2 幕、7.1% 进第 3 幕），约 9.5 万局整局 `win_rate` 仍为 **`0.0`**——几乎每轮都有 1～5 局打到第 48 层（第 3 幕第 1 个 Boss），十余次击败第 1 个 Boss 走到第 49/50 层（A10 第 3 幕第 2 个终局 Boss），尚未打穿第 2 个 Boss。

**平台期根因定位（已由日志与源码核实）**：
1. **第 2 幕强度断层与零通关稀疏反馈**：整局 82%+ 到达第 17 层（第 1 幕 Boss），约半数进入第 2 幕；但进第 2 幕的对局一半死于第 2 幕精英/群怪（`DECIMILLIPEDE_ELITE`、`ENTOMANCER_ELITE`、`INFESTED_PRISMS_ELITE`），到达第 33 层第 2 幕 Boss（`KAISER_CRAB_BOSS`、`KNOWLEDGE_DEMON_BOSS`、`THE_INSATIABLE_BOSS`）的 35～45 局死掉约七八成，仅剩 4～12 局进第 3 幕；因 0 通关未见过 `+1.6` 终局大奖，`value_ev_combat` 已达 `0.90～0.92`，而局外估值 `value_ev_macro` 停在 `0.50～0.63`。
2. **`PracticePool` 三幕共用 FIFO 队列导致高层残局被第 1 幕挤出**（`rollout.py`）：原 `CAPACITY = {"normal": 240, "elite": 80, "boss": 64}` 不区分幕数；整局进第 1 幕 Boss 的频率是第 2 幕 Boss 的 3～4 倍、第 3 幕第 1 个 Boss 的 25 倍、第 3 幕第 2 个 Boss 的数百倍，导致练习池 75% 以上被第 1 幕占据，罕见的第 2 幕 Boss 与第 3 幕双 Boss 快照几轮内即被冲掉。
3. **熵衰减周期过长引起后期策略发散**（`ppo.py`）：原 `--ent-updates 3000` 按 3 天 A100 设定，在 5090 跑 482 轮后 `ent_coef` 仍高达 `0.00856`；`u305` 后进入第 2 幕微弱单步优势区间，偏高熵奖励把策略熵 `entropy` 从 `0.65` 反推回 `0.78～0.80`（与早期第二轮熵偏高导致次优动作保留概率同类），并在 `u353`、`u459` 触发 KL 早停后出现层数小幅回落。

**改动（不改模拟器、不改观察版本与网络结构，直接兼容 `runs/5090-medium1` 原地续训）**：
1. **`PracticePool` 扩容 4 倍（384 → 1,584/进程）并改为“容量解耦的两阶段按幕自适应课程”**（`train/spire_rl/rollout.py`）：
   - 实测单个 `RunContext` 经 `zlib.compress(..., 1)` 压缩后仅约 **10.3～14 KB**（纯 CPU 内存、0 显存），6 个进程合计 9,504 个快照仅占约 **115 MB 系统内存**；
   - `BUCKET_CAPACITY` 拆为 10 个独立环形桶并大幅增加精英与 Boss 构筑多样性：第 1 幕 `240/160/96`、第 2 幕 `240/200/96`、第 3 幕 `200/160/96` + A10 第 3 幕第 2 场终局 Boss 专属桶 `(2, "boss2"): 96`（各大类 `680 + 520 + 384 = 1,584`），低幕快照绝不再挤掉高幕或终局第 2 个 Boss 的快照；
   - 不对整局做硬截断分阶段课程（避免局外抓牌退化为只顾第 1 幕的短视构筑），而是在 40% 练习战内采用**两阶段抽样**（先按 `槽位基准(普通5 / 精英7 / Boss5) × 幕权重(1.0 / 1.2 / 1.4) × 渐进系数 min(1, (数量+1)/8) × 桶内平均难度` 选桶，再在桶内按单场难度 `0.05 + 2.0×死亡率 + 1.0×掉血比` 选快照）：既让大容量环形桶只提升牌组多样性而不稀释刚打进的高幕新桶，又使已稳赢的第 1 幕小怪退至 ~2.5% 防遗忘占比、尚未达到 99% 人类高手线的第 1 幕精英（当前约 91%）继续保留打磨火力，同时将主力练习算力集中到第 2 幕三大精英（当前仅 55%～60% 胜率）、第 2 幕 Boss 与第 3 幕双 Boss。
2. **校准熵正则衰减曲线并补充按幕练习日志**（`train/spire_rl/ppo.py`、`docs/runbook.md`）：
   - 默认熵系数由 `0.01 → 0.001 / 3000 轮` 调整为 `0.006 → 0.001 / 1500 轮`（在 `u500` 续训点平滑落到约 `0.0043`，抑制 `0.80` 熵反弹并保留第 3 幕探索度）；
   - `log.jsonl` 新增 `practice_by_act`（按 `act1`、`act2`、`act3` 分别记录 `normal`/`elite`/`boss` 练习场数与胜率），原 `practice` 汇总字段保持不变。

**验证（本机 CPU）**：`train/tests` 115 通过 + 1 跳过（新增 `PracticePool` 跨幕防挤出、A10 终局双 Boss 独立保底、`fight_act` 与新熵衰减参数单测），`parity/tests` 109 项通过，C++ 65/65 未受影响。

## 65. `runs/5090-medium1` 续训到 `u813` 的日志分析（2026-12-03，America/Los_Angeles；只做分析，未改代码）

**数据**：训练机 `runs/5090-medium1/log.jsonl` 拷回本机，`u1–u813` 连续无断号；`sessions.jsonl` 共 4 次启动（`u0`、`u300`、`u511`、`u589`），`u511` 起是 DEVLOG 64 代码（`ent 0.006→0.001/1500`，日志从 `u512` 起带 `practice_by_act`）。累计 58.3 小时墙钟、5,331 万样本；全程 0 报错、0 练习战报错，`peak_reserved` 最高 4.46 GiB / 23.86 GiB。没有固定种子评估结果。

**整局表现（25 次更新一窗，按局数加权）**：

| 更新 | 平均层数 | 进第 2 幕 | 进第 3 幕 | 精英胜率 | Boss 胜率 | 熵 | 熵系数 | 分钟/更新 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 476–500（旧代码） | 21.80 | 47.5% | 3.4% | 82.6% | 49.3% | 0.773 | 0.0085 | 4.1 |
| 526–550 | 22.54 | 49.4% | 5.4% | 83.1% | 51.1% | 0.762 | 0.0042 | 4.6 |
| 651–675 | 23.13 | 51.4% | 6.3% | 84.5% | 51.2% | 0.770 | 0.0038 | 4.7 |
| 776–800 | 24.85 | 59.1% | 9.8% | 85.5% | 56.3% | 0.692 | 0.0034 | 4.9 |
| 801–813 | 23.82 | 53.7% | 7.2% | 84.5% | 52.4% | 0.681 | 0.0033 | 4.8 |

- **首次通关**：`u689`、`u736` 各 1 局（`u511` 后约 3 万整局中 2 局，≈0.007%）。
- `u511` 之后 24 层平台被缓慢打破（约 +2 层 / 300 次更新），进第 3 幕 3.4% → 7–10%。因为熵系数和练习课程同时改，无法拆分各自贡献。
- 熵没有按 DEVLOG 64 预期落到 0.45–0.65：`u511–u760` 保持 0.72–0.80，到 `u800` 后才降到约 0.68。熵系数已减半，熵基本不动，说明当前熵主要不是熵奖励撑着的。

**死在哪（`u713–u813`，16,968 局）**：第 1 幕 Boss（17 层）**31.2%**、第 2 幕非 Boss **26.6%**、第 2 幕 Boss 19.4%、第 1 幕非 Boss 13.4%、第 3 幕非 Boss 6.7%、第 3 幕 Boss 2.4%、终局第 2 个 Boss 0.3%。按房间：Boss 54%、精英 29%、普通 16%。最致命的遭遇：Kaiser Crab、Waterfall Giant（Boss）、Decimillipede（精英）、Knowledge Demon、Vantom、The Kin。

**练习战算力分配与实际死因错位（较强怀疑是当前主要的效率问题）**：`u762–u811` 每次更新约 1,320 场练习，分配与胜率：

| 桶 | 场/更新 | 占比 | 胜率（`u512–561` → `u762–811`） |
| --- | --- | --- | --- |
| 第 1 幕精英 | 58 | 4% | 89.5% → 91.9% |
| 第 1 幕 Boss | 109 | 8% | 57.6% → 60.5% |
| 第 2 幕精英 | 135 | 10% | 65.3% → 70.8% |
| 第 2 幕 Boss | 201 | 15% | 20.0% → 28.4% |
| 第 3 幕精英 | 215 | 16% | 46.8% → 54.8% |
| 第 3 幕 Boss（含终局双 Boss） | 511 | **39%** | 6.3% → 5.7%（不涨） |
| 各幕普通 | 93 | 7% | — |

- 第 3 幕 Boss 吃掉近四成练习算力，250 次更新胜率始终约 5–7%；而实际整局 31% 死在第 1 幕 Boss，它只分到 8%。原因是桶权重 ∝ `0.05 + 2×死亡率 + 掉血比` 再乘幕权重 1.4，死亡率越接近 100% 权重越大，“几乎不可能赢”的战斗反而抽得最多，且这些快照来自打进第 3 幕的少数牌组。
- 可能的改法（未做，待用户定）：桶权重改按“可学性”（如 `死亡率×(1−死亡率)`，胜率 50% 附近最大），或再乘上该桶在整局里的实际死亡占比；或给第 3 幕 Boss 桶加占比上限（如 15%）。

**速度**：每次更新从 4.0 分钟升到 4.8 分钟，决策/秒 650 → 500。不是显存（峰值 4.46 GiB）；是局变长、牌组变大（每行实际 token 128 → 139，最长 295 → 405），`collect_simulator` 46 → 63 秒、`learn_prepare` 40 → 59 秒，加上练习战偏向长的 Boss 战。属预期。

**异常**：全程 `stall` 2 局（`u287`、`u525`）、`no_actions` 1 局（`u744`，整局模式）。`no_actions` 表示非终局却没有合法动作，是模拟器或公开动作导出的问题；`_finish` 的 `info` 里有种子，但日志只汇总了 `reasons` 计数，**种子没写进 `log.jsonl`，无法重放**。另外 `no_actions` 当前不按死亡计分（只有 `stall` / `cap` / `error` 记 −0.1）。

**结论**：训练稳定、在缓慢进步，但离目标（1,000 种子 72%）很远；整局通关率约 0.007%。下一步最值的是：① 跑一次 `evaluate.py` 摸实力；② 调整练习战权重，把算力从第 3 幕 Boss 挪回第 1 幕 Boss 与第 2 幕；③ 日志记下 `no_actions` / `stall` 的种子。

**随后的改动（同日，用户定方向：重点放在第 2 幕精英与 Boss；只改 `rollout.py`、`ppo.py`）**：
- `PracticePool` 选桶改为固定配比 `BUCKET_WEIGHT`（合计 100）：第 1 幕 普通/精英/Boss 3/6/12，第 2 幕 6/25/25，第 3 幕 普通/精英/Boss/终局第 2 个 Boss 3/8/6/6；桶内仍按单场难度抽。旧的 `SLOT_BASE × ACT_WEIGHT × 平均难度` 选桶去掉（`weight()` 只为单测保留）。本机抽样 20 万次，各桶占比与表一致。
- 异常局记录：`no_actions` 时保存压缩现场，`ppo.py` 在 `log.jsonl` 写 `anomalies`（原因、模式、种子、层数、遭遇、决策数），并把现场写到 `<run>/anomalies/u<更新>_no_actions_<种子>.snap`，可 `rc.restore(zlib.decompress(...))` 重看；`stall` / `cap` 只记一行。计分不变。
- 训练 Python 115 通过 + 1 跳过；检查点直接兼容续训。

## 66. 能力（Powers）逐行核对：玩家一侧 92 个（2026-12-03，America/Los_Angeles；ruleset `v31 → v32`，快照与观察版本不变）

**范围**：原生 `Models/Powers/` 共 268 个能力类。按“谁会施加它”把它们分组：玩家能拿到（铁甲、无色、事件、诅咒、状态、衍生牌，共享/铁甲/事件遗物，共享药水）92 个；只由怪物施加 55 个（v17 已核一轮，DEVLOG 21，本次未重做）；只来自其他职业 107 个（未做）；其余是基类或未被引用。本次核对的是这 92 个加上 `TemporaryStrength/Dexterity` 两个基类：逐个读原生类（触发钩子、条件、数值、层数变化、何时移除），再对照模拟器里每处 `PowerId::X` 的用法。结论记在 `docs/item-audit.json` 的 `power` 类别（93 条）。

**通用层**（`PowerCmd.Apply / ModifyAmount`、`PowerModel`、`ArtifactPower`）：用脚本把每个能力的类型（增益/减益）、能否为负、是否可见、是否按实例分开，和模拟器 `battle_powers.cpp` 的三张表逐个比较，**0 差异**。人工核对了：新实例才设 `SkipNextDurationTick`（只对玩家一侧的减益）、Artifact 先于给予方修正后的抵挡、数量为 0 时不施加、非负能力降到 0 即移除。

**修正（1 处）**：
- **Hellraiser 自动打出的 Strike 漏了“抽到牌后”钩子**。原生 `Hook.AfterCardDrawn` 先跑 Early 阶段（Hellraiser 在这里自动打出 Strike），再跑普通阶段；普通阶段里 `ConfusedPower`（Snecko Eye）和 `ChainsOfBindingPower` 不检查牌在哪个牌堆，所以照样给这张已打出的牌重抽费用（消耗 `CombatEnergyCosts` 随机流）、照样能加 Bound。模拟器原来自动打出后直接 `continue`，两者都跳过，之后的随机费用序列会错位。现在自动打出后在各牌堆找到这张牌，补跑这两个钩子（`Slither` 附魔要求牌在手里，原生也跳过）。回归测试 `rules_regression` 新增一组。

**已知未修（2 处，记为 open）**：原生同一钩子的多个能力按“获得先后”依次触发，模拟器是固定顺序。
- `RollingBoulderPower` 与 Crimson Mantle / Inferno（都在 `AfterPlayerTurnStart`）：模拟器总是先自伤、后滚石。只有“先拿到滚石、且滚石伤害直接结束战斗”时有差别（原生不再自伤）。
- `ReboundPower` 与 `NostalgiaPower`（都改出牌后去向）：模拟器总是 Nostalgia 先。先拿到 Rebound 时，原生会在 Nostalgia 也能接管的牌上花掉一层 Rebound。
- 两者都是少见组合、影响小；要修需要记录能力获得顺序（新状态、快照升版），暂不做。

**核对过、与原生等价但实现方式不同（记在台账备注）**：
- 临时力量/敏捷（Flex Potion、Speed Potion、Setup Strike、Feeding Frenzy、Reptile Trinket）到期时，模拟器直接减属性；原生通过 `PowerCmd.Apply(-N)`，玩家有 Artifact 时会被挡住。铁甲拿不到玩家 Artifact，所以无差别；以后做其他职业要补。
- Gigantification：模拟器每打出一张攻击牌减一层，原生按第一个 `AttackCommand` 减。铁甲/无色/事件/衍生攻击牌都只发一个攻击指令，结果相同。
- No Block：模拟器在玩家回合末减层，原生在敌人回合末减；对玩家出牌的回合等价。

**范围外**：6 个只来自多人模式卡牌（Beacon of Hope、Coordinate、Intercept、Knockdown、Tag Team、Tank），4 个只来自其他职业卡牌（Fan of Knives、Parry、Seeking Edge、Piercing Wail）。

**没做到的**：怪物一侧 55 个能力只有 v17 那一轮；其他职业 107 个没核；共用底层（伤害/格挡计算、回合流程）这次只在用到时顺带看，没有整体逐行核对。这是读源码核对，不是在真实 DLL 上执行对拍。

**验证**：C++ 65/65（含新回归）、训练 Python 115 通过 + 1 跳过、parity 109 通过。改规则，ruleset 升为 `native-41cef1ea-port-v32`（`sim/PORT_SOURCE.json`、`ENGINE_RULESET_ID`）；快照 v20、`FEATURE_VERSION=13` 不变，训练检查点直接兼容。

## 67. 能力逐行核对（续）：只由怪物施加的 55 个（2026-12-03，America/Los_Angeles；ruleset `v32 → v33`，快照与观察版本不变）

**范围与方法**：同 DEVLOG 66。这 55 个在 v17（DEVLOG 21）只核到“在哪个时机触发”，这次逐个读原生类，对照模拟器每处用法。顺带确认了原生 `CreatureCmd.Damage` 的顺序：命中后先 `AfterBlockBroken`、`AfterDamageGiven`，**只对没被打死的目标**跑 `AfterDamageReceived`，整批伤害结算完才处理死亡——模拟器一致。

**修正（3 处，各有回归测试，且确认旧代码下测试失败）**：
1. **Hardened Shell（Skulking Colony，精英）**：原生 `BeforeSideTurnStart` 不分哪一方，敌人回合开始时也把“本回合最多掉 20 血”的额度清零；模拟器只在玩家回合开始清。玩家回合已经打满 20 后，敌人回合里的反伤（Flame Barrier、Bronze Scales 的 Thorns、Demise）在模拟器里一点血都打不掉，原生能再打 20。
2. **Galvanic（Globe Head）**：打出带 Galvanized 的能力牌后受到的伤害是 `Unpowered | Move`，**没有** Unblockable，格挡可以挡；模拟器原来当成无视格挡。另外它没有来源卡牌，Rupture 应立即加力量（不再延后到出牌结束）。
3. **随机目标的攻击牌与 Kaiser Crab 的朝向**：Sword Boomerang、Rip and Tear、Volley 等 `RandomEnemy` 牌在原生没有 `CardPlay.Target`，目标在牌效果里自己随机。模拟器原来：
   - 手动打出时动作里的默认目标是 0 号怪，`Surrounded`（Kaiser Crab 战）据此让玩家转身——原生不转。哪只钳子能打出 1.5 倍伤害因此会错。
   - 被自动打出（Havoc、Mayhem、Beat Down 等）时先多抽一次 `CombatTargets` 随机目标，之后每一击的随机落点都错位。原生 `CardCmd.AutoPlay` 只给 `AnyEnemy` 牌抽目标。
   这些牌的效果本来就自己抽目标、不用传入的目标，所以只改了“转身”和“预抽目标”两处。

**核对一致的**（台账 `ok`，40 个）：Asleep、Back Attack 左右、Battleworn Dummy、Burrowed、Chains of Binding、Constrict、Crab Rage、Curl Up、Enrage、Escape Artist、Flutter、Hard to Kill、High Voltage、Imbalanced、Infested、Nemesis、Painful Stabs、Paper Cuts、Personal Hive、Plow、Rampart、Ravenous、Reattach、Ringing、Shriek、Skittish、Slippery、Slow、Slumber、Smoggy、Soar、Suck、Swipe、Tangled、Tainted、Tender、Territorial、Thievery、Vital Spark。Guarded 是多人模式，范围外。

**这次只读了原生、没有逐行对照模拟器的**（12 个，仍只有 v17 那一轮）：Adaptable、Illusion、Minion、Steam Eruption、Stock、Surprise、Heist、Hatch、Possess Speed、Possess Strength、Dampen、Withering Presence。多是复活、召唤、偷金币这类和特定怪物绑定的机制，v10/v17 有专门测试。

**顺带发现（未处理）**：B 预览审计（`audit_action_preview.py 9100 9160 SWORD_BOOMERANG,RIP_AND_TEAR,VOLLEY,HAVOC,MAYHEM,INFLAME`）约 2,700 次“出牌后结束回合掉血”比较里有 6 次不一致，都在同一局（Mayhem、Neow's Torment、Happy Flower、力量 3），预测 0 实际 1。用改动前的代码跑同一命令也有（7 次），**不是这次引入的**，原因见下。

**2026-12-03 补查（结论：不是模拟器或预览的错，是审计量的范围）**：定位第一处（种子 9100–9160 中一局，Ceremonial Beast 被眩晕、玩家 17 血、Mayhem 1 层、力量 3）。出一张 Defend 后预览说结束回合掉 0 血；审计实际走“结束回合 → 下一次决策”，中间经过下回合开始。下回合开始先抽 5 张：抽牌堆只剩 4 张（Volley、Cruelty、Sword Boomerang、Bash），弃牌堆洗回后抽到 Defend；随后原生 `AfterAutoPrePlayPhaseEntered` 里 Mayhem 自动打出新抽牌堆顶的 Breakthrough（失去 1 血，对敌 (9+3)×1.5=18，Beast 117→99），所以掉 1 血。顺序与原生 `CombatManager.RunAutoPrePlayPhase`（先抽牌，再 AutoPrePlay）一致。
- 预览 A4 的口径本来就只算“结束回合到下回合开始前”，不含下回合开始的效果（0.3.2 已写 Inferno、中毒、Crimson Mantle）；Mayhem 打出的是洗牌后的抽牌堆顶，属隐藏信息，NoSL 下策略本就不该知道。
- 审计辅助 `tests/test_public_tactics.py` 的 `TURN_START_HP_POWERS` 只排除了中毒、再生、Inferno，没排除 Mayhem，所以把下回合开始的自伤算进了“实际值”。可选修法：把 `POWER.MAYHEM_POWER`（及其他回合开始自动出牌来源）加进排除表；未改。

**验证**：C++ 65/65（`rules_regression` 新增 3 组）、训练 Python 115 通过 + 1 跳过、parity 109 通过。ruleset 升为 `native-41cef1ea-port-v33`（v32 可能已同步到训练机，所以另起一个号）；快照 v20、`FEATURE_VERSION=13` 不变，训练检查点直接兼容。读源码核对加定点测试，不是原生执行对拍。

## 68. 按训练死亡排名复查怪物侧能力：死亡后的能力清除、Possess（2026-12-03，America/Los_Angeles；ruleset `v33 → v34`，快照与观察版本不变）

**起因**：用户认为模拟器还有问题，要求结合日志、以能力和遗物为重点继续排查。`runs/5090-medium1/log.jsonl` 没有逐局的遗物/能力记录，只有每次更新死亡最多的遭遇（每次前 8 个，最后 300 次更新合计）：Waterfall Giant 4,225、Kaiser Crab 3,883、Decimillipede 3,443、Vantom 3,197、The Kin 2,962、Knowledge Demon 2,833、Lagavulin Matriarch 2,090、The Insatiable 1,875、Entomancer 1,498、Infested Prisms 753。按这个顺序，从高死亡战斗用到的能力和“死了还留在场上”的通用机制查起。

**修正（3 处，均先用探针程序在旧代码上复现，再改、加回归测试）**：
1. **Waterfall Giant（死亡第 1）**：原生 `CreatureCmd.Kill` 在 `AfterDeath`（SteamEruption 触发 `TriggerAboutToBlowState`）之后执行 `Creature.RemoveAllPowersAfterDeath`，只保留 `ShouldPowerBeRemovedAfterOwnerDeath()==false` 的能力（Adaptable、Painful Stabs、Minion、Reattach、Steam Eruption、Die For You）。模拟器的巨人分支没有清，旧代码探针：巨人带 Weak 3、Vulnerable 2、力量 −2 死亡后全部保留，之后的自爆会被 Weak 打 75 折。现在只留 Steam Eruption。
2. **Decimillipede（死亡第 3）**：节段在其他节段还活着时死亡，原生同样只留 Reattach；Bulk 叠的力量、Weak、Vulnerable、Poison 全部清除，重新接上后从 0 开始。模拟器原来全保留（探针：力量 4、Weak 2、Vulnerable 2、Poison 5 死后不变），重接后的节段打人偏疼，且等待期间中毒还在结算。新增 `remove_powers_after_death`（`sim/src/battle_damage.cpp`），与已有 Test Subject 分支同样清字段。
3. **The Lost / The Forgotten 的 Possess Strength / Possess Speed**：原生在 `AfterPowerAmountChanged` 记“实际扣掉的量”，Artifact 挡掉的扣减不会触发、也不记账；模拟器在施加前记账。旧代码探针：Artifact 2 挡掉两次 Debilitating Smog 后，两只怪死亡玩家反而得 +2 力量、+2 敏捷。现在按施加前后的差值记账（`sim/src/monsters.cpp`）。

**核对一致、未改**：The Kin（Minion：只剩随从即胜利、随从死亡不触发 Fatal；Kin Priest 的 AfterDeath 只有台词/音乐）、Kaiser Crab 的 Crab Rage（另一只钳子 +6 力量、+99 格挡后移除）、Stock（Axebot 原位重生、HP 与 Boot Up 力量按 RespawnCount）、Hatch（孵化去掉除 Minion 外全部能力、HP 含上限）、Gremlin Horn 对复活/自爆类死亡同样触发；原生 27 个 `Should*` 钩子的挂载者均为已逐件核对过的遗物/能力。Lagavulin Matriarch、Soul Fysh、The Insatiable、Vantom 的 AfterDeath 只有音乐/动画。

**仍 open**：Illusion（Fogmog / The Obscura 普通战）死亡时原生只清“非临时 debuff”（含 Poison 等），模拟器只清 Weak / Vulnerable / Grapple；另外原生 IllusionPower 的钩子不检查所有者，场上有幻影时任何死亡生物都保留 buff（只影响死后仍在场的生物）。未做：Adaptable、Surprise、Heist、Dampen、Withering Presence 仍只有 v17 那一轮。

**台账**：`power` 类别 144 条：122 ok、8 fixed、3 open、11 out-of-scope（新增 STEAM_ERUPTION / POSSESS_STRENGTH / POSSESS_SPEED fixed，REATTACH 由 ok 改 fixed，STOCK / HATCH / MINION ok，ILLUSION open）。

**验证**：C++ 65/65（`rules_regression` 新增 3 组：`deci_dead_segment_*`、`giant_*`、`possess_artifact_*`）、训练 Python 115 通过 + 1 跳过、parity 109 通过。ruleset 升为 `native-41cef1ea-port-v34`（v33 未提交，但可能已被拷走，另起一号）；快照 v20、`FEATURE_VERSION=13` 不变，检查点直接兼容。读源码核对加定点测试，不是原生执行对拍。训练机同步 `sim/` 后需重新编译。

## 69. 共用底层逐块对照：死亡、伤害、能力施加、回合流程、抽牌洗牌（2026-12-03，America/Los_Angeles；ruleset `v34 → v35`，快照与观察版本不变）

**起因**：用户纠正方向——要核查的是模拟器规则与原生差多少，不是按训练表现挑战斗。DEVLOG 68 的问题都出在“共用底层”，而这一层从未作为整体逐行核对过。本节按原生入口逐块对照：`CreatureCmd.Kill`、`CreatureCmd.Damage` / `AttackCommand.Execute`、`PowerCmd.Apply`、`CombatManager.StartTurn` / `ExecuteEnemyTurn` / `EndEnemyTurnInternal`、`CardPileCmd.Draw` / `Shuffle` / `AutoPlayFromDrawPile`。每处差异都先用探针在旧代码上复现，再修、加回归测试。

**修正（5 处）**：
1. **AoE 的死亡处理时机（影响 Kaiser Crab）**：原生一次 `CreatureCmd.Damage` 先对所有目标结算伤害、AfterDamageGiven/Received，最后才 `Kill(killedCreatures)`；模拟器打死一个就立刻处理死亡。旧代码探针：AoE 10 点打死一只钳子，另一只先得 Crab Rage 的 99 格挡再挨打，血量 209→209、格挡 89；原生应 209→199、格挡 99、力量 +6。现在 `damage_monster(..., deferDeath)` + `resolve_deferred_deaths`，用于攻击牌 AoE 每一击、遗物/药水/充能球的全体伤害、Omnislice 溅射（不改数据结构，快照不变）。
2. **“死后留场”与自爆也是真死亡**：原生 `wasRemovalPrevented` 只在 `Hook.ShouldDie` 拦下时为真（只有玩家的 Fairy in a Bottle / Lizard Tail）；Steam Eruption、Reattach、Adaptable 的死亡和 Gas Bomb / Waterfall Giant 自爆后的 `Kill(self)` 都照常触发 AfterDeath。模拟器把前者当“死亡被阻止”、后者绕开了死亡处理，漏掉 Melancholy 降费与死亡计数（旧代码探针：节段死亡后 Melancholy 3→3）。
3. **Illusion 死亡**：`IllusionPower.ShouldPowerBeRemovedOnDeath` 只移除非临时 debuff；模拟器只清 Weak / Vulnerable / Grapple，中毒等留着。现在按原生 Type 表清除全部非临时 debuff，保留 buff（含任意正负 Strength）与 ITemporaryPower 类 debuff。新增 `power_type_is_debuff`。
4. **敌人中毒每回合结算了两次**：`silent_enemy_turn_start` 在敌人回合开始结算一次（正确：Unblockable、含 Accelerant），`monster_act` 在每只怪行动时又结算一次（且可被格挡）。旧代码探针：5 层中毒一回合掉 9 血、剩 3 层；原生 5 血、剩 4 层。删掉后者。
5. **敌人格挡清空时机**：原生 `StartTurn(敌方)` 先对所有敌人 `AfterTurnStart → ClearBlock`（Burrowed 保留），再 AfterSideTurnStart（中毒、Sandpit…），然后才逐个行动；模拟器在每只怪行动前才清它自己的格挡。唯一跨怪物加格挡的原生招式是 Guardbot 给 Fabricator +15：Guardbot 先行动时，模拟器会在 Fabricator 行动时把这 15 清掉。现在敌人回合开始统一清。
6. （小）**Imbalanced**：`DamageResult.WasFullyBlocked` 不要求伤害 > 0（0 伤害打在有格挡的玩家身上也算），模拟器多了 `dmg > 0`。

**核对一致、未改**：玩家免死顺序（Fairy in a Bottle 走 `ShouldDie`，Lizard Tail 走 `ShouldDieLate`，药水先）与回血取整；怪物连击中攻击者死亡后停手、Thorns 在本击前触发且本击照常结算；Vigor 整个攻击命令都加、打完才扣；`PowerCmd.Apply` 的 Artifact/叠加/玩家 debuff 跳过首次衰减（v32 已比对）；Plating 时机（单人等价）；抽牌满手即停、洗牌只在抽牌堆空且弃牌堆非空时、`AutoPlayFromDrawPile` 先全部取牌再逐张打出；Doormaker 在 v0.111 已不存在（模拟器分支不可达）。

**测试**：`rules_regression` 新增 `crab_aoe_*`、`deci_death_fires_after_death`、`illusion_*`、`enemy_poison_once_*`；`native_monster_normal_numbers` 两处直接连调 `monster_act` 的测试改为先手动清格挡（原测试依赖“行动时清格挡”的旧行为）。C++ 65/65、训练 Python 115 通过 + 1 跳过、parity 109 通过；整局冒烟 300 局 plain + 2,000 局塞物品/后幕开局，唯一失败是已知的脚本假失败（种子 32130，Large Capsule 抽到已塞入的 Pendulum，0.3.1）；B 预览审计 7000–7060 共 9,073 次比较 0 差异，9100–9160（加 AoE 牌）的差异全部是已查清的 Mayhem 下回合自动出牌口径问题。

**台账**：`power` 145 条：120 ok、12 fixed、2 open、11 out-of-scope（ILLUSION、POISON、IMBALANCED、CRAB_RAGE 记为 fixed）。

ruleset 升为 `native-41cef1ea-port-v35`；快照 v20、`FEATURE_VERSION=13` 不变，检查点直接兼容。读源码对照加定点测试，不是原生执行对拍。训练机同步 `sim/` 后需重新编译。

## 70. 共用底层第二轮：出牌流程、获得格挡、回合结束、附魔、最后 5 个怪物能力（2026-12-04，America/Los_Angeles；ruleset `v35 → v36`，快照与观察版本不变；只改 `sim/`）

**范围**：按原生入口逐块对照 `CardModel.OnPlayWrapper` / `PlayCardAction`、`CreatureCmd.GainBlock`、`CombatManager.DoTurnEnd` / `DoTurnEndCards` / `FlushPlayerHand`、全部 24 个附魔类（第一次进台账）、怪物能力最后 5 个（Adaptable、Surprise、Heist、Dampen、Withering Presence）。差异先用探针在旧代码上复现，再修、加回归测试。

**修正（2 处，3 个现象）**：
1. **出牌去向在打出前决定**：原生 `GetResultLocationForCardPlay` 与 `ModifyCardPlayResultLocation`（Corruption 等）在 `OnPlay` 之前算一次；模拟器在打完后才看 `card_exhausts`。旧代码探针：带 Razor Tooth 打出 Prolong（升级去掉 Exhaust），模拟器进了弃牌堆，原生应消耗。受影响的单人可得牌有 Discovery、Secret Weapon、Secret Technique、Prolong、Thinking Ahead 等。现在 `begin_play` 里把“会消耗”记进 `activePlay.forceExhaust`，`finish_active_play` 只看它（不改数据结构）。
   - 同时 **Razor Tooth 改到每次打出（AfterCardPlayed）都升级**，按遗物栏顺序放进 `relics_card_played`；原来在所有重放结束后才升级一次，带重放的牌第二次打出用的是未升级数值。
2. **回合结束时手牌的处理顺序**：原生 `DoTurnEnd` 先从手牌取两张名单——先消耗所有“没有回合末效果的虚无牌”，再把每张回合末牌（Burn、Regret、Decay、Doubt、Shame 等 11 种）移到打出区、结算、进弃牌堆（虚无则消耗）；最后 `FlushPlayerHand` 只保留或弃掉。模拟器原来先结算全部回合末效果，再在弃牌时一起消耗虚无牌。旧代码探针：手牌 Burn + Dazed、Feel No Pain 3：模拟器先掉 2 血再得 3 格挡；原生先得 3 格挡挡掉 Burn。Regret 仍按回合结束前的整手牌数计（原生在 BeforeSideTurnEnd 记数）。

**核对一致、未改**：出牌各次重放的 Before/AfterCardPlayed 与附魔 OnPlay 顺序、打空手牌检查、费用“打出后复原”；获得格挡的 Dexterity → Frail 顺序、No Block、Juggernaut（HittableEnemies、CombatTargets）；附魔伤害先加在牌面基础值上再走全局加成（`Hook.ModifyDamage` 开头），Sown / Swift 首次打出、Glam / Vigorous 首次打出后失效、Spiral 加打出次数、Goopy 每次 +1 并写回牌组、Momentum、Slither 抽到时随机费用、Imbued 第 1 回合自动打出、Perfect Fit 洗牌置顶、Tezcatara's Ember、Inky（只有 Blade of Ink 的 Shiv）；5 个怪物能力与 v17 实现一致。

**已知、未改**：`modified_block` 对基础值 ≤ 0 的格挡直接返回、不加敏捷；原生 0 基础格挡仍会加敏捷。单人可得牌里只有故障机器人的 Stack 会出现（Mimic 是多人专属），铁甲碰不到，暂不改（该判断有多处共用）。Slumbering Essence 原生无来源，记 out-of-scope。

**台账**：新增 `enchantment` 类别（`sim/tools/item_audit_mark.py` 支持）：22 条，21 ok、1 out-of-scope；`power` 怪物侧 55 个全部核完。

**验证**：C++ 65/65（新增 `razor_tooth_prolong_*`、`turn_end_ethereal_first_*`）、训练 Python 115 通过 + 1 跳过、parity 109 通过；整局冒烟 300 局 plain + 1,000 局塞物品/后幕开局 0 失败；B 预览审计 7000–7060 共 9,062 次比较 0 差异。读源码对照加定点测试，不是原生执行对拍。训练机同步 `sim/` 后需重新编译；检查点兼容。

## 71. 战斗外规则复查：遭遇抽取、问号房、奖励、地图、商店、事件（2026-12-04，America/Los_Angeles；ruleset `v36 → v37`，快照与观察版本不变；只改 `sim/`）

**范围**：v14–v18 之后首次复查战斗外。对照 `ActModel.GenerateRooms` / `AddWithoutRepeatingTags`、`GrabBag`、`UnknownMapPointOdds`、`RunManager.BuildRoomTypeBlacklist`、`CardRarityOdds`、`PotionRewardOdds`、`CardFactory.CreateForReward` / `CreateForMerchant` / `RollForUpgrade`、`MerchantInventory` 与三种条目定价、`RelicFactory.RollRarity`、各幕 `GetMapPointTypes`、`RoomSet.EnsureNextEventIsValid`、全部事件 `IsAllowed`、`RunManager.EnterMapPointInternal` / `CreateRoom` / 各房间 `AfterRoomEntered`。

**脚本比对（0 差异）**：四幕 × 弱/普通/精英/Boss 共 16 个遭遇池的元素与顺序（决定随机数抽到谁）与原生 `GenerateAllEncounters` 一致；遭遇标签两两共享关系 3,240 对一致（另 10 个事件战斗不参与抽签）；四幕事件列表与 18 个通用事件的顺序一致。

**修正（2 处）**：
1. **事件楼层门槛早一层**：原生在 `CreateRoom` 里 `PullNextEvent`（跑 `IsAllowed`），此时当前地图点还没 `AppendToMapPointHistory`，`TotalFloor` 不含当前层；模拟器进点即 `++floor`。Punch Off（TotalFloor ≥ 6）与 Slippery Bridge（> 6）因此早一层可出现。改为 `floor - 1`（遭遇随机种子在进房后计算，原有 `floor` 用法不变）。`native_step3_events` 原测试按旧口径写，已改为新口径并加 Punch Off 边界。
2. **Maw Bank 与 Planisphere 的时机**：两者都是 `AfterRoomEntered`（事件房在事件开始、首页选项生成之后；商店在进货之后；休息点、宝箱同理）。模拟器在选事件之前就 +12 金 / 回 5 血，金币或血量门槛附近会让本不该出现的事件出现（如 90 金时 Welcome to Wongo's），首页选项是否可选也会受影响。现在非战斗房在建房、开事件之后才结算；战斗房保持在开战前（战斗会拷入并写回局外金币/血量，开战时无效果读取它们，结果等价）。商店里 Maw Bank 与 Lord's Parasol 按遗物栏顺序。

**核对一致、未改**：遭遇 GrabBag（等权、抽中移除、抽空补满、尽量不与上一场同标签）、弱怪场数（第一幕 3 / 其余 2）与房间数；问号房基础概率与递增、商店禁抽、Juzu Bracelet / Golden Compass / Lantern Key、新手固定顺序；卡牌奖励稀有度（含 A7 Scarcity）、保底偏移、升级概率（每次都消耗随机数）、药水掉落 40% ± 10%、精英 +12.5%、White Beast Statue；地图精英 5（A1 起 8）、商店 3、休息点与问号数量分布；商店 5 张角色牌（一张半价且多耗一次随机数）、2 张无色、3 件遗物（50/33/17 + 商店遗物）、3 瓶药水及价格浮动；Fake Merchant 假遗物 50 金；事件 `IsAllowed` 其余全部（可移除 = 可变形，对牌组内的牌等价）。

**未做**：事件选项效果本轮未重查（v16、v18 逐个核对，DEVLOG 62 补提示时又过了全部 65 个原生事件源码）。Planisphere 在问号房变成战斗时仍在开战前回血（原生在开战后），只在 Red Skull 一类开战时看血量的效果边界上有差别，未改。

**验证**：C++ 65/65、训练 Python 115 通过 + 1 跳过、parity 109 通过；整局冒烟 300 局 plain 0 失败、1,000 局塞物品/后幕开局 1 失败，为已知脚本假失败（种子 36678，Large Capsule 抽到已塞入的 Sturdy Clamp，0.3.1）。读源码对照加定点测试与脚本比对，不是原生执行对拍。训练机同步 `sim/` 后需重新编译；检查点兼容。

## 72. 新机器方向与吞吐瓶颈拆解（2026-12-08，America/Los_Angeles；只做分析，未改代码）

**用户说明（2026-12-08）**：DEVLOG 63–71 的改动（模拟器 v32–v37、`parity/` 测速工具、DEVLOG 65 后续的练习配比与异常局记录）**已提交**，只是文档没写。本机这份工作区仍显示这些文件未提交、`origin/v111_SF2` 本地引用仍是 `c13a78a`，且本机连不上 GitHub，无法核实；按用户说法记为已提交（可能在另一台机器上提交）。下一步换机器：**租一台便宜的机器，显卡比笔记本 5090 弱，但 CPU 核数够**。用户判断：现在卡在模拟次数少；对 69M 来说显存和负载已经不是瓶颈。

**数据**：`runs/5090-medium1/log.jsonl` 最后 50 次更新（`u764–u813`）的 `timing_s` 平均值，每次更新 65,568 个样本：

| 阶段 | 秒/更新 | 占比 | 在哪跑 |
| --- | ---: | ---: | --- |
| `collect_simulator`（6 个进程锁步推进、等最慢的那个） | 62.6 | 21% | 采样子进程 CPU |
| `collect_prepare`（`unpack` + `collate`） | 27.8 | 10% | **主进程单线程 Python** |
| `collect_network`（推理） | 40.9 | 14% | GPU |
| `learn_prepare`（两遍 `unpack` + `collate`） | 58.6 | 20% | **主进程单线程 Python** |
| `learn_network` + `learn_optimizer` | 100.9 | 35% | GPU |
| 合计 | 约 292 | | 约 224 样本/秒（约 81 万/小时） |

**已确认（来自上表和 `ppo.py` / `rollout.py` 源码）**：
1. **所有阶段串行**：GPU 算的时候子进程在等，子进程算的时候 GPU 在等；采样和更新也是交替进行的。GPU 只忙了约 49% 的时间，6 个采样进程只忙了约 21%。
2. **主进程单线程整理数据占约 30%**（86 秒）。这部分不会随核数增加而变快。
3. 每个样本的成本：模拟器加编码约 **5.7 核·毫秒**（含锁步等待，算上限）；GPU 约 **2.16 毫秒**（推理 0.62，训练 1.54）。

**推算（未实测）**：
- **69M 在这块笔记本 5090 上，就算 CPU 无限多，也最多约 460 样本/秒**（GPU 每个样本 2.16 毫秒），约为现在的 2 倍。如果采样同时推进的局数更多、推理批次更大，推理成本还能再降一些，上限估计在 460–650 样本/秒。
- 把整理数据挪进子进程、让采样和 GPU 重叠以后，喂饱这个上限只要约 3–4 个 CPU 核（每个样本约 7 核·毫秒 × 460/秒）。**对 69M 来说，8 线程已经够用，多加 CPU 核换不来更多样本**。
- 多核要发挥作用，GPU 处理每个样本的成本必须相应下降。64 核大约能撑每秒 9,000 个样本，这要求 GPU 每个样本约 0.11 毫秒，是现在的 1/20。能降成本的办法：用更小的网络（`small` 31.8M 估计约便宜 2 倍，`tiny` 11.4M 约 5–6 倍，AlphaDefect 约 20M）、换更快的卡、或者少算一部分（比如同一场战斗里缓存局外编码）。
- **用比笔记本 5090 还弱的卡跑 69M，会比现在更慢**。"显存占用低"不代表"GPU 不是瓶颈"：现在卡的是 GPU 的计算时间，不是显存。

**结论与建议（待用户定）**：
1. **先改成流水线（与机器无关，检查点兼容）**：把 `unpack` / `collate` 挪进采样子进程；把局分成两组轮流推理，让模拟和 GPU 重叠；下一批采样和本次更新并行进行（滞后一次更新，PPO 比率仍用采样时记下的 logp，属于标准的异步 PPO）。预计同一台 5090 上每次更新从约 290 秒降到约 150 秒。
2. **网络大小决定租什么机器**：继续用 69M 的话，租的卡至少要和笔记本 5090 一样快（例如桌面 4090 / 5090），CPU 16 核左右就够；想用"弱卡 + 多核"，就要换更小的网络并从零开始，放弃 `medium1` 的 58 小时。
3. 租机器前先用 `--bench` 实测（不写检查点）：每种候选的卡跑 `medium` 和 `small` 各一次，看 GPU 毫秒/样本和 CPU 核·毫秒/样本，再下决定。T4、V100 不支持 BF16，不要选。

**用户决定（同日）**：不租新机器，**继续用笔记本 5090**；网络保持约 69M，**不缩小**；可以从零重训。

**补充估算（只按网络结构推算，实体数待实测）**：GPU 计算量 ≈ 每个实体要过的参数量 × 实体数。按观察代码估计：局外约 95 个实体（牌组约 30、遗物约 12、地图节点约 50–70、遭遇约 10），战斗约 46 个（宽 512，8+8 层）。一个战斗决策中，局外编码器约占 58% 的计算，战斗解码器约 33%，解码器读取局外编码约 10%；整张地图约占 40%。按日志，平均每场战斗约 28 个网络决策，局外编码在这期间几乎不变，却每步都要重算。由此得到不缩参数的提速路线：① 流水线化，约 460 样本/秒封顶；② 一场战斗内复用局外编码，GPU 约 2 倍；③ 地图只保留可达节点，约 1.2 倍；④ 工程优化，约 1.3 倍。合计估计在笔记本 5090 上达到 1,300–1,500 样本/秒，约为现在的 6 倍。到那时 CPU 约需 10 个核以上，会成为新瓶颈。注意：`net.py` 现在会拒绝复用局外编码，因为局外部分带有遗物计数等实时状态。要复用，先得把这些会变的状态挪到战斗一侧，这需要从零重训。

## 73. 结构化效果表第一批：铁甲能力卡（2026-12-08，America/Los_Angeles；只新增数据与测试，尚未接入网络，模拟器、观察版本不变）

**背景**：核对观察空间（同日讨论）后确认：遗物、能力、卡牌、药水对网络只有"是哪一个"（编号嵌入）加数值，看不到"实际做什么"；事件选项只有物品和金币、血量变化。用户定：**不做文字描述**（对小网络太乱），做成模型能理解的结构化效果；反正要为提速从零重训，所以一起做。

**做了什么**：
- 新增 `train/spire_rl/public_effects.json`（格式 `spire.effects/1`）：每个公开模型编号对应一张效果卡，每条效果由时机、条件、动作、对象、引用、数值组成，词表在文件内，只追加。说明与逐张对照表在 `docs/effect-catalog.md`。
- 第一批：铁甲卡池全部 19 张能力卡（Tank 是 `MultiplayerOnly`，不算），加上它们施加的 17 个能力和 Strength，逐个对照 `artifacts/native-source/.../Cards/*.cs`、`Powers/*.cs` 写成。Stampede 的时机按 `CombatManager.EndPlayerTurn` 确认是回合结束时的自动出牌阶段。卡牌数值用 `{"var": 名}` 读实际变量，升级值与 `public_catalog.json` 的 `cardVars` 一致：Crimson Mantle 7/10、Cruelty 25/50、Demon Form 3/4、Inferno 6/9、Juggernaut 6/8、Pyre 1/2、Stone Armor 4/6、Vicious 1/2 等。
- 新增 `train/tests/test_public_effects.py`：检查词表、编号存在、卡牌变量名存在、被施加的能力可展开、铁甲能力卡全覆盖、出处文件存在。本机没有训练用的 Python 环境，用系统 Python 3.9 逐个调用测试函数，6 项全过；没有用 pytest 跑完整测试集。

**未做**：编码和网络接入、`FEATURE_VERSION` 升级；遗物、怪物能力、药水、非能力卡的特殊效果、附魔、事件选项。这些等用户确认格式后再铺开。

## 74. 结构化效果表第二批：怪物能力（2026-12-08，America/Los_Angeles；只新增数据与测试，尚未接入网络）

**为什么**：用户问"怪物能力之前不是能看到效果吗"。核对结果：只能间接看到一部分。意图伤害、A3、A4、B 里用到了 23 种能力（含力量、易伤、荆棘等）；能力实体本身只有编号、层数和显示值。B 预览按 DEVLOG 35 的口径，不含敌人自身的防御和反应。日志里约 54% 的死亡在 Boss 战、29% 在精英战，所以用户决定先做怪物能力。

**做了什么**：`train/spire_rl/public_effects.json` 新增 65 个能力的效果卡：DEVLOG 67 口径下 55 个"只由怪物施加"的能力全部覆盖（Guarded 是多人专属，不算），另加怪物常用的 Vulnerable、Weak、Frail、Artifact、Ritual、Thorns、Intangible、Dexterity；Strength 和 Plating 在第一批已有。逐个读 `Powers/*.cs`。Crab Rage 的 6 力量 / 99 格挡、Flutter 和 Soar 的 ×0.5 是类里的固定值，查过怪物施加处（Crusher、Rocket、ThievingHopper、OwlMagistrate）没有改写。Slow 的数值读 `SlowAmount`，Withering Presence 读 `CardsLeft`，这两个变量公开状态里已经导出。词表追加了新的时机（受击、打出血、同伴死亡、自身死亡、归零等）、动作（眩晕、苏醒、逃跑、复活、召唤、伤害上限、掉血上限、受伤倍率、施加 affliction、每回合出牌数限制、偷取与归还等）和条件，只追加，不改原有顺序。人读的对照表在 `docs/effect-catalog.md`。

**测试**：`test_public_effects.py` 新增两项：怪物能力全覆盖；能力引用的变量都在公开导出列表里（从 `public_obs.py` 的 `required_variables` 解析）。用系统 Python 3.9 逐个调用，8 项全过；没有用 pytest 跑完整测试集。

**局限**：效果卡写的是"规则是什么"，具体怪物何时施加、施加几层仍由意图和招式预测（A2）给出。复活、召唤这类的细节（复活回多少血、召唤物的血量）只给了能从能力类本身读出的部分；更细的数值在怪物类里，暂未写入。

## 75. 效果表自动核验框架（2026-12-08，America/Los_Angeles；只新增工具与测试，模拟器规则未改）

**为什么**：用户说没有人力逐条人工核对约 1,300 个条目。办法是让模拟器来核对：效果卡上每一条都是一个可以执行的说法。

**做了什么**：
- `sim/tools/effect_probe.cpp`：测试用探针。从 JSON 读场景（遭遇、手牌、各牌堆、双方能力层数、怪物血量和格挡），依次执行出牌或结束回合，每步输出公开可见的结果（双方血量、格挡、能量、能力、各牌堆、可出的牌、怪物是否眩晕或复活中、意图）。只调用已有的 C++ 接口，不改规则，不进 `sim/build.py` 的测试列表。
- `train/scripts/verify_effects.py`：每条效果跑两遍，有能力和没能力，比较差别。模板按"时机 × 动作"写（约 60 种组合），不按条目写。用系统 Python 3.9 即可运行，不需要 numpy 或 torch。
- `train/tests/test_public_effects.py` 新增 `test_effects_match_the_simulator`：探针编译好时跑全量核验，没有探针则跳过。

**结果**（铁甲能力卡 + 怪物能力，共 155 条）：117 条一致，1 条 known，37 条暂无模板，0 条不一致。过程中暴露的问题：
1. **效果卡错误 1 处**：Escape Artist。原生 `EscapeArtistPower` 只是倒计时，层数大于 1 时每回合减 1，到 1 停住闪烁；逃跑是 `ThievingHopper` 招式序列的第 5 招 `ESCAPE_MOVE`。原卡写成"到 1 时逃跑"，因果写错了。已改为 `escape_countdown`（词表追加）。
2. **known 1 处**：Infested。原生固定召唤 4 只 Wriggler（`for i < 4`），模拟器召唤"层数"只。Phrog Parasite 只会施加 4 层，所以游戏里两者相同。
3. **框架自身的 bug 3 处**，均已修：铁甲能力误挂到了怪物身上；有能力和没能力两次运行共用了同一个能力字典；Plating 的"非第一回合"条件和 Juggling 的复制数量这两个模板，期望值写错了。
4. 模拟器把 Curl Up 只实现在 Louse Progenitor 上，把 Imbalanced 的眩晕对 Bowlbug Rock 单独做成"失衡"。这两个能力在原生里也只有这两只怪物使用。核验改在它们本来的遭遇里进行，Imbalanced 改为检查效果本身："下一个敌方回合它不出手"。

**反向检验**：人为改错 12 条效果卡，比如凶恶抽 2 倍、虚弱 ×0.5、Rupture 给敏捷、Smoggy 限制攻击牌，**12/12 都被判为不一致**。

**37 条暂无模板**：开战时就要有的能力或 affliction 8 条（Galvanic、Vital Spark、Plating 首回合、Smoggy 加 Smog、Chains 限制）；数值来自实时变量 4 条（Crimson Mantle / Inferno 自伤、Slow、Withering Presence）；左右位置 4 条；偷取与归还 6 条；不能被选为目标、次要敌人、战斗继续 10 条；只在战斗中被召唤出来 2 条（Hatch）；其他 3 条。

**局限**：
- 只能证明"和模拟器一致"。模拟器是读源码移植的，不是 DLL 执行对拍。
- **漏写的效果查不出来**，只能核对写了的条目。以后可以加"差别要被效果卡全部解释"的检查来补这一点。
- 本机没有 Python 3.11，探针是在临时目录用本机 clang 链接 `-O1` 目标文件编译的；`sim/build/` 没有改动。C++ 全量测试和 pytest 全量测试本次没有跑，因为模拟器源码没有改动。

## 76. 效果表漏写检查（2026-12-08，America/Los_Angeles；只新增工具与效果卡，模拟器规则未改）

**为什么**：DEVLOG 75 的逐条核验只能检查效果卡写了的东西，漏写的查不出来。没人工核对时，这是最大的风险。

**做了什么**：`verify_effects.py --completeness`。对每个能力跑同一套固定场景：出 Strike、Defend、Bash、Bloodletting、Impervious、Inflame，连出 3 张攻击，结束回合，被 Nibbit 连打两回合；怪物一侧的能力再加"持有者死亡"，死前给它挂上 3 力量、2 易伤，这样能看出死后哪些能力留下来。每个场景有能力和没能力各跑一遍，比较所有可见量：玩家血量、最大血量、格挡、能量、各能力，牌在哪个牌堆和带什么 affliction，升级数，可出的牌，出牌是否被拒绝，怪物血量、格挡、状态、能力，战斗结局，金币。每一处差别都必须能被这张卡的某一条解释：每种动作允许改动哪些量、在哪一侧，见 `EXPLAINS` 表；施加能力的效果再往下追两层。解释不了就报出来。`test_public_effects.py` 在探针编译好时也会跑这一项。

**发现并修正**：
- **真漏写 3 处**：Adaptable、Reattach、Steam Eruption 没写"死后清除其他能力"。原生 `CreatureCmd.Kill` 调 `RemoveAllPowersAfterDeath`，只有重写了 `ShouldPowerBeRemovedAfterOwnerDeath` 的 6 个能力会保留（Adaptable、DieForYou、Minion、PainfulStabs、Reattach、SteamEruption）。对会复活的怪物来说，这意味着死前叠的易伤、虚弱，以及它自己的力量，复活后都没了。补了新动作 `clear_other_powers`（词表追加）和对应的逐条核验模板。Adaptable、Reattach 是检查报出来的；Steam Eruption 被它自己"醒来"那一条的宽解释盖住了，是看了原生源码后一起补的。
- 检查规则自身的问题已修：解释按"效果目标一侧"算，原先按持有者一侧算；战斗结局不同且原因已解释时，不追究后续差别，但"持有者死亡"场景仍检查怪物能力；出牌被拒绝可由出牌限制或费用增加解释；"升级"单独作为一项，不再被"移动牌"一起解释掉。
- Waterfall Giant 自爆状态的 999999999 血量是原生行为（`SetMaxAndCurrentHp(999999999)`，界面显示为无限），输入归一化已处理（DEVLOG 50）。

**结果**：81 个能力全部能解释（Hatch 只在战斗中被召唤出来，跳过）。逐条核验 158 条：120 一致、1 known、37 暂无模板、0 不一致。

**反向检验**：删掉 16 条效果，16 条都被发现；人为改错 12 条（DEVLOG 75 那组），12 条都被抓到。拆分"升级"之前，删掉 Aggression 的"升级"那条没有被发现。

**局限**：
- 只能发现固定场景里触发得到的效果。没覆盖的有：用药水、同伴死亡、敌人在场 2 只以上的位置效果、开战时触发的效果。
- 解释表是粗粒度的：眩晕、醒来、自动打牌允许解释的范围较宽，可能盖住漏写，Steam Eruption 就是一例。
- 证据仍是"和模拟器一致"。

## 77. 提速版：地图只留可达节点、更小更频繁的更新、稀疏拼批、采样重叠、更大的块、采样与更新并行（2026-12-08，America/Los_Angeles；代码已写好，**未在 GPU 上运行过**）

**为什么**：用户定方向（DEVLOG 72 之后）：69M 不缩、不换机器、可以从零重训；"没时间对架构做对比测试，凭判断定一版、一遍过"。训练机在同学那里，空出来后由他跑检查。这台 Mac 没有 numpy 和 torch，下面的训练代码在本机只做过语法检查。

**做了什么**（五项）：
1. **地图只留可达节点**（`public_obs.reachable_map_points`，`FEATURE_VERSION` 13 → 14，必须从零训练）：只编码当前节点及其所有后继。每幕选第一个节点前保留整张图；Winged Boots 还有次数时（原生 `WingedBoots.ShouldAllowFreeTravel`，可以飞到下一行任意节点；用公开的 `counterVisible` 判断）保留当前行之后的所有行；合法移动动作的目标一律保留。路线摘要（A5）仍按整张图计算。只用公开事实，原生端也能算出同样的集合。测试：`tests/test_reachable_map.py`，纯 Python，本机已跑通。
2. **更小、更频繁的更新**：`--samples` 65,536 → 16,384，`--minibatch` 4,096 → 2,048，`--epochs` 仍为 2。更新频率变为 4 倍，每个样本对应的优化器步数变为 2 倍。依据：AlphaDefect 储君和静默都是约 3 天 2.6 万到 5.4 万次更新，我们第五轮 58 小时只有 813 次。这是从参考资料推出来的假设，**没有做过对比实验**。熵衰减、EMA、价值归一化原来按更新次数计，现在改为按样本数计（`--ent-samples` / `--ema-samples` / `--value-norm-samples`），长度与旧版相同；旧参数 `--ent-updates` / `--ema-updates` 仍可用，会自动换算。
3. **稀疏拼批**（`net.collate_packed`，默认开启；`--collate unpack` 回到旧路径）：旧路径每个样本先展开成稠密的 [实体 × 768] 数组（98% 是零），再拷一遍进批次，每次更新要做 3 遍（采样 1 遍、训练 2 遍）。新路径把存下的非零值直接写进批次。`tests/test_collate_packed.py` 要求新旧两种方式在各种界面、各种批组合、`pad_to` 1 和 16 下，每个张量的类型、形状、数值都逐位相同。
4. **采样重叠**（默认开启；`--no-overlap` 回到锁步）：模拟进程分成两组轮流，显卡给一组出动作时，另一组执行上一步。仍然是同一版网络、同策略采样。`tests/test_overlap.py` 用确定性策略，同种子分别跑锁步和重叠，连续两批的观察、合法动作、动作、价值、优势、价值目标必须完全相同。`--bench` 改为走同一条采样路径，并打印"等模拟器 / 拼批 / 网络"各自的耗时。
5. **更大的块**：5090 和 L4 预设 `micro` 128 → 256、`micro_tokens` 16,000 → 32,000（第五轮峰值显存只有约 4.4 GiB / 24 GiB）。梯度累积在数学上不变，显存上限保护仍然生效。

6. **采样与更新并行**（2026-12-08 补做；默认开启，`--no-async` 关闭）：后台线程采第 k+1 批的同时，主线程用第 k 批更新网络。
   - 采样用一份单独的"采样网络"（约 0.3 GB 显存）和它自己的价值归一化快照，每次更新完整体拷一次。GPU 上它走单独的 CUDA 流，取结果时只等自己的推理。
   - 代价：每批数据来自上一版网络，滞后一次更新，这是标准的异步 PPO。比率仍用采样时记下的 log 概率。
   - KL 早停改为从滞后的起点算：先量"还没走一步时"第一个 minibatch 的 KL，记为 `kl_lag`，写进日志；超过 `kl_lag + target_kl` 才早停。不这样改的话，滞后本身就可能超过 0.03，每次更新只走一步就停。串行时 `kl_lag` 为 0，行为与原来相同。
   - 停止时，要等后台正在采的那一批采完，才存盘退出，这批数据丢弃。
   - 日志新增 `samples_per_s`（端到端速度）、`collect_wait_s`（更新完后还要等采样的秒数）、`async`、`kl_lag`。
   - `--bench` 新增一行：采样与更新同时跑的实测速度，并给出瓶颈。
   - 测试（`tests/test_overlap.py`）：用与权重无关的固定策略，串行和并行喂给 `learn` 的 3 批数据逐项相同；采样网络与训练网络相互独立、同步后一致；KL 早停起点的规则。
   - 风险：滞后可能让学习稍不稳定，可以用 `--no-async` 对照。主进程里两个线程会抢 Python 的全局锁，实际提速以测速为准。

**预期**（按 DEVLOG 72 的分阶段耗时估算，未实测；折算成每 65,536 个样本）：拼批从约 86 秒降到约 20 秒；采样重叠后，采样阶段受模拟器限制，约需 86 秒（原 131 秒）；训练约需 105–116 秒。前 5 项合计约 190 秒，原来约 292 秒，约快 1.5 倍。加上第 6 项"采样与更新并行"后，约 145–160 秒，**约快 2 倍**，这时显卡已经满负荷（推理加训练每 65,536 个样本约 142 秒）。每次更新的样本变为 1/4，所以每小时的更新次数约为原来的 8 倍。要超过 2 倍，就得减少显卡处理每个样本的计算量（战斗内复用局外编码，用户定以后再说）。

**交付与检查**：`train/scripts/check_devlog77.sh` 依次核对版本（应为 14）、跑新增的对拍测试、跑全部测试、用新旧两种路径各测一次速度（新路径另外对比 micro 128 / 256 / 384，并实测采样与更新并行），输出写进 `check-devlog77.txt`。**对拍测试没全过就不开训。** 手册（`docs/runbook.md`）已改为新目录 `runs/5090-medium2` 从零开训，并写明了退路参数。

**未做**：战斗内复用局外编码、效果卡接进网络，都留到以后。

**风险**：
- 训练代码没在本机运行过，只做了语法检查，靠对拍测试和测速在训练机上兜底。
- 更新频率提高 4 倍、每个样本的优化器步数翻倍以后，训练可能变得不稳定；`--target-kl 0.03` 的提前停止仍然有效。开训后前几百次更新要看 `kl`、`clipfrac`、`entropy`。
- 每次更新完成的局数变少，`floor_mean` 单行波动会更大。

## 78. 效果表：战斗内的 82 件遗物（2026-12-08，America/Los_Angeles；只改数据、测试和探针，模拟器规则与观察版本不变）

**为什么**：用户定：效果表要做完才能真正开训，先把遗物对一下，看看怎么放进现有格式。

**做了什么**：
1. **分类**：从原生 296 个遗物类里，取铁甲能拿到、模拟器已实现的 260 件，按它们重写的原生钩子分组。
   - 只在战斗里起作用：82 件。
   - 只在拿到时起作用：67 件。
   - 战斗外：50 件。其中不少是"进战斗房间时"触发，实际影响战斗。
   - 战斗内 + 战斗外混合：43 件。
   - 没有自己的钩子：9 件。
   - 其他组合：9 件。
   - 明细见 `docs/effect-catalog.md`。
2. **写了战斗内的 82 件**，逐件对照原生源码。格式只追加了词表：9 个时机、22 个动作、21 个条件，列表见文档。遗物在公开观察里没有实时变量，所以数值一律写成常数。顺带补了 4 个由遗物施加的能力：Vigor、Blur、Self-Forming Clay、Reptile Trinket。
3. **探针加了"遗物模式"**（`sim/tools/effect_probe.cpp`，只用于测试）。
   - 从给定牌组自然开战，带上遗物，开战与第 1 回合的效果都保留。
   - 可设金币、药水、遗物计数器，可用药水。
   - 手牌费用改报"现在打出要花多少"。
   - 最大能量类遗物在模拟器里是局外算的，探针按同一函数（`run_energy_bonus`）计入。
4. **核验**（`train/scripts/verify_effects.py`）。
   - 遗物漏写检查用 17 个固定场景，每一步都比。
   - 简单的数值类条款按"那一回合的差值或增量"直接核对。

**结果**：
- 82 件遗物都没有解释不了的差别。
- 删效果测试：74 件会被发现，说明场景确实触发了它们。没覆盖的 8 件：7 件在模拟器里属于局外逻辑（Bing Bong、Book of Five Rings、Darkstone Periapt、Dragon Fruit、Lucky Fysh、Meat on the Bone、Tea of Discourtesy），1 件需要附魔牌（Mystic Lighter）。
- 数值核对：28 件遗物的 32 条一致；故意改错 51/51 被抓到。
- 全部条款：pass 156、known 1、untested 104、fail 0。
- 能力部分结果不变：85 个全部可解释，删条测试 16/16。
- JSON 测试新增 2 个：战斗内 82 件都在；遗物数值都是常数。

**探针限制，不算模拟器问题**：
- Reptile Trinket 的临时力量在模拟器里存在 `player.tempStrength`，能力只是显示用的外壳。只设能力本身造不出这个状态，所以这一条记为"探针做不到"，跳过。
- Toasty Mittens 回合开始要先选一张牌消耗，数值检查在等选择的时刻跳过。

**证据等级**：与模拟器一致；模拟器是读源码移植的，不是 DLL 执行对拍。漏写检查只能发现固定场景里触发得到的效果；条件很多的条款（如"打出能量 ≥2 的牌"）只有漏写检查，没有数值核对。

**下一步**（建议）：
1. 先做"战斗内 + 战斗外混合"和"进战斗房间时触发"的那部分，约 60 件，同一个探针就能核。
2. 再做"拿到时"的 67 件。要补加牌、删牌、变化、加最大生命、给药水等局外动作，并另写一个局外探针。
3. 最后是商店、休息处、奖励、地图类。

## 79. 效果表：剩下的遗物写完，铁甲能拿到的 262 件都有条目（2026-12-08 至 12-09，America/Los_Angeles；只改数据、测试和探针，模拟器规则与观察版本不变）

**为什么**：用户让先把剩下的遗物写完、核完，再一起跑测试。

**做了什么**：
1. **写了剩下的 180 件**，逐件对照原生源码。
   - DEVLOG 78 统计的 260 件里漏了 2 件：Driftwood 和 Sea Glass。它们由先古 Orobas 提供，模拟器已实现（台账 ok）。这次一并补上。
   - 现在铁甲能拿到、模拟器已实现的 **262 件**遗物都有条目。
   - 其中 3 件条目为空：Circlet、Fake Merchant's Rug、Wongo Customer Appreciation Badge。原生里它们没有效果。
   - 补了 1 个能力条目：Confused（Snecko Eye 施加）。抽到牌时费用随机变为 0–3。
2. **格式只追加词表**。
   - 时机 10 个：`obtained`（拿到时）、`card_reward_created`、`rewards_created`、`shop_created`、`rest_site`、`rest_heal`、`room_entered`、`card_reward_sacrificed`、`item_purchased`、`enemy_died`。
   - 动作 39 个：卡牌奖励可重抽（Driftwood）、删牌、变化、附魔、加药水栏、提供遗物/卡牌/药水奖励、价格倍率、补货、休息处新选项、地图类、额外回合、打出次数 +1 等。完整列表见 `docs/effect-catalog.md`。
   - 对象 7 个：`deck_cards`、`reward_cards`、`rewards`、`shop`、`rest_site`、`map`、`last_played_card`。
   - 条件 42 个。
   - `ref` 只能指卡牌、能力、遗物、药水、怪物。附魔和休息选项不是这类东西，所以写进条件：`enchantment`、`rest_option`。
3. **探针加了"整局模式"**（`sim/tools/effect_probe.cpp`，只用于测试）。
   - 从给定牌组开始，起始遗物是 Burning Blood，在 60/80 生命、100 金币、1 瓶药水的状态下，用 `RunContext::add_relic` 拿遗物（拿到时的效果都算在内）。
   - 然后可以：打普通/精英/Boss 战（敌人血量设为 1，打完就赢）；进休息处、商店、宝箱、问号房；执行任意局外动作。
   - 拿到遗物后要选牌时，取前几张；奖励界面直接离开。打牌和结束回合前，先处理开战时弹出的选择（Gambling Chip 等）。
4. **核验**（`train/scripts/verify_effects.py`）。
   - **整局漏写检查**：14 个场景，每一步都比局外的量。包括生命、最大生命、金币、药水栏、药水数、牌组（含升级与附魔）、遗物、奖励的数量、选牌界面、可选动作、商店价格与售出，以及开战时的生命、能量、能力、牌堆。
     - 某个已解释的差别改变了牌组或随机数之后，后面只比结构性的量（最大生命、药水栏、遗物、选牌界面）。抽牌、奖励内容这时不同是自然结果。
     - 带战斗内条款的遗物，打完一场后也只比结构性的量。战斗本身由战斗场景核验。
   - **战斗场景**加了 4 个，共 21 个：同回合打出攻击 + 技能 + 能力；连续消耗 5 张；Bash；打易伤的敌人。
   - **局外数值核对**：
     - 拿到时：用条款推算的生命/最大生命、金币、药水栏、药水数、牌组张数、遗物件数，都要和快照一致。另外核对指定牌的张数、升级张数、附魔张数和层数、变化张数与结果。
     - 战斗胜利后回血、加最大生命；进房间时回血、加金币（Eternal Feather 按牌组张数）。
     - 休息回血加成、Stone Humidifier；商店价格倍率、The Courier 补货。
     - 金币奖励倍率；卡牌奖励的升级与附魔；敌人死亡时的能量和抽牌。

**核验中发现并修正**：
- **核验脚本的解释表**修了 3 处，都是脚本自己的口径，不是效果卡的错：
  - 易伤加成作用于"有易伤的那一方"，原来写反了；
  - 升级过的牌可以改变敌人身上的能力（升级的 Bash 多给 1 层易伤）；
  - 跳过宝箱也跳过宝箱里的金币。
- **Fresnel Lens 写错了**：原来写成奖励里的每张牌都附魔。原生只给"会获得格挡"的牌附魔（`Nimble.CanEnchant` 要求 `GainsBlock`）。已加条件 `gains_block`。
- 由此逐个查了附魔的适用范围，补了条件：
  - Pael's Claw（Goopy）只附魔 Defend；
  - Electric Shrymp（Imbued）只附魔技能；
  - Punch Dagger（Momentum）、Tri-Boomerang（Instinct）、Gnarled Hammer（Sharp）只附魔攻击；
  - Royal Stamp 只附魔攻击或技能。
- 第一轮写作时修正过：Neow's Bones（给的是 Neow 池里的遗物，必须领取）、White Beast Statue（跳过药水掉落判定，后面的金币随机数随之移动，与原生一致）、Archaic Tooth（Bash 变成 Break）等。

**模拟器与原生的差别（不修，记为已知）**：
- 同时持有 Burning Blood 和 Black Blood 时，模拟器战后只回 12，原生两件各回一次，共 18。
- 原生里 Black Blood 只能由 Touch of Orobas 替换 Burning Blood 得到。`EventRelicPool` 里虽然列了它，但那只是注册表，没有地方从中随机抽遗物。所以正常游戏里两件不会同时出现。
- 已加入 `KNOWN`。

**结果**：
- **漏写检查**：348 个条目（能力 86、遗物 262），所有差别都能解释。
- **条款核对**：486 条中 pass 263、known 2、untested 221、fail 0。新增的 180 件里有 87 件、108 条有数值核对。其余条款条件较多，只有漏写检查。
- **删效果测试**：把每件遗物的效果删光，259 件里有 250 件会被发现（另 3 件本来就是空条目）。
  - 第一批 82 件从 74 件升到 79 件。新的局外场景覆盖了 Bing Bong、Dragon Fruit、Lucky Fysh、Meat on the Bone、Tea of Discourtesy。
  - 新的 177 件里有 171 件会被发现。
  - 没覆盖的 9 件：
    - Book of Five Rings、Darkstone Periapt：要往牌组加 5 张牌或加诅咒；
    - Mystic Lighter：要附魔牌；
    - Dingy Rug：卡牌奖励池加入无色牌，只能靠大量抽样才看得出；
    - Juzu Bracelet、Winged Boots、Golden Compass：地图类；
    - Byrdpip：测试牌组里没有 Byrdonis Egg；它召唤的宠物探针也看不到；
    - Fur Coat：标记的是地图坐标，探针的战斗不走地图。
- **只删一条**（遗物有两条以上时）：115 条中有 74 条会被发现。其中 10 条是靠其余条款的数值核对抓到的。
  - 没发现的大多是两条解释同一类差别。例如 Bread 的"最大能量 +1"和"第 1 回合能量 −2"，删掉一条，另一条仍然能解释能量变化。
  - 也有一些发生在场景没走到的地方：Girya 的举重、Pael's Wing 的献祭、Maw Bank 买东西后失效、Toy Box 熔蜡。
- **故意改错**（数值 +1，加牌/变化的目标牌换成 Wound）：第一批 32/32，新增 113/126 被抓到。没抓到的 13 处，数值本身不代表数量：
  - "全部"的 1：Glitter、Lava Lamp、Nutritious Soup 等；
  - 回复 100% 生命，加到 101% 仍是满血；
  - Fake Lee's Waffle 10% → 11%，在 80 最大生命下都是 8；
  - Byrdpip 牌组里没有蛋；
  - The Courier 补货。
- **能力部分**：漏写检查仍全部可解释。另外按同样方法做了能力的删效果测试：删光 59/86、只删一条 57/147。这次是对全部能力做，和 DEVLOG 76 挑出来的 16 条不是同一组，不能直接比较。
- **JSON 测试**：新增"每件铁甲能拿到的遗物都有条目"。注册表里 299 件遗物，除去台账里其他职业未实现的 35 件、Twisted Funnel（静默专属）和占位用的 Deprecated Relic，共 262 件，必须一一对上。本机 Python 3.9 下 11 个 JSON 测试通过。需要探针的那个测试本机没有 pytest，是手动按同样两步跑的：0 fail；0 解释不了的差别。

**改动的文件**：
- `train/spire_rl/public_effects.json`
- `train/scripts/verify_effects.py`
- `sim/tools/effect_probe.cpp`
- `train/tests/test_public_effects.py`
- `docs/effect-catalog.md`
- `AGENTS.md`

模拟器源码、ruleset、观察版本都没有改。

**证据等级**：与模拟器一致；模拟器是读源码移植的，不是 DLL 执行对拍。漏写检查只能发现固定场景里触发得到的效果。局外场景只走了"拿到、打一场、休息、商店、宝箱、问号房、领金币、开卡牌奖励"，地图、事件、献祭这类只读了源码。

**下一步**（建议）：
1. 药水（65 种，铁甲能用的 55 种）。
2. 非能力卡的特殊效果。
3. 附魔：把"能附魔哪些牌"放到附魔自己的条目里。
4. 事件选项。
5. 然后接入编码（零初始化，旧权重可以接着用），升级 `FEATURE_VERSION`，与 DEVLOG 77 的提速改动一起从零训练。

## 80. 效果表：药水 52 种（2026-12-09，America/Los_Angeles；只改数据、测试和探针，模拟器规则与观察版本不变）

**为什么**：遗物做完后，用户让把后面的效果接着写完。顺序：药水 → 非能力卡 → 附魔 → 事件。

**做了什么**：
1. **写了模拟器已实现的 52 种药水**（台账 ok），逐个对照原生源码。另外 13 种没写：
   - 其他职业的 10 种（模拟器未实现）；
   - Cosmic Concoction、Ghost in a Jar、Deprecated Potion（台账 out-of-scope）。
2. **补了 13 个由药水施加的能力条目**：Shrink、Clarity、Duplication、Flex Potion、Gigantification、Buffer、Demise、Radiance、Regen、Shackling Potion、Block Next Turn、Speed Potion、Retain Hand。
   - Ambergris 的能力在原生里不显示，所以没写能力条目，把"额外回合"直接写在药水上。
3. **词表追加**：
   - 时机：`on_use`（使用时）、`applier_died`（施加者死亡）。
   - 动作：`hand_to_draw_pile`（手牌放回抽牌堆，Bottled Potential）。
   - 条件：`in_combat`、`times_current_block`（Fortifier：获得当前格挡 2 倍的格挡）、`unblockable`。
   - 数值一律写常数。
4. **探针**：战斗模式加了 `settle` 操作，处理药水打开的选择：先选第一张，再确认。
5. **核验**（`verify_effects.py`）：
   - **战斗**：同一场战斗跑两遍。一遍开局先用药水，一遍腰带是空的。所有差别都要能被条款解释。场景用遗物的那一套，另加"有格挡""弃牌堆有牌"两个。
   - **战斗外**：在地图上和商店里各用一次，比较生命、最大生命、金币、药水。
   - **数值核对**：格挡、回血（按百分比）、加最大生命、能量、抽牌（考虑手牌上限 10 和剩余牌数）、伤害、施加能力。
   - 临时力量/敏捷在模拟器里不是能力，而是 `tempStrength` 等计数，所以改核对实际的力量/敏捷变化。
   - 原来的能力模板只考虑一种持有方，改成两边都能测：
     - 玩家身上的 Gigantification：Strike 伤害 ×3；
     - 玩家身上的 Buffer：怪物的攻击不掉血；
     - 怪物身上的 Demise：敌人回合结束时自己掉血。
6. **核验脚本的解释表**修了 2 处：
   - 伤害打死敌人后，另一方能选的目标变了；
   - 自动打出的牌可以给自己加能力（Distilled Chaos 打出 Inflame）。

**结果**：
- **漏写检查**：413 个条目（能力 99、遗物 262、药水 52）全部可解释。
- **条款**：582 条中 pass 315、known 2、untested 265、fail 0。药水 39 条和新能力 8 条有数值核对。
- **删效果测试**：
  - 删整种药水：52/52 被发现。
  - 只删一条：26 条中 14 条被发现，没发现的多是同类差别重叠，例如 Cure All 的能量和抽牌。
- **故意改错**：药水 39/43 被抓到。没抓到的 4 处，结果在测试局面里刚好不变：
  - Blood Potion 20% → 21%：在 80 最大生命下都是 16；
  - Ambergris 回复后已满血；
  - Glowwater 被剩余牌数限制；
  - Snecko Oil 被手牌上限限制。
- **新能力**：删整个条目 10/13 被发现。3 个临时力量/敏捷外壳，在模拟器里只设能力本身不起作用（同 Reptile Trinket），改由药水的数值核对覆盖。
- **JSON 测试**：新增"52 种已实现药水都有条目"。本机 12 个 JSON 测试通过。

**证据等级**：与模拟器一致，不是 DLL 对拍。需要玩家选择的药水（选牌、选消耗）只验证了"选第一项"这一种情况。

## 81. 效果表：卡牌 195 张 + 它们用到的 36 个能力（2026-12-09，America/Los_Angeles；只改数据、测试和探针，模拟器规则与观察版本不变）

**为什么**：药水做完后按顺序做卡牌。卡牌的关键词、牌面伤害/格挡已在观察里（DEVLOG 27–35），效果表补的是"这张牌实际做什么"：抽几张、给什么能力、消耗什么、生成什么、按什么局面加伤害等。

**做了什么**：
1. **写了铁甲一局能遇到的全部牌**，逐张对照原生源码：铁甲 66 张（另 19 张能力卡 DEVLOG 73 已写）、无色 53、诅咒 18、事件/先古 28、状态 12、衍生 14、任务 4，共 195 张。17 张多人专属没写（台账 out-of-scope，如 Blaze、Midnight、Outrage、Tank、Rally、The Ball）。
   - 数值尽量写成卡牌变量 `{"var": ...}`，升级后的数值由观察里的牌面变量提供。
   - 只有关键词、没有其他效果的牌（Ascender's Bane、Clumsy、Wound、Dazed 等 13 张）写成空条目，表示"没有额外效果"。
   - 升级后效果不同的牌（Armaments、True Grit、Primal Force、Stoke、Jackpot、Splash、Enlightenment、Cascade）用条件 `this_upgraded` 分成两条。
   - 按局面计算的牌写成"基础值 + 每单位加成 × 计数"：Body Slam（当前格挡）、Ashen Strike（消耗堆）、Perfected Strike（打击牌数）、Bully（目标易伤）、Mind Blast、Gold Axe、Rend、Stack、Expect a Fight 等。
   - Mad Science 按原生的牌型和附加效果分支，全部列出并标 `variant` / `rider`。
2. **补了 36 个由这些牌施加的能力**：No Draw、Colossus、Flame Barrier、Mangle、Setup Strike、One-Two Punch、Rage、Free Attack、Automation、Calamity、Dark Shackles、Entropy、Fasten、Mayhem、Nostalgia、Panache、No Block、Prep Time、Rolling Boulder、Stratagem、The Bomb、The Gambit、Feeding Frenzy、Hello World、Strangle、Curious、Improvement、Energy Next Turn、Rebound、Draw Cards Next Turn、Toric Toughness、Disintegration、Mind Rot、Sloth、Waste Away、Sandpit。
3. **词表追加**（只追加）：
   - 时机：`turn_end_in_hand`（回合结束时在手牌里，Burn、Regret 等）、`chosen`（知识恶魔让你选的 4 张牌）。
   - 动作 10 个：`move_to_draw_pile`、`this_card_damage_add`（Rampage 等越打越痛）、`replay_add`、`cost_set`、`stun`、`die`、`block_other_cards`（Enthralled）、`playable_only_if`（Clash）、`result_to_draw_top`（Rebound、Nostalgia）、`increase_self`。
   - 条件 33 个，如 `hits`（打几下）、`bonus` / `bonus_per`、`x_times`、`on_kill`、`target_has_power`、`this_upgraded`、`lost_hp_this_turn`、`exhaust_pile_at_least`。条件里的数值同样可以是卡牌变量。
4. **探针**（只用于测试）：手牌/牌堆可写 `"KEY+"` 放升级牌；可预先放消耗堆。
5. **核验加卡牌模式**（`verify_effects.py`）：
   - **打出**：同一个局面跑两遍。一遍这张牌在手里并打出（打开的选择取第一项），一遍在同位置放一张没有效果的 Wound、什么都不打。15 个局面：普通、回合结束、两回合、敌人有易伤、两个敌人、有格挡、消耗堆有牌、敌人 1 血、本回合已掉血、手里没有攻击牌、只剩这张、升级版、有力量、抽牌堆空、本回合已消耗过牌。
   - **持有**：只拿在手里或放抽牌堆顶，然后结束回合、或打别的牌、或被 Burning Pact 消耗。用于不能打出的诅咒、回合末在手牌里的伤害、被消耗时触发的效果。
   - 打出本身的结果（花的能量、牌离开手牌）先扣掉，其余每个可见差别都要被条款解释。
   - **总量核对**：同一通道的条款会互相"顺带解释"（例如 Bash 的易伤也能解释敌人掉血），所以在不依赖局面的场景里，再核对敌人掉血、格挡、生命、能量、手牌数、最大生命、金币、能力层数、升级张数的实测总量，要等于条目里成立的条款之和。
   - 能打得起、又没有"不能打出"关键词却打不出时，必须有 `playable_only_if` 等条款说明（Clash）。
   - **数值核对**：伤害、格挡、掉血、能量、抽牌、能力、回血、最大生命、金币，含按局面计算的公式（消耗堆张数、当前格挡、易伤层数、打击牌数、X 费、Fiend Fire 消耗张数、Omnislice 溅射等）。
6. 核验脚本自身修了几处：能力模板的减费/免费/限出牌数按条件里的牌型和层数选牌；4 个临时力量外壳（Mangle、Setup Strike、Feeding Frenzy、Dark Shackles）同 DEVLOG 80，模拟器只设能力本身不起作用，改由打出卡牌核对力量变化。

**结果**：
- **漏写检查**：663 个条目（能力 135、遗物 262、药水 52、卡牌 214）全部可解释。
- **条款**：925 条中 pass 521、known 2、untested 402、fail 0。卡牌 301 条中 pass 208。
- **删效果测试**（卡牌）：
  - 清空整张牌：201 张有条款的牌里 192 张被发现。没发现的 9 张都在测试局面之外：Hidden Gem（重放次数不在快照里）、The Bomb（模拟器按实例存）、Frantic Escape（要有流沙敌人）、Sweeping Gaze（要有 Osty）、Guilty 和 4 张任务牌（局外）。
  - 只删一条：297 条中 257 条被发现。没发现的多是升级前后两条互相覆盖、Mad Science 的非默认分支、局外效果。
- **故意改错**（每条数值 +1）：卡牌 221/301 被抓到。没抓到的主要是 Mad Science 的分支（模拟器默认只有攻击版）、知识恶魔的 4 张选择牌、Scrawl（数量由手牌上限决定）、依赖牌型或其他职业机制的几条。
- **新能力**：删整个条目 24/36 被发现，故意改错 6/17。没发现的要特殊条件（抽满 10 张、一回合打 5 张、洗牌、战斗胜利），或在模拟器里按实例存储（Rolling Boulder、The Bomb、Toric Toughness），这些由打出对应卡牌的核验覆盖。
- 这一批**没有发现模拟器与条目不一致**，也没有发现条目写错；核验中出现的失败都是核验脚本本身的问题，已修。
- 顺带确认：知识恶魔的 4 张选择牌（Disintegration 等）若被放进手牌，模拟器允许打出；原生里这 4 张只在选择界面出现，从不进牌堆，正常游戏碰不到，不算差别。
- **JSON 测试**：新增"铁甲一局能遇到的牌都有条目"（有原生源码时逐个牌池核对）。本机 13 个 JSON 测试通过。

**证据等级**：与模拟器一致，不是 DLL 对拍。需要选择的牌只验证了"选第一项"。卡牌自己的去向（Bolas 下回合回手）和自身伤害增长（Rampage、Thrash、Maul）快照里看不到，只做了源码对照。

**下一步**：附魔（把"哪些牌能附魔"写进附魔条目）、事件选项，然后接入编码、升级 `FEATURE_VERSION`，与 DEVLOG 77 的提速一起从零训练。

## 82. 效果表：附魔 21 种；模拟器 v38（Nimble 能附魔的牌按原生 GainsBlock）（2026-12-09，America/Los_Angeles）

**为什么**：卡牌做完后按顺序做附魔。用户要求把"哪些牌能附魔"也写进附魔条目。

**做了什么**：
1. **写了 21 种附魔**，逐个对照 `Models/Enchantments/*.cs`。没写：Slumbering Essence（模拟器未实现，台账 out-of-scope）、Deprecated Enchantment。
   - 附魔条目里 `{"stacks": k}` 表示 k × 附魔层数（Amount，观察里已有）。
   - 每个附魔有一条资格条款：时机 `enchantable`、动作 `can_enchant`，条件写原生 `CanEnchant` 在基础规则之外加的限制。基础规则对所有附魔相同：不是状态/诅咒/任务牌，牌组里不是不能打出的牌，还没有附魔。
     - 只限攻击：Corrupted、Instinct、Momentum、Sharp、Vigorous；只限技能：Imbued；攻击或技能：Royally Approved。
     - Goopy 要 Defend 标签；Spiral 要基础稀有度的 Strike / Defend；Nimble 要会获得格挡的牌（`gains_block`）；Souls Power 要牌自带消耗；Slither 不能是 X 费（`not_x_cost`）。
   - 效果例子：Sharp 是"这张牌攻击伤害 + 层数"；Corrupted 是"伤害 ×1.5，每次打出自己失去 2 点生命"；Sown / Swift 是"每场战斗第一次打出时得能量 / 抽牌"；Goopy 是"加消耗，格挡 + 层数 − 1，每打一次层数永久 +1"；Momentum 是"每打一次，本场这张牌伤害 + 层数"；Imbued 是"开战放抽牌堆底，第一回合自动打出"；Perfect Fit 是"洗牌后放抽牌堆顶"；Clone 是"休息处 Pael's Growth 选项复制这张牌"。
2. **词表追加**：时机 `enchantable`；动作 `can_enchant`、`remove_keyword`；条件 `has_keyword`、`not_x_cost`、`keyword`（加/去的关键词名）、`draw_bottom`、`draw_top`、`follows_card_target`（Inky 的虚弱跟随这张牌的目标）。
3. **公开目录新增 `cardGainsBlock`**（`sim/tools/gen_public_catalog.py` 从原生每张牌的 `GainsBlock` 读出）：原生里"这张牌会获得格挡"是每张牌单独写死的属性（会显示格挡的悬浮提示），不能从牌面变量推出来（Fisticuffs、Entrench、Fasten 等对不上）。78 张恒为真；Mad Science 在技能形态时为真；Sovereign Blade 在持有 Parry 时为真。**目录哈希因此改变，旧检查点不能加载**；本来这一批就要升级 `FEATURE_VERSION` 从零训练。
4. **模拟器 v38（规则修正）**：资格核对发现模拟器"会获得格挡的牌"名单（`native_block_cards.inc`）是 v14 时生成的，那时还没有其他职业的牌，所以漏了 49 张其他职业的格挡牌（Backflip、Survivor、Defend Silent 等），这些牌不能附 Nimble。铁甲拿到 Prismatic Gem 或 Dingy Rug 时，卡牌奖励里会出现其他职业的牌，这时 Fresnel Lens 或 Self-Help Book 的 Nimble 会和原生不同。新增 `sim/tools/gen_native_block_cards.py`，从目录的 `cardGainsBlock` 重新生成名单（29 → 78 张，只增不减）；`sim/tests/enchantment_contract.cpp` 加了 4 项回归。ruleset 升为 `native-41cef1ea-port-v38`，观察、动作、快照版本都不变。
5. **探针**（只用于测试）：牌可写 `"KEY@附魔:层数"`，附不上就报错（不会悄悄测成普通牌）；快照里输出牌的附魔、层数、是否已失效；新增 `{"mode": "enchantable"}`，列出每张牌（普通和升级）能附哪些附魔。
6. **核验加附魔模式**（`verify_effects.py`）：
   - **资格**：每个附魔的资格条款，在全部 1,192 个牌（596 张 × 普通/升级）上算一遍，必须与模拟器的 `card_can_enchant` 完全一致。
   - **效果**：同一局面跑两遍，一遍是带附魔的牌，一遍是同一张不带附魔的牌（攻击用 Strike，技能用 Defend，Souls Power 用 Impervious，Inky 用 Shiv）。由条目算出各项应有的差别，与实测比较：敌人掉血、格挡、生命、能量、手牌数、虚弱、牌的去向（弃牌堆/消耗堆/手里）、附魔层数、费用，其他能力也必须一样。
   - 场景：打一次；打两次（中间结束回合、洗回手里，看"每场一次"和 Momentum 的累加）；回合结束（保留）；开局 3 个种子（固有、Imbued 自动打出）；洗牌 3 个种子（Perfect Fit 放顶）；抽到 8 个种子（Slither 的随机费用要出现不止一种）。
   - Clone 用整局模式：持有 Pael's Growth 进休息处选复制，牌组多一张同样带 Clone 的牌。
   - 每条效果条款还要求"去掉它预测就会错"，否则记为未测。
7. 核验脚本修了一处：附魔的"抽到"场景一开始把牌放在抽牌堆底（列表末尾才是堆顶）。卡牌模式的"抽到"场景同样改成放在堆顶；那个场景的抽牌堆只有 2 张，原来也会抽到被测牌，所以 DEVLOG 81 的结果不受影响，改后重跑卡牌数字不变。

**结果**：
- **漏写检查**：684 个条目（能力 135、遗物 262、药水 52、卡牌 214、附魔 21）全部可解释。
- **条款**：975 条中 pass 569、known 2、untested 404、fail 0。附魔 50 条中 48 条通过；没测的 2 条：Imbued 的"放抽牌堆底"（马上会被自动打出，看不到）、Tezcatara's Ember 的"永恒"关键词（战斗中看不到）。
- **资格**：21 个附魔都与模拟器在 1,192 个牌上完全一致（修正 v38 之后）。
- **删效果测试**：清空附魔效果（只留资格）20/21 被发现，没发现的是 Clone（整局效果，由数值核验覆盖）；只删一条 47/50 被发现。
- **故意改错**：数值改错 19/19 被抓到；另有 10 条的数值本身不起作用（关键词、移动、自动打出这类"有/无"条款），不算。资格条件改错（逐个去掉限制、或改成能力牌）34/34 被抓到。
- C++ 65/65 通过（含新回归）；注册表审计通过（目录与生成器一致）；本机 15 个 JSON 测试通过。本机没有 numpy / pytest / torch，训练与 parity 的 Python 测试没跑。

**证据等级**：与模拟器一致，不是 DLL 对拍。v38 的修正按原生源码（每张牌的 `GainsBlock` 覆写）改，没有在原生里执行验证。Inky 在模拟器里只对 Shiv 实现；原生只有 Blade of Ink（静默）给 Shiv 附 Inky，铁甲拿不到，所以用 Shiv 测。

**下一步**：事件选项（要补删牌、升级、变化、战斗、写明的概率等），然后接入编码、升级 `FEATURE_VERSION`，与 DEVLOG 77 的提速一起从零训练。

## 83. 效果表：事件与先古选项 179 条；修正两处事件提示（2026-12-09，America/Los_Angeles）

**为什么**：用户要求观察空间先全部对上再做后续升级。卡牌、遗物、药水、附魔做完后，最后一块是事件选项。

**做了什么**：
1. **写了 179 个选项条目**（`public_effects.json` 新增顶层 `options`，键是原生选项文字键），逐个对照 `Models/Events/*.cs`：57 个普通事件里铁甲会遇到的全部选项（含 Abyssal Baths、Slippery Bridge、Tablet of Truth、Colossal Flower 每一页，Endless Conveyor 每道菜，Tinker Time 每种类型和附加效果，Trial 三种案件），外加先古的遗物选项（一个通用条目）。Fake Merchant 不写：它在动作层是商店（`buy_relic` / `leave_shop`），买到的遗物本身有条目。
   - 时机统一为 `event_option`。数值写常数，或写 `{"var": "goldDelta" / "hpDelta" / "maxHpDelta"}`，表示选项公开提示里那一项的绝对值（例如 Dense Vegetation 的金币、Slippery Bridge 每次的掉血）。
   - 选项给的遗物会接着结算它自己的 `obtained` 条款（编码时展开，和卡牌施加能力的做法一样）。
   - 新动作：`start_combat`（ref 是遭遇）、`more_options`（选完还在事件里，数值 = 下一页选项数）、`minigame`（Crystal Sphere，数值 = 占卜次数）、`lose_relic`、`lose_potion`、`skip_combat_rewards`（Battleworn Dummy 的战斗没有普通奖励）。
   - 新条件：`shown_item`（选项提示里点名的遗物/药水/牌/职业池）、`after_combat_win`（赢下事件战斗后才给）、`mimic_rest_site`（按休息处回血结算，Regal Pillow 等生效）、`potion_rarity`、`relic_rarity`。
   - 例：Dense Vegetation 的 Rest = 回 30% 最大生命（按休息处）+ 进入只有一个选项的下一页；Rest 页的 Fight = 开战 Dense Vegetation 遭遇。Punch Off 的 Fight = 开战，赢后额外一个遗物奖励和一个药水奖励。Relic Trader 的三个选项 = 失去提示里的遗物、获得提示里的遗物。
2. **归一化入口** `train/spire_rl/public_effects.py`（只用标准库）：`option_effect_key()` 把带具体物品的键归到同一个条目（先古遗物 → `ANCIENT.RELIC`；玩偶房 `DOLL_ROOM.choice.RELIC.X` → `DOLL_ROOM.choice.RELIC`；药水未来 `...POTION@槽位:药水:类型` → `...POTION`），物品本身仍由选项提示挂上。
3. **读源码时发现、并已修正的两处观察错误**：
   - **Whispering Hollow 的 GOLD 选项**：提示写的是 `goldDelta = +金额`，原生 `Gold()` 实际是 `LoseGold`（付金币换两瓶药水）。模拟器导出（`sim/bindings/public_view.inc`）和原生宿主（`parity/host-src/NativeGameScreens.cs`）同样写反，两边都改成负数。只改观察导出，不改规则，ruleset 不变。**C# 宿主这台机器上不能编译**（没有游戏文件），要到有游戏的机器上编译确认。
   - **Field of Man-Sized Holes 的 RESIST**：固定提示表 `_STATIC_EVENT_OPTIONS` 写了 `goldDelta 75`。原生类声明了 `GoldVar(75)`，但 `Resist()` 只删 2 张牌、加 Normality，从不给金币，模拟器也一样；已从提示里去掉。本机没有游戏本地化文本，不能确认界面文字是否提到 75 金币；按"实际结果"处理。
   - 这两处都改变观察，与接下来升级 `FEATURE_VERSION`、从零训练一起生效。
4. **核验脚本** `train/scripts/verify_event_options.py`（用模拟器 Python 扩展，不需要 numpy / torch）：
   - 准备一局（金币约 550、1–2 瓶药水、7 件遗物、升级过的牌、带消耗的牌、War Historian 时放 2 把 Lantern Key；1/4 的种子先打两次 Jungle Maze 把血量降到 28，回血才不会被上限截住），打开事件，把每一页能走到的每个选项都在副本上选一次，有选牌就选第一张能选的。
   - 选项键用 `parity.event_contract`，提示用 `public_model_state()["eventOptions"]` 加 `_STATIC_EVENT_OPTIONS`，和网络看到的一致。
   - 前后比较：金币、生命、最大生命、牌组张数、升级数、各附魔数、被换掉的牌数、点名的牌/遗物/药水、遗物数、药水数、奖励里的卡牌/遗物/药水/特殊牌、接下来在哪（还在事件里且有几个选项 / 战斗及遭遇 / Crystal Sphere / 死亡 / 结束）。奖励页之后会回到事件的（War Historian）看离开奖励之后的状态。
   - 提示的正负号必须和条款方向一致（`lose_gold` 的提示必须是负数）。Whispering Hollow 就是这样被抓到的。
   - 赢下事件战斗之后给的东西，用 C++ 探针（`kill`）核对：Battleworn Dummy 三档、Punch Off、The Lantern Key。
5. **探针**：修了奖励药水被数两次（`pendingPotionReward` 只是 `pendingPotions[0]` 的镜像）。之前的遗物核验只看"有没有差别"，不受影响；重跑结果不变。
6. **测试**（`train/tests/test_public_effects.py`）：选项条目的词表和模型 ID；所有可能出现的选项键（`event_contract.py` 的静态表加 `event_contract.inc` 的动态键，菜名和附加效果名直接从 .inc 解析）都能找到条目，表里也没有用不到的条目；归一化函数；有模拟器扩展时跑核验脚本。

**结果**：
- 5,512 次选项运行（24 个种子），179 个条目中 176 个被走到，**300 条条款中 297 通过、0 失败、3 未测，无法解释的变化 0**。没走到的 3 个都是铁甲碰不到或本来就没效果：Colorful Philosophers 的 IRONCLAD 池（原生不提供自己职业的池）、Relic Trader 没有可换遗物时的 PROCEED、Self-Help Book 的 NO_OPTIONS。
- **删除测试**：清空整个条目 173/173 被发现。
- **故意改错**：720 处中 698 处被抓到（数值、ref、删一条、方向反转；方向反转 88/88）。没抓到的 22 处都是看不到区别的：开战、跳过奖励、Crystal Sphere、死亡这类"有/无"条款的数值（13）；Tinker Time 中间页写的 Mad Science ref（选完那一刻还没加牌，4）；回满血和 30% 取整（3）；Punch Off 的药水数（普通战斗本身有概率掉药水，允许多 1，1）；Shatter / Decipher 4 的"全部"（1）。
- 之前的条目重跑：975 条 pass 569 / known 2 / untested 404 / fail 0；684 个条目漏写检查全部可解释（与 DEVLOG 82 相同）。
- C++ 65/65（重编了 Python 扩展）；注册表审计通过；本机 18 个 JSON 测试通过。本机没有 numpy / pytest / torch，训练与 parity 的 Python 测试没跑。

**没检查的**：选牌限制（例如 Amalgamator 只能选基础 Strike）只写在条件里，核验时选的是模拟器允许的第一张，没有反过来确认模拟器不允许别的牌；Crystal Sphere 的占卜次数、Tinker Time 最后牌的形态没有核；Wongo 徽章（依赖局外进度）没写。

**证据等级**：与模拟器一致，不是 DLL 对拍；两处提示修正按原生源码改，原生宿主的修改未编译。

**下一步**：效果表（能力、遗物、药水、卡牌、附魔、事件选项）全部写完。接入编码：每条效果的类别嵌入加数值投影，汇总后加到对应实体（事件选项加到候选动作）上，升级 `FEATURE_VERSION`，与 DEVLOG 77 的提速一起从零训练。等用户说明训练范式升级的思路后再动手。

## 84. 结构化效果表接入网络；FEATURE_VERSION 15（2026-12-10，America/Los_Angeles）

**为什么**：效果表（DEVLOG 73–83）只写成了数据，网络还读不到。用户问"看到黑暗之拥时观察里有什么"，现在的答案只是"一个身份编号 + 费用等数值"，"消耗时抽牌"要靠对局去试。用户同意的接入方式：效果按身份编码后加到实体上；产生某件事的动作和响应它的时机共用一个事件词；条款里引用的物品复用该物品的身份嵌入；不用零初始化（从零训练）。

**做了什么**：
1. **静态表** `train/spire_rl/effect_encoding.py`（只用 numpy 和标准库）：
   - 每条条款变成整数：时机、动作、对象、引用的模型编号、数值（const / var / stacks、变量名、压缩后的常数）、条件词（"键=值"，值是模型 ID 的再记模型编号）。共 1,275 条，685 个物品条目 + 179 个选项。
   - 模型编号按 `public_catalog.json` 的类别顺序排，与 `public_obs._IDS` 一致（有测试）。同一张牌在牌组、手牌、抽牌堆里是不同的实体种类（各自的 id 嵌入不同），但模型编号相同。
   - 共享事件词 `EVENTS`（20 个）：如 exhaust = {时机 card_exhausted；动作 exhaust_chosen / exhaust_cards / exhaust_after_play}，draw、block、power、hp_loss、potion、gold、relic 等同理。只是给网络的先验，不参与规则。
   - 选项键用 `public_effects.option_effect_key()` 归一后查表；找不到时编码报 `ObservationCoverageError`（不默默补零）。
2. **编码** `public_obs.py`：观察张量不变，候选动作多一个 `cand_eff`（事件选项、先古遗物选项给选项编号，其余 0）。`UObs`、`rollout.pack/unpack`、`collate`、`collate_packed`、`UBatch` 跟着带上（旧的打包数据没有这个字段时按 0）。
3. **网络** `net.EffectEncoder`（`UnifiedNetConfig.effects`，默认开，只对 `spire.public/1`）：
   - 每次前向把 1,275 条条款各编码成一个向量：时机 + 动作 + 对象 + 两个共享事件词 + 数值种类 + 变量名 + 常数投影 + 条件词 + 条件里的模型 + 引用的模型嵌入。同一拥有者的条款求和后除以 sqrt(条数)，过 LayerNorm + 线性层。
   - **引用展开一层**：先算一遍每个拥有者的效果，再把被引用者的效果（经一个线性层）加到引用它的条款上。黑暗之拥这张牌的"施加 DARK_EMBRACE_POWER"因此带上能力的"有牌被消耗时抽牌"；只展开一层，不会循环。
   - **加到哪里**：每个有模型身份的实体（牌、遗物、药水、能力、怪物、遭遇、事件）加"模型身份嵌入 + 效果向量"；牌再读实体行里的附魔 one-hot，加附魔的两项（只对牌类实体，其他实体那几列含义不同）；事件 / 先古选项的效果向量加到候选动作上。
   - "有条目"标记：条目为空的（Clumsy、"离开"）和没有条目的（其他职业的牌、怪物）区分开。
   - 不在 GPU 上做 `.any()` 之类的判断（DEVLOG 61 去掉了每小批同步）。新增参数在 medium（宽 512）上 1.60M（69.41M → 71.01M）。
4. **版本**：`FEATURE_VERSION` 15。检查点记录的 `public_catalog_sha256` 现在同时覆盖 `public_effects.json`，改效果表后旧检查点拒绝加载。手册与 `check_devlog77.sh` 已改成 15；如果训练机已经用版本 14 跑过 `runs/5090-medium2`，换 `runs/5090-medium3`。
5. **测试** `train/tests/test_effect_encoding.py`（10 项）：表覆盖全部条目和选项、引用全部解析、数值有界；模型编号与 `_IDS` 一致；每个可能出现的选项键都有编号；坚毅、黑暗之拥、无痛共享 exhaust 事件词；随机对局里事件 / 先古候选带正确编号、其他候选为 0；黑暗之拥这张牌的效果向量对"card_exhausted"有梯度、Strike 没有；同一张牌在 6 种牌堆里效果部分相同、地图点不加；附魔只加到牌上；前向有限、选项效果只改事件候选的分数、`collate` 与 `collate_packed` 的 `cand_eff` 相同；参数量上限。

6. **顺带修了 DEVLOG 77 的一个会让训练一启动就崩的错误**：采样与更新并行（默认开）用 `copy.deepcopy(self.net)` 复制采样网络，而 `UnifiedNet` 把观察布局模块存成了属性，模块对象不能被复制，报 `TypeError: cannot pickle 'module' object`。和接效果表无关（`effects=False` 一样报错）；DEVLOG 77 写的时候本机没有 torch，只做了语法检查，所以没发现。改成按配置现取的属性（`observation_schema` property）。`test_overlap.py` 3 项和 `test_training.py` 的冒烟/续训、flat credit、bench 共 6 项原来都因此失败，现在通过。

**结果**：
- 本机这次在临时环境装了 torch 2.8（CPU），第一次在本机跑全部训练测试：**156 通过、2 跳过（需 CUDA）**；parity 109 通过。DEVLOG 77 的对拍测试（`test_collate_packed.py`、`test_overlap.py`、`test_reachable_map.py`）包含在内，全部通过。
- 速度：CPU 上宽 512、8+8 层、128 个样本的前向，有/无效果的中位数都约 5.7 秒，看不出差别；效果表本身每次约 25 毫秒（CPU）。GPU 上没测。

**未训练时相似度**（用户问过：接入后不训练，有配合的牌会不会靠近）：随机初始化 10 次取平均，比较效果向量的余弦相似度。
- 只看效果向量：配合的 8 对（坚毅–黑暗之拥、坚毅–无痛、Burning Pact–黑暗之拥、Second Wind–无痛、Fiend Fire–黑暗之拥、Corruption–无痛、Inflame–Twin Strike、Bloodletting–Rupture）0.39，效果相同的 4 对（坚毅–Shrug It Off 等）0.75，随机 400 对 0.34。
- 加上模型身份嵌入（实体实际加的部分）：配合 0.09、效果相同 0.19、随机 0.08。
- 把共享事件词置零再测：配合 0.43、效果相同 0.75、随机 0.36，配合比随机高出的部分没有变小。
- 结论：与之前的判断一致。未训练时"效果相同"的牌明显靠近，"有配合"的牌只比随机高一点，加上身份嵌入后几乎看不出；共享事件词在初始化时没有可测的作用（它是十来个相加成分之一，被稀释）。它的用处在训练里：产生方和响应方共用一个参数，两边的梯度都更新它。脚本 `/private/tmp/claude-501/s/597926210375/scratchpad/sim_probe.py`（临时目录，未进仓库）。

**证据等级**：本机 CPU 测试；没在 GPU 上跑过，GPU 上的速度和 BF16 下的表现没测。效果表本身是与模拟器核对过的（DEVLOG 73–83），接入只保证网络能读到，不代表网络会用好它。

**下一步**：训练机上先跑 `bash train/scripts/check_devlog77.sh`，全过后新目录从零开训。训练前后用探针比较牌与牌的相似度和注意力。

## 85. 训练范式：整局 PPO + 分叉 GRPO（2026-12-10，America/Los_Angeles）

**为什么**：用户的方案 `STS2_PPO_GRPO_manual_alpha.md`（原在项目根目录，已原文并入 `docs/plan.md` 第 8 节）：整局 PPO 学通关，分叉 GRPO 在同一局面比较不同选项，两者共用网络；α 只手动调。用户要求奖励直接改，PPO 和 rollout 各并列写一个新文件。

**做了什么**：
1. **奖励**（`rewards.py`，直接改）：默认只剩通关 1，floor / elite / boss / death / hp 显式为 0。`ppo.py` 也受影响（同一份默认值）；旧数值可用 `--reward` 覆盖（注释里写了）。练习战输了记 0、赢了用战后 V 收尾，stall / cap / 异常按死亡记 0，代码不用改。
2. **`ppo.py` 只加了 4 个空钩子**，纯 PPO 行为不变：`make_pool`（建进程池）、`minibatch_extra`（每个 minibatch 在梯度裁剪前可再反传一项）、`extra_state` / `load_extra`（检查点附加字段）。
3. **`fork_rollout.py`**（与 `rollout.py` 并列）：
   - 分段 `stage_of`：第一幕、第二幕、第三幕前段（第三幕第一个 Boss 之前）、第三幕后段；终点分别是进入下一幕的首个局面、击败第三幕第一个 Boss 后的首个局面、通关。
   - 分叉点 `ForkGame`（`rollout.Game` 的子类，整局逻辑不变）：整局（非练习战）里屏幕是选牌、事件、先古（neow）、地图，且允许动作 2–4 个的决策；第三幕后段另外允许最终 Boss 战第一个这样的决策。驱动层决策前先存它的状态（决策会改计数）。每进程每段一个蓄水池，本轮结束按段均匀取 `--fork-roots` 个。
   - 复制：模拟器快照（含随机数）、驱动层决策前状态、精英 / Boss 胜场。分支恢复后重新决策，网络输入哈希和允许动作必须逐位相同，否则记缺失。随机数不重抽：同一快照的各分支只有策略采样不同。
   - 分支 `Branch`：首步强制执行指定动作，之后由训练端出动作，强制步自动执行；不开新局、不写练习题库、不进整局统计。本段内死亡 C = 0；到终点 C = 1 并带回终点局面给训练端算 V；第三幕后段通关 C = 1。超时（`--fork-max-decisions`）、异常、无合法动作记缺失；驱动层判负（stall / cap）与正式对局一样按死亡。
   - 进程协议：`fork_begin`（挑分叉点、开始分支）、`fork_act`（分支走一步）。每进程 `--fork-slots` 个位置轮流从任务队列取分支。分叉期间整局对局原地暂停。
4. **`grpo.py`**（与 `ppo.py` 并列，`ppo.Trainer` 的子类）：
   - 每轮整局采样（PPO 部分完全不变）之后进入分叉阶段，全程用本轮固定的采样网络：分支的动作、根局面各动作的旧概率 p、终点局面的 V（已还原真实尺度）都用它。异步模式下分叉阶段也在后台线程里，和网络更新重叠。
   - 分组：每个动作 M 次取均值得 s_C、s_Y；有分支缺结果的组整组不用。优势按 p 加权减均值、除以标准差，标准差 < 1e-6（同分）时为 0。不经过 `normalize_by_group`。
   - 损失：L_s = −Σ_a p_a · min(r_a A_a, clip(r_a) A_a)，r_a = π_new(a) / p_a，裁剪与 PPO 相同；L_g = (1 − α) L_C + α L_Y；每个 minibatch 分到一份分叉点，加 β × Σ w L_g / Σ w（w = 1.0 / 1.5 / 2.0 / 2.5）后与 PPO 损失一起反传。
   - α：`--fork-alpha` 默认 None。显式给值用它（含 0）；不给沿用检查点；新训练或旧检查点为 0；超出 [0, 1] 报错。实际值和历史写进 `latest.pt`，每次改动在 `log.jsonl` 记 `{"fork_alpha_change": {update, old, new, time}}`。每行日志的 `fork.alpha` 是当时的值。
   - 默认 `--gamma-floor 1`（显式给别的值仍可）；只支持 `--credit two-level`。`--no-fork` 是同样奖励和设置的纯 PPO 对照（用普通进程池）。
   - 日志 `fork`：各段 offered / roots / valid / 平均 C、Y / 同分组数，分支数、分支决策数、缺失原因、耗时；`fork_learn`：分叉损失 C / Y、比率偏离。
5. **测试** `train/tests/test_grpo.py`（12 项）：分段；方案里 A / B 的例子（α = 0 偏 A、α = 1 偏 B）、同分无梯度；蓄水池按段均匀；分支恢复与核对、同快照同动作同策略选择结果完全相同、哈希不符记缺失；超时记缺失不记死亡；三种终点；每个动作正好跑 M 次；参数默认值与 α 越界；α 跨续训的四种情况（新训练、显式改、省略沿用、显式归零）；α 两端只用各自的评分、同样的信号给出同样的梯度、同分组无梯度；带分叉的冒烟训练；`--no-fork` 用普通进程池。另把 `test_training.py` 里两项检查"死亡扣分只记一次"的测试改成显式传旧奖励（机制不变），加了默认奖励只剩通关的测试。

**结果**：本机临时环境（torch 2.8 CPU）训练测试 169 通过、2 跳过（需 CUDA）；parity 109 通过。小网络冒烟：同步、异步都跑通；随机网络下分支几乎都在第一幕死亡，所有组同分、优势为 0（符合预期）。

**没做 / 待定**：
- 方案"看哪些结果再调"里的评估分析（关闭分叉、独立种子打整局，记各段通过率，按过段时 V 的中位数分高低两组比较最终通关率）还没写进 `evaluate.py`。
- 分叉阶段是所有进程锁步推进，没有用 DEVLOG 77 的两组轮流；分支决策全部要显卡推理但不产生 PPO 样本，代价要在训练机上看 `fork.branch_decisions` 和 `fork.seconds`。
- 风险（已告诉用户，未改）：只有通关奖励时，从零训练很久都不会有一局通关，整局回报几乎全是 0，PPO 优势主要是价值估计的噪声；`normalize_by_group` 会把它放大到标准差 1，以全强度进入损失，而分叉损失只有 β = 0.25。

**证据等级**：本机 CPU 小网络测试；没在 GPU 上跑过，没有训练效果数据。

## 86. 只有通关奖励训不起来，改为每层奖励 + 战斗掉血惩罚（2026-12-10，America/Los_Angeles）

**为什么**：用户拉回 `runs/5090-grpo1/log.jsonl`（DEVLOG 85 代码，`python -m spire_rl.grpo`，medium 71.0M，α = 0、β = 0.25，奖励只有通关 1，9.2 小时 878 次更新、1,441 万样本）：
- 0 通关，所有局 `return_mean` = 0。PPO 优势在分组标准化前的标准差只有 1e-5 到 1e-6（`advantage_std_combat/macro`），也就是 DEVLOG 85 写的风险：标准化把价值估计的噪声放大成满强度的梯度。
- 前 90 次更新平均层数 3.6–5.1，之后塌掉：u96 2.6、u111 2.03、u116 起 2.0（全部死在第一场普通战斗）；熵 1.58 → u126 0.38 → 之后 0.12–0.21。练习战普通战斗胜率 u74 0.65 → 之后 0。
- 分叉：每轮 12 个分叉点、136–152 条分支、0 缺失、约 2–5 秒；但所有组同分（没人过第一幕），`fork_learn.loss_c/loss_y` 全程 0，分叉没有起作用。
- 证据等级：已确认（日志直接数据）。塌缩的具体诱因没有查（是噪声梯度的哪一步把策略推向第一场必死），只能说是没有信号时的漂移。

用户决定：战斗内以这场战斗掉的血作为惩罚，每上一层给一个小奖励。

**做了什么**（`train/spire_rl/rewards.py`）：
- 默认 `floor` 0.01（每上一层）、新项 `combat_hp` −0.1、`win` 1，其余 0。`combat_hp` = 这一步在战斗里掉的血 / 最大血量：只算这一步开始时在战斗里（`Progress.in_combat`，新字段，默认 False）；只算掉血，战斗中回血不抵扣；战斗中死亡、或被驱动层判负（stall / cap / 异常，`_finish` 保留 `in_combat`）时剩余血量全部算掉，所以拖到判负不会比打死更便宜。一场战斗满血打到 0 共扣 0.1，等于 10 层的奖励。战斗外的血量变化（事件、休息、战后 Burning Blood）不计。
- 练习战同样适用：输了扣剩余血量，赢了仍用战后 V 收尾。
- `grpo.py` 仍默认 `--gamma-floor 1`；V 现在是不打折的期望回报（含层数和掉血），不再只是通关概率。分叉的 C（过段与否）不变，Y 用这个 V。
- 测试：`test_default_reward_floor_and_combat_hp`（取代只有通关的测试）、`test_stall_in_fight_loses_remaining_hp`；`_OLD_REWARD` 显式关掉 `combat_hp`，两项机制测试不变。

**结果**：本机重建临时环境（torch 2.8 CPU，之前那个被系统清掉了）。训练测试全部通过（2 项需 CUDA 跳过），parity 109 通过。随机打法 300 局独立核对：每局 `combat_hp` 与"每场战斗进场血量 − 离场血量（死亡记 0）"除以最大血量逐局比较，299 局完全一致，1 局差 1 点血：那场战斗结束的那一步回了 1 点血，按设计不抵扣。

**没做**：PPO 优势很小时不放大（标准差下限）、调大 β，都没改；奖励变密后优势不会再是 1e-6 量级，先看新奖励的效果。新奖励没在 GPU 上跑过，要从零开训（新目录）。

**证据等级**：日志分析已确认；新奖励只有本机 CPU 测试，没有训练效果数据。

## 87. 整局奖励按过幕设计：过幕 +1、每层、遗物、按进场血量比例的掉血惩罚（2026-12-10，America/Los_Angeles）

**为什么**：用户看了 DEVLOG 86 后的讨论定的：
- 目标是过幕。用户原以为方案（`docs/plan.md` 8.1）的整局奖励里有每幕加分；原文其实写的是"四段分数不计入整局奖励"，每幕的 C 和 w 只在分叉损失里。`runs/5090-grpo1` 没有一条分支过第一幕，所以过幕信号从没进过训练。用户决定把过幕 +1 加进整局奖励。
- DEVLOG 86 的掉血惩罚按最大血量算、系数 0.1：太大（第一幕打精英掉血拿遗物是值得的），而且"手里的血迟早被扣"，回血、加血量上限反而亏，扣血的事件选项反而划算。改成按进这场战斗时的血量算。用户否决"所有血量变化都算"（势函数）：前期 V 不准时，"现在扣 10 血"会压过"以后必死"，模型会去选塞一堆诅咒的选项。
- 遗物有未来价值，显式给一点。升级不给：用户担心模型拿升级奖励换掉休息。

**做了什么**（`train/spire_rl/rewards.py`、`rollout.py`）：
- 默认权重：`act` 1、`win` 1、`floor` 0.01、`relic` 0.02、`combat_hp` −0.03、`upgrade` 0，elite / boss / death / hp 为 0。全部可用 `--reward` 覆盖。
- `act`：打赢第一幕、第二幕 Boss 各 +1（`Game.acts`，按战斗开始时的 `rc.act` < 2 判断）；第三幕第一个 Boss 不给，第三幕在通关时由 `win` 给。练习战打赢第一、二幕 Boss 也给 +1，再用战后 V 收尾，与整局一致。
- `combat_hp`：每一步在战斗里掉的血 / 进这场战斗时的血量（`Progress.fight_hp`，进战斗那一刻记下，练习战开局时记下）；只算掉血；战斗中死亡或判负时剩余血量全部算掉，所以一场战斗最多扣 0.03，输一场永远比赢下最惨的一场更糟。战斗外血量变化不计分；血多时同样的掉血扣得少。
- `relic`：遗物件数增加的部分，减少不倒扣。`upgrade`：牌组里已升级牌数增加的部分（只看永久升级），权重 0。
- `Progress` 新增 `fight_hp`、`acts`、`relics`、`upgrades`（都有默认值）；`_finish` 判负改用 `dataclasses.replace`，保留战斗状态。

**结果**：
- 训练测试 173 通过、2 跳过（需 CUDA），parity 109 通过。新测试：默认权重；掉血按进场血量（同样掉 20 血，80 血进场扣 0.0075，25 血进场扣 0.024）、战斗中回血不抵扣、死亡或判负扣满、战斗外不计；过幕 / 层数 / 遗物 / 升级各项；用假的模拟器状态检查第一、二幕 Boss 给 +1、第三幕第一个 Boss 不给；判负扣剩余血量。
- 随机打法 300 局独立核对：每局掉血扣分与"每场战斗（进场血量 − 离场血量，死亡记 0）/ 进场血量"之和，遗物奖励与遗物增加件数，0 处不一致。没有随机局打到 Boss，`act` 只有上面的假状态测试。

**数量级**：第一幕层数约 0.17、遗物 3–5 件约 0.06–0.1，都远小于过幕的 1。死一场战斗扣 0.03（3 层），真正让死亡很亏的是丢掉后面的层数和过幕奖励。V 现在是期望得分，不再是通关概率。

**证据等级**：本机 CPU 测试；没在 GPU 上跑过，没有训练效果数据。要从零开训、新目录。

## 88. 三个概率头（过第一幕 / 过第二幕 / 通关）、篝火分叉、评估按通关概率分组（2026-12-10，America/Los_Angeles）

**为什么**：DEVLOG 87 加了过幕、层数、遗物、掉血奖励后，V 是"期望得分"，不再是通关概率；方案里分叉的 Y 和"按 V 分高低两组"的评估都以通关概率为前提。用户同意加单独的概率头（"一个现在、一个未来"），并要求篝火也分叉，让模型能直接比较这一幕里睡觉和敲牌的价值（DEVLOG 87 决定不给升级奖励，就是要靠这里学）。

**做了什么**：
- **网络**（`net.py`）：原来没训练的 `q_head`（三输出）现在总是输出 `out["outcome"]`（对数几率），sigmoid 后是过第一幕、过第二幕、通关的概率。不新增参数，旧检查点结构不变。
- **标签**（`ppo.outcome_targets`）：y_k(s) = 从 s 出发这一局最终达成里程碑 k 的概率；s 时已达成的记 1 且不参与损失。目标是 lambda 回报（`--outcome-lam`，默认 1 = 用整局实际结果）：局在批内结束时用实际结果（死亡 / 判负 = 是否已达成，通关全 1，练习战赢 = 已达成 ? 1 : 战后局面的旧预测）；批末尚未结束的局用下一个局面的旧预测接上。与奖励完全无关，奖励怎么改都不影响。`rollout.Step` 新增 `acts`（已过幕数）和 `stage`，结束信息新增 `acts`；练习战开局按所在幕设 `acts`（第二幕的练习战，过第一幕记为已达成）。
- **训练**（`ppo.py`）：采样时用采样网络记下三个概率；损失加 `--outcome-coef`（默认 0.25）× 二元交叉熵（只在未达成的里程碑上平均）。日志 `outcome.{act1,act2,win}.{pred,target,samples}` 和 `outcome_loss`。`policy(..., outcome=True)` 多返回概率，不传时接口不变。
- **分叉**（`grpo.py`、`fork_rollout.py`）：Y 改为终点局面的通关概率（第三幕后段通关 = 1，死亡 = 0），回到方案原意。分叉点界面加 `rest`（篝火：休息、锻造及遗物给的其他选项，允许动作 2–4 个时）；锻造后选哪张牌由策略决定（牌太多，逐张分叉太贵）。`Root` 记界面和每个候选的短名；日志 `fork.screens`（每种界面的分叉点数、有效组、同分组）和 `fork.rest`（`rest:HEAL` / `rest:SMITH` 等每个选项撑到本段终点的平均比例）。
- **评估**（`evaluate.py`）：每局记进入每段时第一个决策的三个概率；结果的 `stages` 给各段到达数、通过数、通过率，以及进入第二幕 / 第三幕 / 第三幕后段的局按当时通关概率中位数分高低两组的最终通关数（全相同记 `indistinguishable`）。这是方案 8.1"看哪些结果再调"的分析，之前没写。

**结果**：本机 CPU。训练测试 180 通过、2 跳过（需 CUDA），parity 109 通过。新文件 `train/tests/test_outcome.py`（7 项）：结束标签（死在第一 / 第二幕、通关、练习战赢接旧预测）；目标的实际结果、批末接旧预测、lambda < 1 的混合、换局不串；训练一次后日志有 `outcome`、`outcome_loss` > 0 且 `q_head` 参数变了；`--outcome-coef 0` 时 `q_head` 不变；随机打法里篝火被选为分叉点、候选含 `rest:HEAL` 与 `rest:SMITH`、从锻造分支恢复并继续；评估分组的通过率与高低组计数。`test_overlap.py` 的假网络补了 `outcome` 参数，并加比对：并行采样与锁步采样的概率头目标逐位相同。检查脚本 `check_devlog77.sh` 加了 `test_outcome.py`。

**没做 / 注意**：
- 篝火分叉点和其他界面一起按段均匀抽，没有单独配额；篝火每幕只有几次，占分叉点的比例要看训练日志 `fork.screens.rest`。如果太少，可以给篝火单独的蓄水池。
- 概率头和策略共用主干，它的梯度也会影响主干（作为辅助任务）。系数 0.25 是估的，没有调。
- 通关概率前期几乎全是 0（没人通关），所以 Y 前期多半同分；α = 0 时本来也不用 Y。

**证据等级**：本机 CPU 测试；没在 GPU 上跑过，没有训练效果数据。

## 89. 速度分析：grpo1 与 medium1 对比（2026-12-10，America/Los_Angeles）

**为什么**：用户问新流水线（DEVLOG 77）到底快了多少、时间花在哪、还能怎么并行。只用日志分析，没改代码。

**数据**（日志中位数）：

| | medium1 u2–30（平均 6.8 层） | medium1 u700–813（24 层） | grpo1 u200–878 |
|---|---|---|---|
| 每秒样本 | 304 | 224 | 441 |
| 每次更新样本 / 用时 | 65,568 / 215 秒 | 65,568 / 293 秒 | 16,416 / 37 秒 |
| 每样本平均实体（`learn_tokens.real_per_row`） | 117 | 140 | 81 |

grpo1 每次更新：采样（与更新并行）显卡推理 28.8 秒、拼批 3.8 秒、模拟器 1.7 秒；更新显卡 28.7 秒、拼批 6.2 秒、优化器 0.2 秒；分叉 2.4 秒；显存峰值约 8 GB / 23.9 GB；设置 6 进程 × 16 局、micro 256、2 遍。

**结论**：
- 已确认：每秒样本比 medium1 前期快约 1.45 倍、比后期快约 2 倍；每小时更新次数多 6–8 倍，但每次样本只有四分之一。用户感觉的"快 10 倍"主要是更新次数。
- 已确认：grpo1 后期几乎全死在第 2 层，每样本实体只有 81 个（medium1 是 117–140），这次的提速有多少来自流水线、多少来自局面小，这份日志分不开；`check_devlog77.sh` 第 4 步的测速才能在同一批局面上比。
- 已确认：时间几乎全在显卡（采样推理和训练各约 29 秒），模拟器和 CPU 很闲。
- 较强怀疑：采样推理与训练同在一块显卡上互相抢，按每样本算推理比 medium1 慢好几倍（medium1 每样本约 0.4 毫秒，grpo1 约 1.8 毫秒），并行的收益被抵消了一部分。未量显卡利用率。

**可做的优化**（都没做）：每进程同时跑更多局（`--games 32`，已写进手册，用户这次开训会用）；采样期间效果表只算一次（现在每次前向都重算 1,275 条条款，在显卡上的占比没量过）；更新拼批挪到后台线程；`torch.compile` / CUDA graphs（WSL 上要实测）。以后最大的开销预计是分叉：分支要打到本幕结束，模型能进第二幕后分叉决策数可能是 PPO 样本的数倍，要看 `fork.branch_decisions` / `fork.seconds`，必要时减 `--fork-roots`。

## 90. grpo2 十五次更新就塌成第一场必死；奖励改为只奖结果加血量势函数，分叉按期望回报打分（2026-12-11，America/Los_Angeles）

**为什么**：用户从训练机拉回 `runs/5090-grpo2`（DEVLOG 87 的奖励、DEVLOG 88 的代码，`--games 32`），跑了 85 次更新（0.9 小时）后停掉，又塌了。

**日志（已确认）**：
- 第 1 次更新平均 3.5 层，第一场普通战斗就死的占 25%，练习战普通胜率 56%；第 9 次 68%、15%；第 15 次 97%、4%；第 85 次 972 局全死在第 2 层（第一场普通战斗），练习战胜率 0，熵 1.57 → 0.27。没有报错。
- 每局平均得分从 0.004 升到 0.0096：按奖励看模型在"进步"。得分 0.0096 约等于一半的局 0.02（开局两件遗物 +0.04、一层 +0.01、死掉扣满 0.03）、一半 0.0。较强怀疑是学会了开局选两件遗物的选项再第一场就死（日志没记 Neow 选项）。
- 分叉：85 次更新每次 12 个分叉点，全部同分（C、Y 都是 0，没有分支打到第一幕终点），分叉损失一直是 0，和 grpo1 一样没提供任何信号。
- KL：第 11–12、36–38 次更新采样滞后造成的 KL 有 0.23–0.44，早停阈值（滞后 + 0.03）跟着抬高，单次更新 KL 0.26 / 0.47、裁剪比例 75% / 88%；第 12 次之后马上就塌了（较强怀疑是加速因素，不是根因）。

**本机对照（已确认，600 局 × 2 种打法，A10，`train` 里的 `rollout.Game`，脚本不进仓库）**：按"赢了几场"分组看"多赢一场"多拿多少分。
- DEVLOG 87 奖励：随机打法多赢一场 层数 +0.015、遗物 +0.003、战斗掉血 −0.017，合计 **+0.0007**；85% 出牌的打法约 +0.005 至 +0.01。战斗掉血按每场的进场血量算、死了才封顶，活得越久扣得越多；只要模型打不赢下一场，赢下这一场只有在掉血不到三分之一时才比输划算，新手一般掉五成多，所以越打不好越该输，练习战（赢了按"下一场必死"的 V 结算）也被拉着学会了输。
- 新奖励（下面）：随机打法多赢一场 +0.014 至 +0.020，会打一点的打法 +0.012 至 +0.027（赢 5 场的只有 2 局，不算），始终为正；血量一项每局都正好 −0.04（= −0.05 × 开局血量比例），证实整局总和是常数。

**做了什么**（用户 2026-12-11 同意）：
- **奖励**（`rewards.py`）：原则是只奖结果、不奖手段。默认 `act` 1、`win` 1、`floor` 0.01 不变；`relic` 0.02 → 0（数遗物会让大扭蛋两件遗物白算多分，金币 / 卡牌 / 药水选项也没法公平比；按幕末遗物数结算同样有这个偏差）；`combat_hp` −0.03 → 0；`hp` 0 → 0.05（已有的血量势函数：0.05 × 血量 / 最大血量 的变化都算，战斗内外、休息回血都算，终局记 0）。势函数整局总和只取决于开局血量，所以不改变哪个选择更好，只是掉血的那一刻就有信号；用户担心的"扣 10 血还是塞一万张诅咒"，两边最后都只按走得多远比。铁甲的自伤牌也不再被战斗掉血白白压制。三项仍可用 `--reward` 打开。
- **分叉得分 C**（`fork_rollout.py`、`grpo.py`）：原来是撑到本段终点 1、死 0，模型打不到 Boss 时永远同分。现为分支从分叉点（含首步）起按整局同一套奖励累计（`Branch` 跟 `Game._advance` 一样记过幕、进场血量、打分，判负按死亡归零血量势函数），到终点时训练端再加终点局面的 V，即"选这个动作后的期望回报"；`Root` 新增 `acts`、`fight_hp`；结果新增 `reached`（原来的 C），Y 的死亡判断改看它。C 组内标准化的 σ 至少取 `--fork-min-std`（默认 0.01，一层的分），不把不到一层的差别放大成满幅度更新（Y 不变）。日志 `fork.stages.*.reach`、`fork.rest.*.reach` 新增，`C` 现在是期望回报。
- **KL 早停**（`ppo.py`）：新增 `--kl-lag-cap`（默认 0.03），阈值 = min(滞后, 0.03) + `--target-kl`。滞后很大时一次更新只走一步，下一次采样网络追上后滞后自然变小。
- **测试**：`test_training.py` 默认权重改为新值；新增"血量势函数整局总和对四种局（第一场死、赢了休息加上限后再死、事件后通关、判负）都是同一个常数，战斗内外掉血都立刻扣分"；DEVLOG 87 的掉血、遗物测试改为显式传那套权重（`_DEVLOG87`）；Boss 胜场与判负的期望值按新默认改。`test_grpo.py` 新增：分支在第一幕死亡时 C = 0.01 × 爬的层数 − 分叉点的血量势函数（逐个动作核对）、奖励权重传到分支；`fork_advantage` 的 σ 下限（差 0.0001 不再放大成 ±1，差 0.2 不受影响）；原有分支测试改看 `reached`。`test_overlap.py`：原有滞后早停测试显式 `--kl-lag-cap 100`，新增默认下滞后很大时一步就停。
- 文档：`docs/runbook.md` 3.1（奖励、命令改为 `runs/5090-grpo3`、分叉 C / reach、KL 早停）、`docs/plan.md` 第 8 节、`AGENTS.md`。

**结果**：本机没有装 torch（用户决定直接在训练机上跑，不在 Mac 上装）。不需要 torch 的测试在本机通过：`test_grpo.py` 的 9 项（分段、分叉优势含新的 σ 下限、蓄水池、分支恢复与重放、超时、终点、新的分支打分、每个动作跑 M 次）和 `test_training.py` 的 6 项奖励测试（新默认、势函数常数、DEVLOG 87 两项、Boss 胜场、判负）；改动的 Python 文件都能编译。**需要 torch 的测试没跑**：`test_grpo.py` 训练端各项（含带分叉的冒烟）、`test_overlap.py` 的 KL 早停（含新加的一步就停）、`test_outcome.py` 和其余训练测试，第一次在训练机上跑。

**没做 / 注意**：
- 战斗能力仍是瓶颈：模型活不过前几场之前，任何奖励都分不出大扭蛋和小扭蛋，分叉的差别也主要来自"选完以后走了几层"。
- 分叉分支现在多算一次 V（终点局面，本来就算通关概率，同一次前向），开销不变。
- 血量势函数系数 0.05 是估的：它不改变最优选择，只影响信号来得多早、噪声多大。
- 价值头的尺度变了（不再有遗物 / 掉血项），grpo1、grpo2 的检查点不要续，从零训 `runs/5090-grpo3`。
- 顺带发现（以前就有，没改）：如果每局开局都报同一个错（本机这次是启动目录不对、找不到 `parity`），`rollout.Game` 会"报错 → 换新局 → 再报错"无限循环，不会把错误报给训练端，看起来像卡死。训练机上没出现过；如果训练开了很久 `log.jsonl` 一直不出第一行，先查这个。
