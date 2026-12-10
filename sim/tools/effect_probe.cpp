// Effect-catalog probe: builds a combat state from a JSON scenario, runs actions and
// prints a JSON snapshot after each step.  Scenarios come as one JSON array on stdin;
// results go to stdout as one JSON array.  Test-only harness, no rule changes.
#include <algorithm>
#include <cstring>
#include <memory>
#include <iostream>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include "sts2/battle.h"
#include "sts2/monsters.h"
#include "sts2/relics.h"
#include "sts2/run.h"
#include "sts2/relic_card_rewards.h"

using namespace sts2;
using nlohmann::json;

namespace {

CardId card_by_key(const std::string &key) {
    for (int i = 1; i < static_cast<int>(CardId::COUNT); ++i)
        if (card_key(static_cast<CardId>(i)) && key == card_key(static_cast<CardId>(i))) return static_cast<CardId>(i);
    throw std::runtime_error("unknown card " + key);
}

// Same order as EnchantmentId and public_obs.ENCHANTMENTS (DEVLOG 82).
const char *const ENCHANTMENT_KEYS[] = {"NONE", "SOWN", "VIGOROUS", "SWIFT", "GLAM", "CLONE", "SPIRAL", "STEADY",
    "NIMBLE", "INKY", "SLITHER", "PERFECT_FIT", "CORRUPTED", "SOULS_POWER", "SHARP", "IMBUED", "ADROIT", "MOMENTUM",
    "ROYALLY_APPROVED", "GOOPY", "INSTINCT", "TEZCATARAS_EMBER"};
constexpr int ENCHANTMENT_COUNT = static_cast<int>(ENCHANTMENT_LAST) + 1;
static_assert(sizeof(ENCHANTMENT_KEYS) / sizeof(*ENCHANTMENT_KEYS) == ENCHANTMENT_COUNT);

EnchantmentId enchantment_by_key(const std::string &key) {
    for (int i = 1; i < ENCHANTMENT_COUNT; ++i)
        if (key == ENCHANTMENT_KEYS[i]) return static_cast<EnchantmentId>(i);
    throw std::runtime_error("unknown enchantment " + key);
}

// "KEY", "KEY+" (upgraded) or "KEY[+]@ENCHANTMENT:amount" (DEVLOG 82).  An enchantment the card
// cannot take is an error, so a scenario never silently tests a plain card.
Card probe_card(std::string key, std::uint16_t uid, bool upgraded = false) {
    std::string ench;
    int amount = 1;
    const auto at = key.find('@');
    if (at != std::string::npos) {
        ench = key.substr(at + 1);
        key.resize(at);
        const auto colon = ench.find(':');
        if (colon != std::string::npos) { amount = std::stoi(ench.substr(colon + 1)); ench.resize(colon); }
    }
    if (!key.empty() && key.back() == '+') { upgraded = true; key.pop_back(); }
    Card c = make_card(card_by_key(key), upgraded, uid);
    if (!ench.empty() && !card_apply_enchantment(c, enchantment_by_key(ench), amount))
        throw std::runtime_error("cannot enchant " + key + " with " + ench);
    return c;
}

int relic_by_key(const std::string &key) {
    for (int i = 1; i < static_cast<int>(RelicId::COUNT); ++i)
        if (relic_def(static_cast<RelicId>(i)).key && key == relic_def(static_cast<RelicId>(i)).key) return i;
    throw std::runtime_error("unknown relic " + key);
}

int potion_by_key(const std::string &key) {
    for (int i = 1; i < static_cast<int>(PotionId::COUNT); ++i)
        if (potion_def(static_cast<PotionId>(i)).key && key == potion_def(static_cast<PotionId>(i)).key) return i;
    throw std::runtime_error("unknown potion " + key);
}

Encounter encounter_by_key(const std::string &key) {
    for (int i = 0; i < encounter_count(); ++i)
        if (encounter_def(i).key && key == encounter_def(i).key) return static_cast<Encounter>(i);
    throw std::runtime_error("unknown encounter " + key);
}

json powers_of(const BattleContext &b, int monster) {
    json out = json::object();
    for (int i = 0; i < static_cast<int>(PowerId::COUNT); ++i) {
        const int v = monster < 0 ? b.player_power(static_cast<PowerId>(i))
                                  : b.monster_power(monster, static_cast<PowerId>(i));
        if (v) out[std::to_string(i)] = v;
    }
    return out;
}

json card_json(const BattleContext &b, const Card &c) {
    // "cost": what playing it would take now (free-this-turn and cost modifiers included).
    return {{"key", card_key(c.id) ? card_key(c.id) : "?"}, {"cost", b.energy_cost_in_combat(c)}, {"up", c.upgraded}, {"bound", c.bound},
            {"galvanized", c.galvanized}, {"tainted", c.tainted}, {"dampened", c.dampened},
            {"ench", static_cast<int>(c.enchantment)}, {"enchAmt", c.enchantmentAmount}, {"enchOff", c.enchantmentDisabled}};
}

json pile(const BattleContext &b, const Card *cards, int n) {
    json out = json::array();
    for (int i = 0; i < n; ++i) out.push_back(card_json(b, cards[i]));
    return out;
}

json snapshot(const BattleContext &b, bool ok) {
    json s;
    s["ok"] = ok;
    s["outcome"] = static_cast<int>(b.outcome);
    s["turn"] = b.turn;
    s["gold"] = b.gold;
    json relics = json::array();
    for (int i = 0; i < b.relicCount; ++i)
        relics.push_back({{"key", relic_def(static_cast<RelicId>(b.relics[i])).key}, {"aux", b.relicAux[i]},
                          {"aux2", b.relicAux2[i]}});
    s["relics"] = relics;
    json potions = json::array();
    for (int i = 0; i < b.potionSlots; ++i) potions.push_back(b.potions[i]);
    s["potions"] = potions;
    s["combatGold"] = b.combatGold;
    s["escaped"] = b.escapedMonsterCount;
    s["player"] = {{"hp", b.player.hp}, {"maxHp", b.player.maxHp}, {"block", b.player.block},
                   {"energy", b.player.energy}, {"powers", powers_of(b, -1)}};
    s["hand"] = pile(b, b.hand, b.handCount);
    s["draw"] = pile(b, b.draw, b.drawCount);
    s["discard"] = pile(b, b.discard, b.discardCount);
    s["exhaust"] = pile(b, b.exhaust, b.exhaustCount);
    json playable = json::array();
    json targets = json::array();
    if (b.outcome == Outcome::UNDECIDED) {
        for (const Action &a : b.legal_actions()) {
            if (a.type != ActionType::PLAY_CARD) continue;
            playable.push_back(a.hand);
            targets.push_back(a.target);
        }
    }
    s["playable"] = playable;
    s["targets"] = targets;
    s["pending"] = static_cast<int>(b.pending.op);
    json ms = json::array();
    for (int i = 0; i < b.monsterCount; ++i) {
        const Monster &m = b.monsters[i];
        ms.push_back({{"key", monster_name(m.id) ? monster_name(m.id) : "?"}, {"hp", m.hp}, {"maxHp", m.maxHp}, {"block", m.block},
                      {"alive", m.alive}, {"stunned", m.stunned}, {"reviving", m.reviving},
                      {"stolenGold", m.stolenGold}, {"offBalance", m.offBalance}, {"intentType", m.intentType},
                      {"intentDamage", m.intentDamage}, {"powers", powers_of(b, i)}});
    }
    s["monsters"] = ms;
    return s;
}

void fill(BattleContext &b, const json &keys, Card *cards, int &count) {
    count = 0;
    for (const auto &k : keys)   // "KEY+" = upgraded (DEVLOG 81), "KEY@ENCH:n" enchanted (DEVLOG 82)
        cards[count++] = probe_card(k.get<std::string>(), b.nextUid++);
}

void set_powers(BattleContext &b, const json &powers, int monster) {
    for (auto it = powers.begin(); it != powers.end(); ++it) {
        const PowerId id = static_cast<PowerId>(std::stoi(it.key()));
        if (monster < 0) power_ref(b.player, id) = it.value().get<int>();
        else power_ref(b.monsters[monster], id) = it.value().get<int>();
    }
}

json run(const json &sc) {
    auto owner = std::make_unique<BattleContext>();
    BattleContext &b = *owner;
    // Relic mode (key "relics" present, DEVLOG 78): the combat starts naturally from "deck" with
    // the relics, so their combat-start / turn-1 effects stay; only fields given explicitly are set.
    const bool relic_mode = sc.contains("relics");
    Card deck[MAX_PILE];
    int deckN = 20;
    if (sc.contains("deck")) {
        const std::vector<int> up = sc.value("upgraded", std::vector<int>{});   // deck indexes to upgrade
        deckN = 0;
        for (const auto &k : sc["deck"]) {
            const bool u = std::find(up.begin(), up.end(), deckN) != up.end();
            deck[deckN] = probe_card(k.get<std::string>(), deckN + 1, u);
            ++deckN;
        }
    } else {
        for (int i = 0; i < 20; ++i) deck[i] = make_card(card_by_key("STRIKE_IRONCLAD"), false, i + 1);
    }
    std::vector<int> relicIds;
    for (const auto &k : sc.value("relics", json::array())) relicIds.push_back(relic_by_key(k.get<std::string>()));
    std::vector<int> potionIds;
    for (const auto &k : sc.value("potions", json::array())) potionIds.push_back(potion_by_key(k.get<std::string>()));
    const int hp = sc.value("player_hp", 80);
    // Max-energy relics live at run level in the simulator (run_energy_bonus -> energyPerTurn).
    auto run = std::make_unique<RunContext>();
    run->relicCount = static_cast<int>(relicIds.size());
    for (int i = 0; i < run->relicCount; ++i) run->relics[i] = relicIds[i];
    const int energyPerTurn = sc.value("energy_per_turn", 3 + run_energy_bonus(*run));
    b.init(encounter_by_key(sc.value("encounter", "SETUP_CEREMONIAL_BEAST_BOSS")), sc.value("seed", 1234), deck, deckN,
           0, hp, sc.value("player_max_hp", hp), relicIds.data(), static_cast<int>(relicIds.size()),
           potionIds.data(), static_cast<int>(potionIds.size()), BASE_POTION_SLOTS, 0, energyPerTurn, sc.value("gold", 0));
    if (!relic_mode || sc.contains("hand")) fill(b, sc.value("hand", json::array()), b.hand, b.handCount);
    if (!relic_mode || sc.contains("draw")) fill(b, sc.value("draw", json::array()), b.draw, b.drawCount);
    if (!relic_mode || sc.contains("discard")) fill(b, sc.value("discard", json::array()), b.discard, b.discardCount);
    if (!relic_mode) b.exhaustCount = 0;
    if (sc.contains("exhaust")) fill(b, sc["exhaust"], b.exhaust, b.exhaustCount);
    if (!relic_mode || sc.contains("energy")) b.player.energy = sc.value("energy", 20);
    if (!relic_mode || sc.contains("player_block")) b.player.block = sc.value("player_block", 0);
    const std::vector<int> aux = sc.value("relic_aux", std::vector<int>{});   // relic counters by relic index
    for (int i = 0; i < static_cast<int>(aux.size()) && i < b.relicCount; ++i) b.relicAux[i] = aux[i];
    set_powers(b, sc.value("player_powers", json::object()), -1);
    const json mons = sc.value("monsters", json::array());
    for (int i = 0; i < static_cast<int>(mons.size()) && i < b.monsterCount; ++i) {
        const json &m = mons[i];
        if (m.contains("hp")) b.monsters[i].hp = m["hp"];
        if (m.contains("block")) b.monsters[i].block = m["block"];
        if (m.contains("intent_damage")) b.monsters[i].intentDamage = m["intent_damage"];
        set_powers(b, m.value("powers", json::object()), i);
    }
    json out = json::array();
    out.push_back(snapshot(b, true));
    for (const auto &act : sc.value("actions", json::array())) {
        const std::string op = act[0];
        Action a;
        bool ok = false;
        if (op == "end") {
            a.type = ActionType::END_TURN;
            ok = b.step(a);
        } else if (op == "play") {  // ["play", card key, target]; "KEY@..." plays the card by its key
            const std::string key = act[1].get<std::string>();
            const CardId id = card_by_key(key.substr(0, std::min(key.find('@'), key.find('+'))));
            a.type = ActionType::PLAY_CARD;
            a.target = act.size() > 2 ? act[2].get<int>() : 0;
            for (int i = 0; i < b.handCount; ++i)
                if (b.hand[i].id == id) { a.hand = static_cast<std::uint8_t>(i); ok = true; break; }
            if (ok) ok = b.step(a);
        } else if (op == "potion") {  // ["potion", slot, target]
            a.type = ActionType::USE_POTION;
            a.hand = static_cast<std::uint8_t>(act[1].get<int>());
            a.target = static_cast<std::uint8_t>(act.size() > 2 ? act[2].get<int>() : 0);
            ok = b.step(a);
        } else if (op == "settle") {  // a pending choice: take the first option once, then confirm when allowed
            ok = true;
            for (int guard = 0; guard < 20 && b.pending.op != ChoiceOp::NONE && ok; ++guard) {
                const auto acts = b.legal_actions();
                const Action *choose = nullptr, *confirm = nullptr;
                for (const auto &x : acts) {
                    if (x.type == ActionType::CHOOSE && !choose) choose = &x;
                    if (x.type == ActionType::CONFIRM && !confirm) confirm = &x;
                }
                const Action *pick = guard == 0 && choose ? choose : confirm ? confirm : choose;
                ok = pick && b.step(*pick);
            }
        } else if (op == "set_player_block") {
            b.player.block = act[1];
            ok = true;
        } else if (op == "set_monster_hp") {
            b.monsters[act[1].get<int>()].hp = act[2];
            ok = true;
        }
        out.push_back(snapshot(b, ok));
    }
    return out;
}


// ---------------------------------------------------------------- run mode (DEVLOG 79)
// {"mode": "run", "seed", "deck", "upgraded", "player_hp", "player_max_hp", "gold", "relics", "potions",
//  "actions": [["obtain", relic], ["resolve"], ["combat", encounter, "monster"|"elite"|"boss"], ["kill"],
//              ["play", card, target], ["end"], ["enter", "REST"|"SHOP"|"TREASURE"|"UNKNOWN"],
//              ["run", action type number, index]]}
// Relics in "relics" are placed directly (no obtain effect); ["obtain", key] goes through
// RunContext::add_relic like a real pickup.  Each step prints the run-level state.

json run_card_json(const Card &c) {
    return {{"key", card_key(c.id) ? card_key(c.id) : "?"}, {"up", c.upgraded},
            {"ench", static_cast<int>(c.enchantment)}, {"enchAmt", c.enchantmentAmount}};
}

json run_snapshot(RunContext &rc, bool ok) {
    json s;
    s["ok"] = ok;
    s["screen"] = static_cast<int>(rc.screen);
    s["hp"] = rc.hp;
    s["maxHp"] = rc.maxHp;
    s["gold"] = rc.gold;
    json deck = json::array();
    for (int i = 0; i < rc.deckCount; ++i) deck.push_back(run_card_json(rc.deck[i]));
    s["deck"] = deck;
    json potions = json::array();
    for (int i = 0; i < rc.potionSlots; ++i) potions.push_back(rc.potions[i]);
    s["potions"] = potions;
    s["potionSlots"] = rc.potionSlots;
    json relics = json::array();
    for (int i = 0; i < rc.relicCount; ++i)
        relics.push_back({{"key", relic_def(static_cast<RelicId>(rc.relics[i])).key}, {"aux", rc.relicAux[i]},
                          {"wax", rc.relicWax[i]}, {"melted", rc.relicMelted[i]}});
    s["relics"] = relics;
    json rw;
    rw["gold"] = rc.pendingGoldReward;
    json extra = json::array();
    for (int i = 0; i < MAX_EXTRA_GOLD_REWARDS; ++i) if (rc.extraGoldRewards[i]) extra.push_back(rc.extraGoldRewards[i]);
    rw["extraGold"] = extra;
    json pots = json::array();
    // pendingPotionReward only mirrors pendingPotions[0] (run.cpp keeps them equal): count the list once.
    for (int i = 0; i < rc.pendingPotionCount; ++i) pots.push_back(rc.pendingPotions[i]);
    rw["potions"] = pots;
    json rel = json::array();
    for (int i = 0; i < rc.pendingRelicCount; ++i)
        if (!rc.pendingRelicClaimed[i]) rel.push_back({{"id", rc.pendingRelics[i]}, {"wax", rc.pendingRelicWax[i]}});
    rw["relics"] = rel;
    json cards = json::array();
    for (int r = 0; r < MAX_CARD_REWARDS; ++r) {
        if (!rc.rewardCardPending[r]) continue;
        json one = json::array();
        for (int j = 0; j < rc.rewardCardCounts[r]; ++j) one.push_back(run_card_json(rc.rewardCards[r][j]));
        cards.push_back(one);
    }
    rw["cards"] = cards;
    json special = json::array();
    for (int i = 0; i < MAX_SPECIAL_CARD_REWARDS; ++i)
        if (rc.specialRewardPending[i]) special.push_back(run_card_json(rc.specialRewardCards[i]));
    rw["special"] = special;
    rw["removals"] = rc.pendingCardRemovals;
    s["rewards"] = rw;
    // Event state (DEVLOG 83): which event/page is showing and whether a combat or a card choice is open.
    s["event"] = rc.screen == RunScreen::EVENT && event_info(rc.eventId) ? event_info(rc.eventId)->name : "";
    s["eventPage"] = rc.eventPage;
    s["eventOptions"] = rc.screen == RunScreen::EVENT ? event_option_count(rc) : 0;
    s["eventCardSelection"] = rc.eventCardSelection;
    s["grid"] = rc.cardGrid.kind;
    s["inBattle"] = rc.inBattle;
    s["encounter"] = rc.inBattle && encounter_def(static_cast<int>(rc.battle.encounter)).key
                         ? encounter_def(static_cast<int>(rc.battle.encounter)).key : "";
    s["grid"] = {{"kind", rc.cardGrid.kind}, {"count", rc.cardGrid.count}, {"min", rc.cardGrid.minSelect},
                 {"max", rc.cardGrid.maxSelect}};
    json shop = json::array();
    if (rc.screen == RunScreen::SHOP) {
        for (int i = 0; i < rc.shopCount; ++i) {
            json c = run_card_json(rc.shopCards[i]);
            c["price"] = rc.shopPrices[i];
            c["base"] = rc.shopBasePrices[i];
            c["sold"] = rc.shopSold[i];
            shop.push_back(c);
        }
        for (int i = 0; i < rc.shopRelicCount; ++i)
            shop.push_back({{"relic", rc.shopRelics[i]}, {"price", rc.shopRelicPrices[i]}, {"base", rc.shopRelicBasePrices[i]}, {"sold", rc.shopRelicSold[i]}});
        for (int i = 0; i < rc.shopPotionCount; ++i)
            shop.push_back({{"potion", rc.shopPotions[i]}, {"price", rc.shopPotionPrices[i]}, {"base", rc.shopPotionBasePrices[i]}, {"sold", rc.shopPotionSold[i]}});
    }
    s["shop"] = shop;
    json acts = json::array();
    if (!rc.inBattle && !rc.is_over())
        for (const RunAction &a : rc.legal_actions()) acts.push_back({static_cast<int>(a.type), a.index});
    s["actions"] = acts;
    if (rc.inBattle) s["battle"] = snapshot(rc.battle, true);
    return s;
}

// Pick the first legal choices until no card grid, reward or card-reward screen is open.
bool run_resolve(RunContext &rc) {
    for (int guard = 0; guard < 64; ++guard) {
        if (rc.inBattle || rc.is_over()) return true;
        const auto acts = rc.legal_actions();
        auto find = [&](RunActionType t) -> const RunAction * {
            for (const auto &a : acts) if (a.type == t) return &a;
            return nullptr;
        };
        const RunAction *a = nullptr;
        if (rc.cardGrid.kind) {
            a = find(RunActionType::CONFIRM_GRID_CARDS);
            if (!a || rc.cardGrid.selectedCount < rc.cardGrid.minSelect) {
                const RunAction *pick = nullptr;
                for (const auto &x : acts)
                    if (x.type == RunActionType::SELECT_GRID_CARD && !(x.index >= 0 && x.index < MAX_DECK &&
                                                                       rc.cardGrid.selected[x.index])) { pick = &x; break; }
                if (pick) a = pick;
            }
            if (!a) a = find(RunActionType::CANCEL_GRID_PREVIEW);
        } else if (rc.screen == RunScreen::CARD_REWARD) {
            a = find(RunActionType::SKIP_CARD);
        } else if (rc.screen == RunScreen::REWARDS) {
            a = find(RunActionType::LEAVE_REWARDS);
            if (!a) a = find(RunActionType::TAKE_RELIC_REWARD);   // mandatory relic picks (Neow's Bones)
        } else {
            return true;
        }
        if (!a || !rc.step(*a)) return false;
    }
    return false;
}

int run_enter(RunContext &rc, MapPointType type) {
    int node = -1;
    const int cur = rc.map.at(rc.curRow, rc.curCol);
    if (cur >= 0 && rc.map.nodes[cur].childCount > 0) node = rc.map.nodes[cur].children[0];
    for (int c = 0; c < MAP_WIDTH && node < 0; ++c) node = rc.map.index[1][c];
    if (node < 0) throw std::runtime_error("no map point to enter");
    rc.map.nodes[node].type = static_cast<decltype(rc.map.nodes[node].type)>(type);
    rc.screen = RunScreen::MAP;
    rc.enter_map_point(node);
    return node;
}

// A choice opened at combat start (Gambling Chip, Toolbox...): confirm when allowed, else take the first option.
bool run_settle(RunContext &rc) {
    for (int guard = 0; guard < 20 && rc.inBattle && rc.battle.pending.op != ChoiceOp::NONE; ++guard) {
        const auto acts = rc.battle.legal_actions();
        const Action *pick = acts.empty() ? nullptr : &acts.front();
        for (const auto &x : acts) if (x.type == ActionType::CONFIRM) { pick = &x; break; }
        if (!pick || !rc.step_combat(*pick)) return false;
    }
    return true;
}

bool run_kill(RunContext &rc) {
    for (int guard = 0; guard < 60 && rc.inBattle; ++guard) {
        BattleContext &b = rc.battle;
        if (b.pending.op != ChoiceOp::NONE) {             // confirm when allowed, else take the first option
            const auto acts = b.legal_actions();
            const Action *pick = acts.empty() ? nullptr : &acts.front();
            for (const auto &x : acts) if (x.type == ActionType::CONFIRM) { pick = &x; break; }
            if (!pick || !rc.step_combat(*pick)) return false;
            continue;
        }
        for (int m = 0; m < b.monsterCount; ++m)
            if (b.monsters[m].alive) { b.monsters[m].hp = 1; b.monsters[m].block = 0; }
        b.player.energy = std::max(b.player.energy, 9);
        const Action *pick = nullptr;
        const auto acts = b.legal_actions();
        for (const auto &a : acts)
            if (a.type == ActionType::PLAY_CARD && card_def(b.hand[a.hand].id).type == CardType::ATTACK) { pick = &a; break; }
        Action end;
        end.type = ActionType::END_TURN;
        if (!rc.step_combat(pick ? *pick : end)) return false;
    }
    return !rc.inBattle;
}

json run_mode(const json &sc) {
    auto owner = std::make_unique<RunContext>();
    RunContext &rc = *owner;
    rc.init(sc.value("seed", 7), sc.value("ascension", 0));
    rc.screen = RunScreen::MAP;
    rc.eventId = -1;
    rc.cardGrid = RunCardGrid{};
    rc.hp = sc.value("player_hp", 60);
    rc.maxHp = sc.value("player_max_hp", 80);
    rc.gold = sc.value("gold", 100);
    if (sc.contains("deck")) {
        const std::vector<int> up = sc.value("upgraded", std::vector<int>{});
        rc.deckCount = 0;
        for (const auto &k : sc["deck"]) {
            const bool u = std::find(up.begin(), up.end(), rc.deckCount) != up.end();
            std::string key = k.get<std::string>();
            const auto at = key.find('@');
            rc.deck[rc.deckCount] = rc.make_run_card(card_by_key(key.substr(0, at)), u);
            if (at != std::string::npos) {   // keep the run card's uid, take the enchantment from probe_card
                const Card e = probe_card(key, 0, u);
                if (!card_apply_enchantment(rc.deck[rc.deckCount], e.enchantment, e.enchantmentAmount))
                    throw std::runtime_error("cannot enchant " + key);
            }
            ++rc.deckCount;
        }
    }
    rc.relicCount = 0;
    for (const auto &k : sc.value("relics", json::array())) {
        const int id = relic_by_key(k.get<std::string>());
        rc.relicAux[rc.relicCount] = 0;
        rc.relicWax[rc.relicCount] = rc.relicMelted[rc.relicCount] = false;
        rc.relics[rc.relicCount++] = id;
    }
    for (int i = 0; i < MAX_POTIONS; ++i) rc.potions[i] = 0;
    rc.potionCount = 0;
    for (const auto &k : sc.value("potions", json::array())) rc.add_potion(static_cast<PotionId>(potion_by_key(k)));
    json out = json::array();
    out.push_back(run_snapshot(rc, true));
    for (const auto &act : sc.value("actions", json::array())) {
        const std::string op = act[0];
        bool ok = false;
        if (op == "obtain") {
            const RelicId id = static_cast<RelicId>(relic_by_key(act[1]));
            // Dusty Tome's card is rolled when the ancient offers it (events.cpp); do the same here.
            if (id == RelicId::DUSTY_TOME && rc.preparedDustyTomeCard == CardId::INVALID)
                rc.preparedDustyTomeCard = prepare_dusty_tome_card(rc);
            ok = rc.add_relic(id);
        } else if (op == "resolve") {
            ok = run_resolve(rc);
        } else if (op == "combat") {
            const std::string kind = act.size() > 2 ? act[2].get<std::string>() : "monster";
            rc.screen = RunScreen::MAP;
            rc.combatIsElite = kind == "elite";
            rc.combatIsBoss = kind == "boss";
            ++rc.combatsFought;
            rc.begin_combat(encounter_by_key(act[1]));
            ok = true;
        } else if (op == "kill") {
            ok = run_kill(rc);
        } else if (op == "end" || op == "play") {
            run_settle(rc);
            Action a;
            if (op == "end") {
                a.type = ActionType::END_TURN;
                ok = rc.step_combat(a);
            } else {
                const CardId id = card_by_key(act[1]);
                a.type = ActionType::PLAY_CARD;
                a.target = act.size() > 2 ? act[2].get<int>() : 0;
                for (int i = 0; i < rc.battle.handCount; ++i)
                    if (rc.battle.hand[i].id == id) { a.hand = static_cast<std::uint8_t>(i); ok = true; break; }
                if (ok) ok = rc.step_combat(a);
            }
        } else if (op == "enter") {
            const std::string t = act[1];
            const MapPointType type = t == "REST" ? MapPointType::REST : t == "SHOP" ? MapPointType::SHOP
                                    : t == "TREASURE" ? MapPointType::TREASURE : MapPointType::UNKNOWN;
            run_enter(rc, type);
            ok = true;
        } else if (op == "event") {    // ["event", NAME]: open a normal event directly (DEVLOG 83)
            const std::string name = act[1];
            int id = -1;
            for (int i = 0; i < event_count(); ++i)
                if (event_info(i) && name == event_info(i)->name) id = i;
            if (id < 0) throw std::runtime_error("unknown event " + name);
            rc.screen = RunScreen::MAP;
            event_begin(rc, id, false);
            ok = rc.screen == RunScreen::EVENT;
        } else if (op == "choose") {   // ["choose", option index]
            RunAction a;
            a.type = RunActionType::EVENT_CHOICE;
            a.index = act[1].get<int>();
            ok = rc.step(a);
        } else if (op == "pick") {     // an open event card selection or card grid: the first allowed cards, then confirm
            ok = true;
            for (int guard = 0; guard < 64 && ok && (rc.eventCardSelection || rc.cardGrid.kind); ++guard) {
                const auto acts = rc.legal_actions();
                const RunAction *pick = nullptr, *confirm = nullptr;
                for (const auto &x : acts) {
                    if ((x.type == RunActionType::EVENT_SELECT_CARD || x.type == RunActionType::SELECT_GRID_CARD) && !pick &&
                        !(x.type == RunActionType::SELECT_GRID_CARD && x.index >= 0 && x.index < MAX_DECK &&
                          rc.cardGrid.selected[x.index]))
                        pick = &x;
                    if (x.type == RunActionType::CONFIRM_GRID_CARDS && !confirm) confirm = &x;
                }
                const bool enough = rc.cardGrid.kind && rc.cardGrid.selectedCount >= rc.cardGrid.minSelect;
                const RunAction *a = confirm && (enough || !pick) ? confirm : pick;
                ok = a && rc.step(*a);
            }
        } else if (op == "run") {
            RunAction a;
            a.type = static_cast<RunActionType>(act[1].get<int>());
            a.index = act.size() > 2 ? act[2].get<int>() : 0;
            ok = rc.step(a);
        }
        out.push_back(run_snapshot(rc, ok));
    }
    return out;
}
// {"mode": "enchantable"}: for every card (plain and upgraded) its type, rarity, tags, own keywords,
// cost and which enchantments card_can_enchant allows (DEVLOG 82).
json enchantable_mode() {
    json out = json::array();
    for (int i = 1; i < static_cast<int>(CardId::COUNT); ++i) {
        const CardId id = static_cast<CardId>(i);
        if (!card_key(id)) continue;
        for (int up = 0; up < 2; ++up) {
            const Card c = make_card(id, up != 0, 1);
            const CardDef &d = card_def(id);
            json can = json::array();
            for (int e = 1; e < ENCHANTMENT_COUNT; ++e)
                if (card_can_enchant(c, static_cast<EnchantmentId>(e))) can.push_back(ENCHANTMENT_KEYS[e]);
            const std::uint16_t f = up ? d.flagsUp : d.flags;
            out.push_back({{"key", card_key(id)}, {"up", up != 0}, {"type", static_cast<int>(d.type)},
                           {"rarity", static_cast<int>(d.rarity)}, {"strike", card_is_strike(c)}, {"defend", card_is_defend(c)},
                           {"exhaust", (f & CF_EXHAUST) != 0}, {"unplayable", !card_is_playable(c)},
                           {"cost", up ? d.costUp : d.cost}, {"can", can}});
        }
    }
    return out;
}
}  // namespace

int main() {
    json scenarios = json::parse(std::cin);
    json results = json::array();
    for (const auto &sc : scenarios) {
        try {
            const std::string mode = sc.value("mode", "");
            if (mode == "enchantable") results.push_back({{"cards", enchantable_mode()}});
            else results.push_back({{"steps", mode == "run" ? run_mode(sc) : run(sc)}});
        } catch (const std::exception &e) {
            results.push_back({{"error", e.what()}});
        }
    }
    std::cout << results.dump() << "\n";
    return 0;
}
