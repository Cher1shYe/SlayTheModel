# 结构化效果表（`train/spire_rl/public_effects.json`）

2026-12-08 起草（DEVLOG 73）。目的：让网络直接看到遗物、能力、卡牌等"实际做什么"，而不是只看编号嵌入、靠反复打来学。**不用文字描述**（用户定：文字对小网络太乱），改用固定的类别加数值。

## 格式

每个公开模型编号（如 `CARD.DEMON_FORM`、`POWER.DEMON_FORM_POWER`）对应一张"效果卡"，由若干条效果组成：

| 字段 | 含义 | 例 |
| --- | --- | --- |
| `when` | 时机 | `on_play` 打出时、`turn_start` 回合开始、`card_exhausted` 有牌被消耗后、`passive` 常驻修正 |
| `if` | 条件 | `card_type: Attack`、`nth_attack_this_turn: 3`、`own_turn: true` |
| `do` | 动作 | `apply_power` 施加能力、`gain_block`、`deal_damage`、`draw`、`lose_hp`、`max_energy` |
| `to` | 对象 | `self`、`all_enemies`、`random_enemy`、`own_cards` |
| `ref` | 引用的模型 | `POWER.STRENGTH_POWER` |
| `amount` | 数值 | `{"var": 名}` 读这张牌或这个能力当前的实际变量（升级后的值自动生效）；`{"stacks": k}` = k × 能力层数；`{"const": x}` 固定值 |

- 词表在 JSON 的 `vocab` 中，只追加不改序。
- 卡牌施加能力（`apply_power` + `ref`）时，编码阶段会把被引用能力的效果展开进来，并代入卡牌的实际数值。比如 Demon Form 会展开成"回合开始：获得 3 点力量"。
- 这是按编号查的固定表加上公开数值，原生客户端也能直接用，符合 NoSL。
- 每条都对照 `artifacts/native-source/v0.111.0/MegaCrit/sts2/Core/Models/<source>` 逐行写成，`source` 字段记录出处。

**尚未接入网络**：编码与网络结构的改动、`FEATURE_VERSION` 的升级都在后续步骤，需要从零训练。

## 已完成：铁甲能力卡（19 张，Tank 为多人专属，不算）

| 卡牌（费用 / 升级） | 效果卡（卡牌数值取未升级 / 升级） |
| --- | --- |
| Aggression（1，升级加 Innate） | 我方回合开始、抽牌前：从弃牌堆随机拿层数张攻击牌进手牌，并升级它们 |
| Barricade（3 → 2） | 常驻：回合开始时格挡不清空 |
| Corruption（3 → 2） | 常驻：自己的技能牌费用变 0，打出后消耗 |
| Crimson Mantle（1，7 / 10） | 回合开始：失去 SelfDamage 点血（打几张就是几，无视格挡），然后获得层数点格挡 |
| Cruelty（1，25 / 50） | 常驻：自己的攻击打易伤敌人时，易伤倍率额外 + 层数% |
| Dark Embrace（2 → 1） | 有牌被消耗后：抽层数张。虚无牌在回合末被消耗的，到回合结束后再抽 |
| Demon Form（3，3 / 4） | 回合开始：获得层数点力量 |
| Feel No Pain（1，3 / 4） | 有牌被消耗后：获得层数点格挡（不吃敏捷） |
| Hellraiser（2 → 1） | 抽到带 Strike 标签的牌：自动打出（目标随机） |
| Inferno（1，6 / 9） | 回合开始：失去 SelfDamage 点血；我方回合内受到未被格挡的伤害后：对所有敌人造成层数点伤害 |
| Inflame（1，2 / 3） | 打出：获得力量 |
| Juggernaut（2，6 / 8） | 获得格挡后：对随机敌人造成层数点伤害 |
| Juggling（1，升级加 Innate） | 本回合打出第 3 张攻击牌时：把这张牌的层数份复制品加入手牌 |
| Pyre（2，1 / 2） | 常驻：最大能量 + 层数 |
| Rupture（1，1 / 2） | 我方回合内受到未被格挡的伤害后：获得层数点力量。如果伤害来自正在打出的牌，等这张牌打完再给 |
| Stampede（2 → 1） | 回合结束、自动出牌阶段：从手牌随机自动打出层数张可打出的攻击牌 |
| Stone Armor（1，4 / 6） | 施加 Plating：回合结束前获得层数点格挡；之后每个回合开始（第 1 回合除外）层数 −1 |
| Unmovable（2 → 1） | 常驻：每回合前"层数"次由牌获得的格挡翻倍 |
| Vicious（1，1 / 2） | 自己施加易伤后：抽层数张 |

