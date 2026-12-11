# 训练手册（5090 / Colab L4）

2026-12-01 更新。当前只用本地 **24 GB 笔记本 5090** 和 Google AI Pro 订阅自带的 **Colab L4（24 GB）**，不使用 A100。主力网络为 **`medium`（69M）**，`small`（32M）可做对照，`large`（218M）保留配置备查。所有命令直接复制即可。

---

## 1. 本地 5090：更新、编译与版本核对

每次拉完新代码做一次：

```sh
conda activate slay
cd /mnt/c/Users/yebohou/SlayTheModel
git pull
CXX=g++ python sim/build.py --test --jobs 4
python -c "from spire_rl.sim import sim; from spire_rl import public_obs as p; print(sim.ENGINE_RULESET_ID, p.FEATURE_VERSION)"
python -m pytest -q train/tests
```

**正常的样子：**
- 编译末尾：`65/65 test programs passed`
- 版本输出：`native-41cef1ea-port-v38 15`
- 测试全部通过（效果探针没编译时，`test_effects_match_the_simulator` 显示 skipped，正常）

> 首次设置提醒：Windows NVIDIA 控制面板 → 管理 3D 设置 → “CUDA - Sysmem Fallback Policy” 设为 **Prefer No Sysmem Fallback**（代码也已内置 `--max-vram-frac 0.92` 防溢出）。旧的无用运行目录可删掉腾空间：`rm -rf runs/5090-train4 runs/bench-micro runs/5090-large`。

### 1.1 DEVLOG 77 提速版：第一次先跑检查脚本

这一版改了采样和拼批方式（结果与旧版逐位相同，有测试证明），并把地图改成只保留可达节点（观察版本 14）；DEVLOG 84 又把结构化效果表接进网络（观察版本 15）。**旧检查点不能用，要从零开训**。拉完代码、编译完，先跑：

```sh
bash train/scripts/check_devlog77.sh      # 约 10～15 分钟，不训练、不写存档
```

输出全在 `check-devlog77.txt`，把它发回来。**第 2 步（对拍测试）没全过就不要开训。**

---

## 2. 测速与显存检查（`--bench`）

正式开跑前花 2 分钟测一次速度和第三幕高压显存，**不创建目录、不写存档**：

```sh
# 本地 5090 测主力 medium（想测 small 把 medium 换成 small）
python -m spire_rl.ppo --run runs/bench --size medium --machine 5090 --bench 2>&1 | tee bench-5090.txt
```

```sh
# Colab L4 上测速
python -m spire_rl.ppo --run runs/bench --size medium --machine l4 --bench 2>&1 | tee bench-l4.txt
```

**正常的样子：**
- `late-game stress` 行的 `peak reserved` 明显小于 `23.9 GiB`（`medium` 通常不到 12 GiB）；
- Windows 任务管理器里“共享 GPU 内存”不涨；
- `sampling` 行里 `wait for simulator` 远小于 `network`（说明显卡和模拟器在交替干活，DEVLOG 77）；
- 最后一行 `parallel (sampling while updating)` 给出采样与更新同时跑时的实测速度和瓶颈（DEVLOG 77）。

---

## 3. 本地 5090 训练与评估

```sh
conda activate slay
cd /mnt/c/Users/yebohou/SlayTheModel
python -m spire_rl.ppo --run runs/5090-medium2 --size medium --machine 5090 --hours 11.5
```

