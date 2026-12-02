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
- 版本输出：`native-41cef1ea-port-v31 13`
- 测试通过：`116 passed`（无 GPU 时为 `115 passed, 1 skipped`）

> 首次设置提醒：Windows NVIDIA 控制面板 → 管理 3D 设置 → “CUDA - Sysmem Fallback Policy” 设为 **Prefer No Sysmem Fallback**（代码也已内置 `--max-vram-frac 0.92` 防溢出）。旧的无用运行目录可删掉腾空间：`rm -rf runs/5090-train4 runs/bench-micro runs/5090-large`。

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
- `late-game stress` 行的 `peak reserved` 明显小于 `23.9 GiB`（`medium` 通常不到 8 GiB）；
- Windows 任务管理器里“共享 GPU 内存”不涨。

---

## 3. 本地 5090 训练与评估

```sh
conda activate slay
cd /mnt/c/Users/yebohou/SlayTheModel
python -m spire_rl.ppo --run runs/5090-medium --size medium --machine 5090 --hours 11.5
```

- **定时退出**：跑满 `11.5` 小时后，在当前这次更新做完时自动存盘退出。
- **中途手动停**：按 **一次** `Ctrl-C`，等两三分钟存完盘自己退出（不要连按或直接关窗口）。
- **看实时进度**：另开终端跑 `tail -f runs/5090-medium/log.jsonl`。
- **1,000 固定种子评估**（约半小时）：
  ```sh
  python -m spire_rl.evaluate --checkpoint runs/5090-medium/ema.pt --workers 6
  ```

---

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
   python -m spire_rl.ppo --run runs/5090-medium --size medium --machine 5090 --hours 11.5
   ```
   终端第一行打印 `resumed .../latest.pt: update XX ...` 即表示续训成功。

2. **Colab L4 断线 / 第二天重连接着跑（0 搬运）**
   重新连接 L4 → 跑第 4 节的 **单元格 1（挂云盘）** 和 **单元格 2（编译）** → 原样跑 **单元格 3**。因为 `--run` 在 Google Drive 里，会自动从上次每 30 分钟存盘的位置继续。

3. **跨机器单向接力（例如周末把 5090 存档搬去 L4 挂机）**
   - 先在原机器按一次 `Ctrl-C` 等看到 `saved ... at update XX` 完全停稳；
   - 把整个运行文件夹（如 `runs/5090-medium`，含 `latest.pt`、`ema.pt`、`log.jsonl`、`sessions.jsonl`，共约 1.4 GB）完整上传到 Google Drive（例如 `/content/drive/MyDrive/SlayTheModel-runs/5090-medium`）；
   - 在新机器上保持 `--size medium` 不变，只把 `--machine` 改成当前机器（`l4` 或 `5090`）：
     ```bash
     !PYTHONPATH=/content/SlayTheModel:/content/SlayTheModel/train \
       python -m spire_rl.ppo \
       --run /content/drive/MyDrive/SlayTheModel-runs/5090-medium \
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
| `gpu_memory_gib.peak_reserved` | `< 21.5`（`medium` 一般 `< 5`） | 接近 22 GiB 或 `free_after` 变 `0.0` |
| `value_ev_macro` | 逐渐升到 0 以上 | 一直停在 0 附近 |
| `reasons` | 只有 `died` / `won` | 出现 `error` 或 `no_actions` |

**常见报错处理：**
- **报 `out of memory` 或 `free_after` 接近 `0`**：在原命令后追加 `--micro 64 --micro-tokens 10000` 重新运行（自动续训，不改梯度）。
- **报 `network config ... differs`**：`--size` 与该目录首次启动不同，查看目录内 `sessions.jsonl` 改回原 `--size`。
- **报 `observation version differs`**：观察空间版本升级过（当前为 `13`），旧检查点不可混用，换一个新的 `--run` 目录从零开跑。

**预设一览：**
- `--size`：`medium`（**69.4M 主力**，宽 512，8+8 层，lr `4.5e-5`） / `small`（31.8M，lr `6e-5`） / `large`（218.1M，lr `3e-5`） / `tiny`（11.4M，lr `9e-5`）。
- `--machine`：`5090`（`6×16` 局，`micro=128`） / `l4`（`min(12, CPU-2)×16` 局，`micro=128`）。