被引用的通用能力：Strength（常驻：自己的攻击伤害 + 层数）。

## 已完成：怪物能力（55 个怪物专属 + 怪物常用的 10 个通用能力）

DEVLOG 74。"怪物专属"按 DEVLOG 67 的口径（Guarded 是多人专属，不算）。"层数"指能力当前的层数。效果卡里的"自己"是指身上有这个能力的那一方，"对手"是另一方。

**受击反应与防御**

| 能力（谁有） | 效果卡 |
| --- | --- |
| Curl Up（虱子类） | 第一次被攻击牌打中、这张牌打完后：获得层数点格挡，然后移除 |
| Skittish | 每回合第一次被牌的攻击打出血：获得层数点格挡 |
| Slippery | 每次掉血最多 1；每次掉血后层数 −1 |
| Hardened Shell（Skulking Colony） | 每回合最多掉层数点血（双方回合开始都会重置） |
| Hard to Kill | 每次受到的伤害最多为层数 |
| Flutter（Thieving Hopper） | 受到的攻击伤害 ×0.5；每次被攻击打出血，层数 −1；归零后眩晕 |
| Soar（Owl Magistrate） | 受到的攻击伤害 ×0.5 |
| Slow | 你本回合每打出一张牌，它受到的攻击伤害 +10%；它的回合开始时清零 |
| Burrowed（Tunneler） | 格挡不清空；格挡被打破后：眩晕，然后移除 |
| Thorns | 被攻击打中：对攻击者造成层数点伤害 |
| Personal Hive | 被攻击打中：往攻击者的抽牌堆随机插入层数张 Dazed |
| Intangible | 每次掉血最多 1、伤害上限 1；敌方回合结束后层数 −1 |
| Artifact | 抵挡下一个减益，然后层数 −1 |

**成长、反击与对你的惩罚**

| 能力 | 效果卡 |
| --- | --- |
| Enrage | 你每打出一张技能牌：它获得层数点力量 |
| High Voltage / Territorial / Ritual | 它的回合结束：获得层数点力量（Ritual 由敌人施加时，第一回合跳过） |
| Suck | 它的攻击每打出血一次：获得层数点力量 |
| Painful Stabs | 它的攻击每打出血一次：往你的弃牌堆加入层数张 Wound |
| Paper Cuts | 它的攻击打出血：你失去层数点最大生命 |
| Crab Rage（Kaiser Crab 的钳子） | 同伴死亡：获得 6 力量和 99 格挡，然后移除 |
| Ravenous（Corpse Slug） | 同伴死亡：眩晕，并获得层数点力量 |
| Nemesis | 每隔一个它的回合结束：获得 1 层 Intangible，下一次移除，交替进行 |
| Rampart | 你的回合开始：所有 Turret Operator 获得层数点格挡 |
| Plow / Shriek | 被打出血、且剩余血量 ≤ 层数：眩晕，然后移除（Plow 还会清掉力量） |
| Imbalanced | 它的攻击被你完全挡住：眩晕 |
| Asleep / Slumber | 被打出血就醒（Asleep 还会去掉 Plating）；它的回合结束时层数 −1，归零也会醒 |
| Escape Artist | 层数是逃跑倒计时：它的回合结束时 −1，到 1 停住；真正逃跑的是 Thieving Hopper 自己的第 5 招（DEVLOG 75 核验时更正） |
| Battleworn Dummy | 它的回合结束时层数 −1，到 1 时逃跑 |
| Hatch（Tough Egg） | 它的回合结束时层数 −1，归零后孵化 |

**对你的牌施加限制（能力在你身上，或由怪物给你的牌施加 affliction）**