- **新目录**：观察版本现为 15（DEVLOG 84），用新目录 `runs/5090-medium2` 从零开训；如果训练机上已经用版本 14 跑过 `runs/5090-medium2`，它不能续，改用 `runs/5090-medium3`（下面命令里的目录同样替换）。旧的 `runs/5090-medium1` 留着别删，不能续。
- **更新更频繁**：每次更新 16,384 个样本（原 65,536），所以 `log.jsonl` 行数约是原来的 4 倍；每行完成的局数变少，`floor_mean` 单行波动更大，看趋势时取几十行平均。
- **采样与更新并行**（DEVLOG 77，默认开）：后台采下一批的同时更新网络，所以每批数据来自上一版网络（滞后一次更新）。终端每行的 `samples/s` 是端到端速度；`waited` 是更新完后还要等采样的秒数，接近 0 说明瓶颈在显卡更新。
- **出问题的退路**：在命令后加 `--no-async`（关掉采样与更新并行）、`--no-overlap`（关掉采样重叠）或 `--collate unpack`（回到旧拼批）。后两个不影响训练结果，只是变慢；`--no-async` 会去掉一次更新的滞后，训练过程会和并行时略有不同。
- **停止**：按一次 `Ctrl-C` 后，要等后台正在采的那一批采完（约一两分钟）才存盘退出，那批数据丢弃。
- **定时退出**：跑满 `11.5` 小时后，在当前这次更新做完时自动存盘退出。
- **中途手动停**：按 **一次** `Ctrl-C`，等两三分钟存完盘自己退出（不要连按或直接关窗口）。
- **看实时进度**：另开终端跑 `tail -f runs/5090-medium2/log.jsonl`。
- **1,000 固定种子评估**（约半小时）：
  ```sh
  python -m spire_rl.evaluate --checkpoint runs/5090-medium2/ema.pt --workers 6
  ```

---

### 3.1 PPO + 分叉 GRPO（DEVLOG 85，方案见 `docs/plan.md` 第 8 节）

奖励（DEVLOG 90，只奖结果）：每过一幕 +1（第三幕打完两个 Boss 即通关，由通关 +1 给）、每层 +0.01，加血量势函数 0.05 × 血量 / 最大血量（任何时候的变化都算，终局记 0，整局总和对每局都一样，只让掉血的信号来得早）；遗物、战斗掉血、升级都是 0（`rewards.py`，`ppo.py` 也受影响）。DEVLOG 87 的遗物 +0.02 和战斗掉血 −0.03 让 `runs/5090-grpo2` 15 次更新就塌成第一场必死。联合训练与它的纯 PPO 对照用同一个入口：

```sh
python -m spire_rl.grpo --run runs/5090-grpo3 --size medium --machine 5090 --games 32 --hours 11.5   # 联合训练，α 从 0 开始（grpo1、grpo2 是旧奖励，不要续）
python -m spire_rl.grpo --run runs/5090-ppo-win --size medium --machine 5090 --hours 11.5 --no-fork   # 同样设置的纯 PPO 对照
```