| 能力 | 效果卡 |
| --- | --- |
| Chains of Binding | 你回合内抽到的牌，每回合前"层数"张变为 Bound；每回合只能打出 1 张 Bound 牌 |
| Ringing | 你的所有牌变为 Ringing：每回合只能打出 1 张；回合结束移除 |
| Smoggy | 每回合只能打出 1 张技能牌（打出一张后，其余技能牌在本回合变为 Smog） |
| Tangled | 本回合攻击牌费用 + 层数；回合结束移除 |
| Tender | 你每打出一张牌：本回合 −1 力量、−1 敏捷，回合结束时恢复 |
| Tainted | 你受到的攻击伤害 + 层数；敌方回合结束时移除 |
| Constrict | 你的回合结束：受到层数点伤害（可被格挡）；施加者死亡后移除 |
| Galvanic | 开战时和能力牌进入战斗时：你的能力牌附上 Galvanized；打出带 Galvanized 的牌：你受到层数点伤害（可被格挡） |
| Vital Spark | 开战时：你的技能牌附上 Tainted；打出这样的牌：你获得层数点 Tainted |
| Dampen | 施加者活着期间：你已升级的牌全部降级 |
| Withering Presence | 你每打出 CardsLeft 张牌：往你手牌加入 1 张 Wither |
| Surrounded（Kaiser Crab 战中你身上） | 从背后受到的攻击 ×1.5；你打出牌或使用药水时会转向目标 |
| Back Attack 左 / 右 | 标记这个敌人位于你的哪一侧 |
| Vulnerable / Weak / Frail | 受到的攻击 ×1.5 / 造成的攻击 ×0.75 / 从牌获得的格挡 ×0.75；敌方回合结束时持续回合数 −1 |
| Dexterity | 获得的格挡 + 层数 |

**死亡、复活与召唤**

| 能力 | 效果卡 |
| --- | --- |
| Reattach（Decimillipede 节段） | 还有其他节段活着时，死后复活，回复层数点血；复活中不能被选为目标；死后其他能力全部清除（DEVLOG 76 补） |
| Illusion | 死后在下一个行动中满血复活；复活中不能被选为目标；死亡时清除减益；属于次要敌人 |
| Adaptable（Test Subject） | 死后进入下一阶段；不能被选为目标；战斗不会因此结束；死后其他能力（力量、易伤、Enrage 等）全部清除，Painful Stabs 保留（DEVLOG 76 补） |
| Infested（Phrog Parasite） | 死后召唤 4 只 Wriggler |
| Stock（Axebot） | 死后在原位置补一只 Axebot（Stock 层数 −1） |
| Surprise | 死后召唤 Sneaky Gremlin 和 Fat Gremlin |
| Steam Eruption（Waterfall Giant） | 死后进入"即将爆炸"状态，战斗继续；死后其他能力全部清除（DEVLOG 76 补） |
| Minion | 次要敌人：只剩次要敌人时战斗结束 |
| Thievery / Heist / Swipe | 偷你的金币或牌；它死后作为奖励归还 |
| Possess Strength / Speed | 它从你身上减掉的力量或敏捷，在它死后归还 |

## 自动核验（DEVLOG 75）

`train/scripts/verify_effects.py` 把每条效果放进模拟器跑两遍，一遍有这个能力、一遍没有，比较差别是否和效果卡说的一致。模板按"时机 × 动作"写，不按条目写，新条目直接复用。探针程序是 `sim/tools/effect_probe.cpp`，只新增，不改规则。

```sh
python train/scripts/verify_effects.py --build --cxx <c++ 编译器>   # 链接 sim/build/obj 里的目标文件
python train/scripts/verify_effects.py [--only POWER.X_POWER] [--json out.json]
```

`--completeness` 是漏写检查（DEVLOG 76）：每个能力跑同一套固定场景（出 Strike / Defend / Bash / Bloodletting / Impervious / Inflame、连出 3 张攻击、结束回合、被怪物连打两回合、持有者死亡），有能力和没能力各跑一遍，所有可见差别都必须能被这张卡的某一条解释，解释不了就报出来。

结果分为：pass（一致）、fail（不一致，要查）、known（模拟器与原生在游戏碰不到的情况下不同，已人工确认）、untested（还没有模板）。证据等级是"和模拟器一致"；模拟器本身是读源码移植的，不是 DLL 执行对拍。逐条核验只能检查效果卡写了的东西；漏写检查只能发现固定场景里触发得到的效果。


## 遗物第一批：战斗内的 82 件（DEVLOG 78）

**范围**：从原生 296 个遗物类里，取铁甲能拿到、模拟器已实现（台账 `docs/item-audit.json` 为 ok / fixed）的遗物，按它们重写的原生钩子分类。当时统计成 260 件，漏了 Driftwood 和 Sea Glass（先古 Orobas 提供），实为 262 件，DEVLOG 79 已补：

| 类别 | 件数 | 说明 |
| --- | ---: | --- |
| 只在战斗里起作用（回合开始/结束、出牌后、受伤后、常驻修正等） | **82** | **本批全部写完** |
| 只在拿到时起作用（加最大生命、加牌、删牌、给药水等） | 67 | 拿到后就不再有作用，主要在"选不选它"时有用 |
| 战斗外（进房间、战斗结束、休息处、商店、奖励、地图） | 50 | 其中不少是"进战斗房间时"触发（Vajra、Bronze Scales、Burning Blood 战后回血等），实际影响战斗 |
| 战斗内 + 战斗外混合 | 43 | Kunai、Shuriken、Ornamental Fan、Happy Flower、Pocketwatch 等常见遗物，战斗外的钩子多半只是重置计数 |
| 没有自己的钩子（由别处代码检查是否持有） | 9 | Runic Pyramid、Gremlin Horn 等 |
| 其他组合（拿到时 + 战斗内等） | 9 | Snecko Eye、Fur Coat、Belt Buckle 等 |

**格式的增补**（只追加）：
- 时机：`card_about_to_play`、`block_cleared`、`potion_used`、`shuffled`、`hand_emptied`、`combat_won`、`card_added_to_deck`、`gold_gained`、`self_applied`。
- 动作：`gain_energy`、`lose_energy`、`heal`、`gain_max_hp`、`gain_gold`、`lose_gold`、`hand_draw_add`、`no_energy_reset`、`prevent_extra_draws`、`keep_block_up_to`、`prevent_death`、`hp_loss_add`、`hp_loss_min`、`x_value_add`、`generate_card`、`free_this_turn`、`gain_potion`、`fill_potion_slots`、`discard_and_redraw`、`autoplay_hand`、`exhaust_chosen`、`copy_to_deck`。
- 条件：`turn_is`（第几回合）、`energy_spent_at_least`、`room_type`、`card_upgraded`、`card_enchanted`、`hand_empty`、`per_card_in_hand`、`no_block`、`block_at_least`、`gold_at_least`、`hp_at_most_pct`、`limited_uses`、`choose_from`、`card_pool`、`retain`、`free_this_turn`、`prefer_not_innate`、`all_cards`、`amount_is_damage`、`per_turn_number`、`choose_any`。
- 遗物在公开观察里没有实时变量（只有计数器），所以**数值一律写成常数**（`const`）；"每 N 张"一类用已有的 `every_n_cards`，当前计数由遗物实体上已有的计数器给出。
- 顺带补了 4 个由遗物施加的能力：Vigor、Blur、Self-Forming Clay、Reptile Trinket（临时力量）。