- **α 只能手动改**：续训时加 `--fork-alpha 0.1` 就从这次起改成 0.1，并在 `log.jsonl` 记一行 `fork_alpha_change`（更新次数、旧值、新值）；之后续训不写这个参数就沿用 0.1；要改回 0 必须显式写 `--fork-alpha 0`。超出 [0, 1] 会直接报错退出。
- **对照怎么做**：从同一个检查点复制出两个目录，一个 `--fork-alpha 0`、一个 `--fork-alpha 0.1`，跑相同时长，再用同一批没参与训练的种子评估。
- **`--games 32`**（DEVLOG 89）：每个采样进程同时跑 32 局（预设 16）。grpo1 里模拟器每次更新只用约 1.7 秒、显存峰值约 8 GB，时间都在显卡上，批大一点显卡效率更高；未实测，去掉即回到 16。
- **其他参数**：`--fork-beta 0.25`（分叉损失强度）、`--fork-m 4`（每个动作试几次）、`--fork-roots 2`（每个采样进程每轮几个分叉点）、`--fork-slots 16`、`--fork-max-decisions 3000`。默认 `--gamma-floor 1`。
- **分叉得分 C**（DEVLOG 90）：分支从分叉点起按整局同一套奖励累计，打到本段终点时再加终点局面的价值估计，即"选这个动作后的期望回报"；`reach` 是撑到本段终点的比例（原来的 C）。`--fork-min-std 0.01`：组内差别不到一层的分时不放大成满幅度的更新。
- **KL 早停**（DEVLOG 90）：阈值 = min(采样滞后, `--kl-lag-cap` 0.03) + `--target-kl` 0.03，不再让上一次的大更新抬高下一次的阈值。
- **看什么**：`log.jsonl` 每行的 `fork`：`stages` 下各段见过的分叉点数（offered）、实际分叉数（roots）、有效组数（valid）、平均 C / Y / reach、同分组数（same_C / same_Y，这些组没有梯度）；`branch_decisions`（分支一共走了多少个决策，全部要显卡推理但不进 PPO 样本）、`seconds`（分叉阶段耗时）、`missing`（超时、异常的分支数）。`fork_learn` 是分叉损失。
- **三个概率头**（DEVLOG 88）：网络另外估"过第一幕 / 过第二幕 / 通关"的概率，按每局实际结果训练，与奖励无关（`--outcome-coef 0.25`，0 = 不训练）。日志 `outcome` 下每项的 `pred`（平均预测）与 `target`（平均目标）应该越来越接近；`outcome_loss` 是它的损失。分叉的 Y 用其中的通关概率。
- **篝火分叉**（DEVLOG 88）：`fork.screens` 是每种界面的分叉点数；`fork.rest` 给篝火每个选项（`rest:HEAL` 休息、`rest:SMITH` 锻造）的平均得分 C 和撑到本幕结束的比例 reach，可以直接看模型这一幕里睡觉和敲牌哪个更好。锻造后选哪张牌由策略决定，不单独分叉。
- **评估**（DEVLOG 88）：`python -m spire_rl.evaluate --checkpoint runs/5090-grpo3/ema.pt` 的结果里 `stages` 给各段通过率，以及进入第二幕 / 第三幕 / 第三幕后段的局按当时的通关概率分高低两组后各自的最终通关数（方案 8.1"看哪些结果再调"，决定要不要调 α 时用）。
- **分叉很贵**：每个分叉点要跑 允许动作数 × M 条分支（默认 8–16 条），每条走到本段终点。先看 `branch_decisions` 和 `seconds`，太慢就减 `--fork-roots`。

## 4. Colab L4 训练（Google AI Pro 额度）

Colab 虚拟机断开会清空本地盘，**必须把 `--run` 指到挂载的 Google Drive 目录**（避免与 5090 来回传大文件，推荐在 L4 上独立跑 `small` 对照或单独一轮 `medium`）。

在 Colab 右上角连接 **L4 GPU**（注意不要选 T4，T4 不支持硬件 BF16），依次运行下面 3 个单元格：

**单元格 1：挂载 Google Drive**
```python
from google.colab import drive
drive.mount("/content/drive")
```

**单元格 2：拉取代码并编译模拟器（每次新连虚拟机跑一次，约 2 分钟）**
```bash
%%bash
cd /content
if [ ! -d SlayTheModel ]; then
  git clone -b v111_SF2 <你的仓库地址> SlayTheModel
fi
cd /content/SlayTheModel
git pull
pip install -q -e train
CXX=g++ python sim/build.py --jobs 4
python -c "from spire_rl.sim import sim; from spire_rl import public_obs as p; print(sim.ENGINE_RULESET_ID, p.FEATURE_VERSION)"
```

**单元格 3：启动训练（存档直接写入云盘）**
```bash
!PYTHONPATH=/content/SlayTheModel:/content/SlayTheModel/train \
  python -m spire_rl.ppo \
  --run /content/drive/MyDrive/SlayTheModel-runs/l4-small \
  --size small --machine l4 --hours 11
```
（如果要跑主力 69M，把路径名和 `--size` 改成 `medium` 即可；评估同样把 `--checkpoint` 指到对应目录下的 `ema.pt`，`--workers 8`。）

---

## 5. 续训练怎么做（3 种情况）

只要训练目录里有 `latest.pt`，程序启动时会自动读取模型权重、EMA、优化器状态、步数和价值统计量接着往下训。**注意：同一个训练目录的 `--size` 绝对不能改，代码版本（第 1 步打印的两个号）必须一致。**

1. **同一台 5090 接着跑（最常用，0 搬运）**
   直接原样再运行第 3 节同一条命令：
   ```sh
   python -m spire_rl.ppo --run runs/5090-medium2 --size medium --machine 5090 --hours 11.5
   ```
   终端第一行打印 `resumed .../latest.pt: update XX ...` 即表示续训成功。