**核验**（模拟器，`verify_effects.py`）：
- 探针新增"遗物模式"：从给定牌组自然开战，带上遗物，开战与第 1 回合的效果都保留；可设金币、药水、遗物计数器，可用药水；手牌费用改报"现在打出要花多少"（含本回合免费）；最大能量类遗物按模拟器的局外算法计入。
- 漏写检查用一套 17 个固定场景（开局、连出攻击/技能/能力、消耗、X 费、升级过的牌、打空手牌、连过三回合挨打、精英战、自伤、打在格挡上、濒死、打赢、用药水、大伤害、计数器差 1 次到阈值），**每一步都比**（不只比最后一步）。82 件全部"所有差别都能解释"。
- **覆盖**：把每件遗物的效果删光再跑，82 件里有 74 件会被发现，说明这套场景确实触发了它们；剩下 8 件没覆盖：Bing Bong、Book of Five Rings、Darkstone Periapt、Dragon Fruit、Lucky Fysh、Meat on the Bone、Tea of Discourtesy（在模拟器里属于局外逻辑，战斗探针碰不到）和 Mystic Lighter（探针造不出附魔牌）。
- **数值**：常见的简单效果（开战/第 N 回合的格挡、能量、回血、掉血、施加能力、全体伤害、多抽牌、最大能量）直接比较有/无遗物在那一回合的差值；会一直保留的量（生命、能力、金币）比较当回合的增量，并检查限定回合的遗物在其他回合没有再触发。28 件遗物的 32 条一致。故意改错（数值 +1、回合换掉）51/51 被抓到。其余条件较多的条款只有漏写检查。
- 原来能力部分的结果不变（删条测试仍 16/16 被发现）。

**其余遗物**：见下一节（DEVLOG 79）。

## 遗物第二批：其余 180 件，铁甲能拿到的 262 件全部完成（DEVLOG 79）

**范围**：DEVLOG 78 剩下的 178 件，加上当时漏掉的 Driftwood、Sea Glass。现在铁甲能拿到、模拟器已实现的 262 件都有条目，JSON 测试 `test_every_ironclad_relic_has_an_entry` 保证不会漏。没有条目的 37 件：
- 台账里其他职业未实现的 35 件；
- Twisted Funnel（静默专属，台账 out-of-scope）；
- 占位用的 Deprecated Relic。

3 件条目为空（原生里没有效果）：Circlet、Fake Merchant's Rug、Wongo Customer Appreciation Badge。顺带补了 Confused 能力（Snecko Eye 施加：抽到牌时费用随机变为 0–3）。

**格式的增补**（只追加）：
- 时机：`obtained`（拿到时）、`card_reward_created`、`rewards_created`、`shop_created`、`rest_site`、`rest_heal`、`room_entered`、`card_reward_sacrificed`、`item_purchased`、`enemy_died`。
- 动作：
  - 牌组：`remove_card`、`transform_card`、`enchant_card`、`return_removed_card`。
  - 奖励：`offer_relic`、`offer_card_reward`、`offer_potion`、`gain_relic`、`card_pool_add`、`extra_card_option`、`reroll_card_reward`、`add_gold_reward`、`add_sacrifice_option`、`force_potion_reward`。
  - 药水：`gain_potion_slots`、`block_potion_gain`。
  - 商店：`price_mult`、`restock_shop`、`buy_everything`。
  - 休息处：`rest_option_add`、`rest_heal_add`、`rest_extra_option`。
  - 地图：`room_types_remove`、`unknown_rooms_are_events`、`golden_path_map`、`free_travel`、`mark_rooms`、`skip_treasure`。
  - 遗物：`replace_relic`、`melt_wax_relic`。
  - 金币：`gold_gain_mult`。
  - 战斗：`set_enemy_hp`、`extra_turn`、`play_count_add`、`power_amount_mult`、`retain_hand`、`add_keyword`、`exhaust_cards`、`randomize_cost`。
- 对象：`deck_cards`、`reward_cards`、`rewards`、`shop`、`rest_site`、`map`、`last_played_card`。
- 条件：
  - 次数与回合：`once_per_combat`、`every_n_turns`、`every_n_this_turn`、`every_n_combats`、`every_n_uses`、`nth_card_this_turn`、`turn_at_least`、`cooldown_turns`、`while_uses_left`。
  - 上回合/本回合：`none_played_last_turn`、`none_played_this_turn`、`played_types_this_turn`、`energy_left_last_turn`、`cards_played_last_turn_at_most`。
  - 房间与幕：`after_rest_site`、`act_is`、`not_final_boss`、`marked_room`、`unknown_room`、`shop_only`。
  - 牌：`ethereal`、`card_rarity`、`card_is`、`only_upgradable`、`gains_block`、`result_upgraded`、`per_n_deck_cards`。
  - 附魔与休息选项：`enchantment`、`enchant_amount`、`rest_option`。
  - 选择方式：`player_chooses`、`random`、`can_skip`。
  - 其他：`no_unblocked_damage_this_combat`、`no_potions`、`wax`、`pct_of_max_hp`、`all_gold`、`relic_pool`。
- `ref` 只能指卡牌、能力、遗物、药水、怪物。附魔和休息选项不是这类东西，所以写进条件（`enchantment: NIMBLE`、`rest_option: LIFT`）。
- **附魔的适用范围**写进条款：
  - Fresnel Lens 只给会获得格挡的牌（`gains_block`）；
  - Pael's Claw 只给 Defend；
  - Electric Shrymp 只给技能；
  - Punch Dagger、Tri-Boomerang、Gnarled Hammer 只给攻击；
  - Royal Stamp 只给攻击或技能。
  - 以后附魔有了自己的条目，可以把这部分挪过去。

**核验**（模拟器，`verify_effects.py`）：
- **探针整局模式**（`"mode": "run"`）：
  - 从给定牌组开始，起始遗物 Burning Blood，60/80 生命、100 金币、1 瓶药水。
  - 用 `RunContext::add_relic` 拿遗物，拿到时的效果都算在内。Dusty Tome 先按事件里的方法准备好那张牌。
  - 之后可以：打普通/精英/Boss 战（敌人血量设为 1）；进休息处、商店、宝箱、问号房；执行任意局外动作。
  - 拿到后要选牌时，取前几张；奖励界面直接离开。
- **整局漏写检查**：14 个场景。
  - 场景：拿到；打普通、精英、Boss 各一场；连打 6 场；连打 5 场精英；休息（低血量）；休息后再打一场；商店买一张牌；开宝箱；问号房；领金币奖励；打开卡牌奖励；结束一回合再打完。
  - 每一步都比：生命、最大生命、金币、药水栏、药水数、牌组（含升级与附魔）、其他遗物、奖励的数量、选牌界面、可选动作、商店价格与售出，以及开战时的生命、能量、敌人、能力、牌堆。
  - 某个已解释的差别改变了牌组或随机数之后，后面只比最大生命、药水栏、遗物、选牌界面。带战斗内条款的遗物，打完一场后也只比这几项。
- **战斗场景**加了 4 个，共 21 个：同回合打出攻击 + 技能 + 能力；连续消耗 5 张；Bash；打易伤的敌人。
- **局外数值核对**：
  - 拿到时：用条款推算的生命/最大生命、金币、药水栏、药水数、牌组张数、遗物件数，都要和快照一致。另外核对指定牌张数、升级张数、附魔张数和层数、变化张数与结果。
  - 战斗胜利后回血、加最大生命；进房间回血、加金币。
  - 休息回血加成、加最大生命；商店价格倍率、补货；金币奖励倍率。
  - 卡牌奖励的升级与附魔；敌人死亡时的能量和抽牌。

**结果**：
- 348 个条目（能力 86、遗物 262）全部可解释。
- 条款 486 条：pass 263、known 2、untested 221、fail 0。
- 已知的模拟器差别：同时持有 Burning Blood 和 Black Blood 时，模拟器战后只回 12，原生回 18。正常游戏里两件不会同时持有，因为 Black Blood 只能由 Touch of Orobas 替换 Burning Blood 得到。
- **删效果测试**：把整件遗物的效果删光，259 件里 250 件会被发现。没覆盖的 9 件：
  - Book of Five Rings、Darkstone Periapt（要加 5 张牌或加诅咒）；
  - Mystic Lighter（要附魔牌）；
  - Dingy Rug（奖励池加入无色牌，要大量抽样）；
  - Juzu Bracelet、Winged Boots、Golden Compass（地图）；
  - Byrdpip（测试牌组里没有蛋；宠物探针看不到）；
  - Fur Coat（按地图坐标标记，探针的战斗不走地图）。
- **只删一条**：115 条里 74 条会被发现。没发现的大多是两条解释同一类差别（如 Bread 的"最大能量 +1"和"第 1 回合能量 −2"），或者场景没走到（Girya 举重、Pael's Wing 献祭、Toy Box 熔蜡）。
- **故意改错**：第一批 32/32，第二批 113/126。没抓到的 13 处，数值本身不代表数量："全部"的 1、回复 100%、Byrdpip 牌组里没有蛋等。