2. **Colab L4 断线 / 第二天重连接着跑（0 搬运）**
   重新连接 L4 → 跑第 4 节的 **单元格 1（挂云盘）** 和 **单元格 2（编译）** → 原样跑 **单元格 3**。因为 `--run` 在 Google Drive 里，会自动从上次每 30 分钟存盘的位置继续。

3. **跨机器单向接力（例如周末把 5090 存档搬去 L4 挂机）**
   - 先在原机器按一次 `Ctrl-C` 等看到 `saved ... at update XX` 完全停稳；
   - 把整个运行文件夹（如 `runs/5090-medium2`，含 `latest.pt`、`ema.pt`、`log.jsonl`、`sessions.jsonl`，共约 1.4 GB）完整上传到 Google Drive（例如 `/content/drive/MyDrive/SlayTheModel-runs/5090-medium2`）；
   - 在新机器上保持 `--size medium` 不变，只把 `--machine` 改成当前机器（`l4` 或 `5090`）：
     ```bash
     !PYTHONPATH=/content/SlayTheModel:/content/SlayTheModel/train \
       python -m spire_rl.ppo \
       --run /content/drive/MyDrive/SlayTheModel-runs/5090-medium2 \
       --size medium --machine l4 --hours 11
     ```
   - 跑完要拿回本地时，同样先停稳再整夹拷回覆盖，**切勿拿旧文件覆盖新文件**。

---

## 6. 关键指标与常见报错速查

**`log.jsonl` 重点看这几项：**

| 字段 | 正常表现 | 异常信号 |
|---|---|---|
| `floor_mean` | 从 3.4 慢慢往上涨 | 长期不涨或持续倒退 |
| `practice_by_act` | 随进度把练习算力转移到 `act2`、`act3` | 长期只有 `act1` 或高层胜率不涨 |
| `entropy` | 从 1.5 逐渐收敛到 `0.45～0.65` | 反弹回 `0.8+` 或跌破 `0.1` |
| `learn_s` | 每次更新耗时稳定 | 越来越慢或忽快忽慢 |
| `samples_per_s` | 端到端速度稳定（DEVLOG 77） | 明显掉速 |
| `kl_lag` | 并行时上一版网络和这一版的差距，一般小于 `0.03` | 长期大于 `0.05`（滞后太大，试 `--no-async`） |
| `gpu_memory_gib.peak_reserved` | `< 21.5`（`medium` 一般 `< 5`） | 接近 22 GiB 或 `free_after` 变 `0.0` |
| `value_ev_macro` | 逐渐升到 0 以上 | 一直停在 0 附近 |
| `reasons` | 只有 `died` / `won` | 出现 `error` 或 `no_actions` |

**常见报错处理：**
- **报 `out of memory` 或 `free_after` 接近 `0`**：在原命令后追加 `--micro 128 --micro-tokens 16000`（DEVLOG 77 之前的设置）重新运行；还不行再用 `--micro 64 --micro-tokens 10000`（自动续训，不改梯度）。
- **报 `network config ... differs`**：`--size` 与该目录首次启动不同，查看目录内 `sessions.jsonl` 改回原 `--size`。
- **报 `observation version differs`**：观察空间版本升级过（当前为 `15`），旧检查点不可混用，换一个新的 `--run` 目录从零开跑。

**预设一览：**
- `--size`：`medium`（**69.4M 主力**，宽 512，8+8 层，lr `4.5e-5`） / `small`（31.8M，lr `6e-5`） / `large`（218.1M，lr `3e-5`） / `tiny`（11.4M，lr `9e-5`）。
- `--machine`：`5090`（`6×16` 局，`micro=256`） / `l4`（`min(12, CPU-2)×16` 局，`micro=256`）。
- 每次更新（DEVLOG 77）：`--samples 16384 --minibatch 2048 --epochs 2`；熵衰减、EMA、价值归一化按样本数计（`--ent-samples` / `--ema-samples` / `--value-norm-samples`），总长度与旧版相同。