## 药水：模拟器已实现的 52 种（DEVLOG 80）

- 每种药水写 `on_use` 条款，数值写常数；Fairy in a Bottle 写 `passive` 的 `prevent_death`。
- 药水施加的 13 个能力补了条目（Shrink、Clarity、Duplication、Flex Potion、Gigantification、Buffer、Demise、Radiance、Regen、Shackling Potion、Block Next Turn、Speed Potion、Retain Hand）。
- 没写：其他职业 10 种（模拟器未实现）、Cosmic Concoction、Ghost in a Jar、Deprecated Potion。
- 核验：同一场战斗用药水与腰带为空各跑一遍；战斗外在地图和商店各用一次。漏写检查全部可解释，删整种药水 52/52 被发现，故意改错 39/43 被抓到。

## 卡牌：铁甲一局能遇到的全部牌（DEVLOG 81）

- 铁甲 66（另 19 张能力卡见上）、无色 53、诅咒 18、事件/先古 28、状态 12、衍生 14、任务 4，共 195 张；17 张多人专属不写。
- 数值写卡牌变量（升级后的值由观察里的牌面变量给出）；条件里的数值也可以是变量，如 `"hits": {"var": "Repeat"}`。
- 升级后效果不同：两条分别带 `this_upgraded: false / true`。
- 按局面计算：`amount` 写计算后的变量，`if` 写 `bonus`（每单位加成）和 `bonus_per`（计数对象：`own_block`、`exhaust_pile_card`、`strike_card_in_combat`、`target_vulnerable`、`draw_pile_card`、`discard_pile_card`、`card_played_this_combat`、`target_debuff`、`own_strength`）。
- 只有关键词的牌写空条目（关键词已在观察里）。
- 回合末在手牌里的效果用时机 `turn_end_in_hand`；知识恶魔的选择牌用时机 `chosen`。
- 例：
  - Body Slam：`on_play deal_damage opponent {var: CalculatedDamage}`，条件 `bonus {var: ExtraDamage}`、`bonus_per own_block`。
  - Armaments：`gain_block {var: Block}`；`upgrade_card own_cards 1`（`this_upgraded: false`，手牌选一张）；`upgrade_card own_cards 1`（`this_upgraded: true`，`all_cards`）。
  - Regret：`turn_end_in_hand lose_hp self 1`，条件 `per_card_in_hand`、`unblockable`。
- 牌施加的 36 个能力也补了条目（列表见 DEVLOG 81）。
- 核验：同一局面"打出这张牌"与"同位置放无效果的 Wound 不打"对比，另有只持有、结束回合、被消耗的场景；外加总量核对和按局面公式的数值核对。漏写检查 214 张全部可解释；清空整张牌 192/201 被发现；故意改错 221/301 被抓到。

## 附魔：21 种（DEVLOG 82）

- 附魔条目里 `{"stacks": k}` = k × 附魔层数（Amount）。
- 每个附魔一条资格条款：`{"when": "enchantable", "do": "can_enchant", "to": "this_card", "if": {...}}`，条件写原生 `CanEnchant` 在基础规则之外的限制。基础规则所有附魔相同：不是状态/诅咒/任务牌、牌组里不是不能打出的牌、还没有附魔。
  - 例：Sharp `{"card_type": "Attack"}`；Spiral `{"card_rarity": "Basic", "card_tag": ["Strike", "Defend"]}`；Nimble `{"gains_block": true}`（读公开目录 `cardGainsBlock`）；Souls Power `{"has_keyword": "Exhaust"}`；Slither `{"not_x_cost": true}`；Steady 没有额外条件。
- 效果写在这张牌上（`to: this_card`），例：
  - Sharp：`passive attack_damage_add this_card {stacks: 1}`，条件 `powered_attack`。
  - Corrupted：`passive damage_dealt_mult this_card 1.5`；`on_play lose_hp self 2`（`unblockable`）。
  - Goopy：`add_keyword`（`keyword: Exhaust`）；`block_gain_add {stacks: 1}` 和 `{const: -1}`；`on_play increase_self 1`。
  - Sown / Swift / Vigorous / Glam：带 `once_per_combat`。
- 核验：资格条款在 1,192 个牌上与模拟器逐个一致；效果用"带附魔 vs 同一张不带附魔"的对比，预测各项差别并要求其他都一样。附魔 50 条中 48 条通过，数值改错 19/19、资格改错 34/34 被抓到。

## 事件与先古选项：179 条（DEVLOG 83）

- 放在顶层 `options`，键是原生选项文字键；时机统一 `event_option`。带具体物品的键先用 `public_effects.option_effect_key()` 归一（先古遗物 → `ANCIENT.RELIC`，玩偶房遗物、药水未来各一个条目）。
- 数值：常数，或 `{"var": "goldDelta" / "hpDelta" / "maxHpDelta"}` = 选项公开提示里那一项的绝对值。
- 选项给的遗物接着结算它自己的 `obtained` 条款。
- 新动作：`start_combat`（ref 遭遇）、`more_options`（还在事件里，数值 = 下一页选项数）、`minigame`、`lose_relic`、`lose_potion`、`skip_combat_rewards`；新条件：`shown_item`、`after_combat_win`、`mimic_rest_site`、`potion_rarity`、`relic_rarity`。
- 例：
  - Slippery Bridge 的 HOLD_ON：`lose_hp {var: hpDelta}`；`more_options 2`。OVERCOME：`remove_card deck_cards 1`，条件 `shown_item`。
  - Punch Off 的 Fight：`start_combat ENCOUNTER.PUNCH_OFF_EVENT_ENCOUNTER`；`offer_relic rewards 1`、`offer_potion rewards 1`，条件 `after_combat_win`。
  - Whispering Hollow 的 GOLD：`lose_gold {var: goldDelta}`；`offer_potion rewards 2`。
- 核验：`train/scripts/verify_event_options.py`，每页每个选项在副本上选一次，前后比较金币、生命、牌组、遗物、药水、奖励、接下来在哪；提示正负号要与条款方向一致。297/300 通过、0 失败；清空条目 173/173、改错 698/720 被抓到。

## 接入网络（DEVLOG 84，`FEATURE_VERSION` 15）

- 静态表 `train/spire_rl/effect_encoding.py`：把每条条款变成整数（时机、动作、对象、引用的模型编号、数值种类/变量名/常数、条件词及其模型编号）。效果只取决于身份，所以观察张量不变，只给候选动作多一个"选项编号" `cand_eff`（事件选项、先古遗物选项；其余为 0）。
- 网络 `net.EffectEncoder`：每次前向把全部约 1,300 条条款各编码成一个向量（各部分嵌入相加），同一拥有者求和除以 sqrt(条数)，再过 LayerNorm + 线性层，得到每个模型 / 选项一个效果向量。
  - 实体嵌入加上"模型身份嵌入 + 效果向量"。模型身份按模型算，不按实体种类：手牌、抽牌堆、牌组里的同一张牌共享这一部分。
  - 牌上的附魔：读实体行里的附魔 one-hot，加上附魔的身份嵌入和效果向量（只对牌类实体）。
  - 事件 / 先古选项：效果向量加到候选动作上。
  - 引用展开一层：条款引用的模型（施加的能力、给的遗物、加入的牌）先算出自己的效果，再加到引用它的条款上。黑暗之拥这张牌因此带上能力的"有牌被消耗时抽牌"。
  - 共享事件词 `EVENTS`：产生某件事的动作和响应它的时机共用一个嵌入（例如 exhaust_chosen 与 card_exhausted 都是 exhaust），产生方和响应方在输入上有共同成分。
  - "有条目"标记：条目为空的（Clumsy、"离开"）与没有条目的（其他职业牌、怪物）区分开。
- 检查点记录的 `public_catalog_sha256` 现在同时覆盖 `public_effects.json`：改了效果表，旧检查点拒绝加载。
- 测试：`train/tests/test_effect_encoding.py`。

## 下一步

1. 训练机上跑测试，从零开训（`docs/runbook.md`）。
2. 训练前后用探针比较牌与牌的相似度和注意力，看配合是否被学出来。
