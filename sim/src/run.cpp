// Full-run flow: StandardActMap traversal, rooms, rewards, shops, events.
#include "sts2/run.h"
#include "sts2/potion_slots.h"

#include <cmath>
#include <cstring>
#include <exception>
#include <stdexcept>

#include "sts2/monsters.h"
#include "sts2/card_candidates.h"
#include "sts2/relic_raw_rarity.h"
#include "sts2/relic_card_rewards.h"
#include "sts2/relic_persistent.h"
#include "sts2/relics.h"

namespace sts2 {

namespace {

#include "sts2/native_relic_pools.inc"

bool native_relic_pool_contains(RelicId id, bool shared) {
    for (RelicId candidate : NATIVE_SHARED_RELICS) if (candidate == id) return true;
    if (!shared)
        for (RelicId candidate : NATIVE_IRONCLAD_RELICS) if (candidate == id) return true;
    return false;
}

const char *RUN_RNG_NAMES[RNG_COUNT] = {
    "up_front", "shuffle", "unknown_map_point", "combat_card_generation",
    "combat_potion_generation", "combat_card_selection", "combat_energy_costs",
    "combat_targets", "monster_ai", "niche", "combat_orbs",
    "treasure_room_relics"};
const char *PLAYER_RNG_NAMES[PRNG_COUNT] = {"rewards", "shops", "transformations"};

bool in_reward_pool(CardId id, std::uint64_t epochs) {
    if (!card_native_available(id) || !card_epoch_unlocked(epochs, id)) return false;
    const CardDef &d = card_def(id);
    if (d.flags & (CF_UNPLAYABLE | CF_MULTIPLAYER_ONLY)) return false;
    if (d.rarity != Rarity::COMMON && d.rarity != Rarity::UNCOMMON && d.rarity != Rarity::RARE) {
        return false;
    }
    return d.pool == CardPool::IRONCLAD;
}

bool in_colorless_pool(CardId id, std::uint64_t epochs) {
    if (!card_native_available(id) || !card_epoch_unlocked(epochs, id)) return false;
    const CardDef &d = card_def(id);
    if (d.flags & (CF_UNPLAYABLE | CF_MULTIPLAYER_ONLY)) return false;
    if (d.rarity != Rarity::COMMON && d.rarity != Rarity::UNCOMMON && d.rarity != Rarity::RARE) {
        return false;
    }
    return d.pool == CardPool::COLORLESS;
}

bool pool_accepts(CardId id, bool colorless, std::uint64_t epochs) {
    return colorless ? in_colorless_pool(id, epochs) : in_reward_pool(id, epochs);
}

CardId random_card_of_rarity(Rng &rng, Rarity want, bool colorless, std::uint64_t epochs,
                             const CardId *excluded = nullptr, int excludedCount = 0) {
    CardId pool[static_cast<int>(CardId::COUNT)];
    int n = 0;
    for (int i = 1; i < static_cast<int>(CardId::COUNT); ++i) {
        const CardId id = static_cast<CardId>(i);
        bool alreadyPicked = false;
        for (int j = 0; j < excludedCount; ++j) alreadyPicked |= excluded[j] == id;
        if (!alreadyPicked && pool_accepts(id, colorless, epochs) && card_def(id).rarity == want)
            pool[n++] = id;
    }
    if (n == 0) return CardId::INVALID;
    native_sort_card_ids(pool, n);
    return pool[rng.next_int(0, n - 1)];
}

// Same pick over an explicit native-ordered pool (already sorted per pool).
CardId random_card_from_pool(Rng &rng, Rarity want, const CardId *source, int sourceCount,
                             const CardId *excluded, int excludedCount) {
    CardId pool[static_cast<int>(CardId::COUNT)];
    int n = 0;
    for (int i = 0; i < sourceCount; ++i) {
        bool alreadyPicked = false;
        for (int j = 0; j < excludedCount; ++j) alreadyPicked |= excluded[j] == source[i];
        if (!alreadyPicked && card_def(source[i]).rarity == want) pool[n++] = source[i];
    }
    return n ? pool[rng.next_int(0, n - 1)] : CardId::INVALID;
}

// Godot Mathf.Round/RoundToInt and Math.Round(double) round halves to even; the
// default FE_TONEAREST mode of nearbyint does the same (std::lround would not).
int native_round(double value) {
    return static_cast<int>(std::nearbyint(value));
}

// EncounterModel.CalculateGoldProportion. SpawnedEnemies holds distinct canonical
// monster kinds (initial and summoned); GremlinMercNormal overrides the rule.
float battle_gold_proportion(const BattleContext &bc) {
    if (bc.encounter == Encounter::SETUP_GREMLIN_MERC_NORMAL)
        return !bc.fatGremlinEscaped ? 1.0f : (bc.mercGoldStolen ? 0.0f : 0.5f);
    if (bc.escapedMonsterCount == 0) return 1.0f;
    MonsterId kinds[MAX_MONSTERS];
    int kindCount = 0;
    for (int i = 0; i < bc.monsterCount; ++i) {
        const MonsterId id = bc.monsters[i].id;
        if (id == MonsterId::INVALID) continue;
        bool seen = false;
        for (int k = 0; k < kindCount; ++k) seen |= kinds[k] == id;
        if (!seen) kinds[kindCount++] = id;
    }
    if (kindCount == 0) return 1.0f;
    return 1.0f - static_cast<float>(bc.escapedMonsterCount) / static_cast<float>(kindCount);
}

int shop_price_value(CardId id, bool colorless, Rng &rng) {
    int base = 50;
    switch (card_def(id).rarity) {
        case Rarity::UNCOMMON: base = 75; break;
        case Rarity::RARE: base = 150; break;
        default: break;
    }
    // MerchantCardEntry.GetCost / CalcCost: colorless 75 -> 86, 150 -> 172 (172.5 to even).
    if (colorless) base = native_round(static_cast<float>(base) * 1.15f);
    return native_round(static_cast<float>(base) * rng.next_float(0.95f, 1.05f));
}

int relic_merchant_cost(Rarity r) {
    switch (r) {
        // RelicModel.MerchantCost (v0.111.0): Common 175, Uncommon 225, Rare 275, Shop 200.
        case Rarity::COMMON: return 175;
        case Rarity::UNCOMMON: return 225;
        case Rarity::RARE: return 275;
        case Rarity::SPECIAL: return 200;
        default: return 999;
    }
}

// Hook.ModifyMerchantCardCreationResults: Molten / Toxic / Frozen Egg upgrade a stocked card of
// their type (EggRelicHelper.UpgradeValidCards), Fresnel Lens adds Nimble 2 (v31, DEVLOG 58; the
// eggs used to upgrade only on purchase, so the shop showed the card unupgraded).
// MerchantInventory.UpdateEntries re-runs the hook on every entry after each purchase, so an egg
// bought in this shop upgrades the cards still on sale (eggOnly: Nimble is not stacked again).
void merchant_card_hooks(const RunContext &rc, Card &card, bool eggOnly = false) {
    const CardType type = card_type(card);
    if (card_upgradable(card) &&
        ((type == CardType::ATTACK && run_has_relic(rc, RelicId::MOLTEN_EGG)) ||
         (type == CardType::SKILL && run_has_relic(rc, RelicId::TOXIC_EGG)) ||
         (type == CardType::POWER && run_has_relic(rc, RelicId::FROZEN_EGG))))
        card_apply_upgrade(card);
    if (!eggOnly && run_has_relic(rc, RelicId::FRESNEL_LENS))
        card_apply_enchantment(card, EnchantmentId::NIMBLE, 2);
}

int apply_merchant_discount(const RunContext &rc, int price) {
    // MerchantEntry.Cost applies decimal multipliers and truncates once.
    // Integer fractions avoid floating point rounding at exact boundaries.
    std::int64_t numerator = std::max(0, price);
    int denominator = 1;
    if (run_has_relic(rc, RelicId::MEMBERSHIP_CARD)) denominator *= 2;
    if (run_has_relic(rc, RelicId::THE_COURIER)) {
        numerator *= 4;
        denominator *= 5;
    }
    return static_cast<int>(numerator / denominator);
}

bool acquire_card(RunContext &rc, Card card) {
    const CardType type = card_type(card);
    if (!card.upgraded &&
        ((type == CardType::ATTACK && run_has_relic(rc, RelicId::MOLTEN_EGG)) ||
         (type == CardType::SKILL && run_has_relic(rc, RelicId::TOXIC_EGG)) ||
         (type == CardType::POWER && run_has_relic(rc, RelicId::FROZEN_EGG)))) {
        card_apply_upgrade(card);
    }
    return rc.add_card_to_deck(card);
}

// Relic drop: implemented, unowned, shared/Ironclad, matching rarity.
RelicId random_shared_relic(RunContext &rc, Rng &rng, Rarity want, bool merchant = false,
                            const int *excluded = nullptr, int excludedCount = 0) {
    (void)rng;  // Item order was shuffled once when the run's bags were populated.
    return rc.pull_relic(want, merchant, false, excluded, excludedCount);
}

RelicId roll_shared_relic(RunContext &rc, Rng &rng) {
    const float roll = rng.next_float();
    Rarity want = roll < 0.5f ? Rarity::COMMON
                              : (roll < 0.83f ? Rarity::UNCOMMON : Rarity::RARE);
    RelicId id = random_shared_relic(rc, rng, want);
    if (id == RelicId::INVALID) id = random_shared_relic(rc, rng, Rarity::UNCOMMON);
    if (id == RelicId::INVALID) id = random_shared_relic(rc, rng, Rarity::COMMON);
    if (id == RelicId::INVALID) id = random_shared_relic(rc, rng, Rarity::RARE);
    if (id == RelicId::INVALID) id = random_shared_relic(rc, rng, Rarity::SPECIAL);
    return id;
}

RelicId random_event_relic(RunContext &rc, Rng &rng) {
    int pool[static_cast<int>(RelicId::COUNT)];
    int n = 0;
    for (int i = 1; i < static_cast<int>(RelicId::COUNT); ++i) {
        const RelicId id = static_cast<RelicId>(i);
        if (!relic_implemented(id)) continue;
        if (relic_def(id).pool != RelicPool::EVENT) continue;
        if (run_has_relic(rc, id)) continue;
        pool[n++] = i;
    }
    if (n == 0) return RelicId::INVALID;
    return static_cast<RelicId>(pool[rng.next_int(0, n - 1)]);
}

bool visited_node(const RunContext &rc, int idx) {
    if (idx < 0 || idx >= 64) return false;
    return (rc.visitedLo >> idx) & 1u;
}

void mark_visited(RunContext &rc, int idx) {
    if (idx >= 0 && idx < 64) rc.visitedLo |= (1ull << idx);
    else if (idx >= 64 && idx < 128) rc.visitedHi |= (1ull << (idx - 64));
}

void refill_shop_card(RunContext &rc, int index) {
    if (index < 0 || index >= rc.shopCount) return;
    Rng &shops = rc.playerRng[PRNG_SHOPS];
    const CardDef old = card_def(rc.shopCards[index].id);
    const bool colorless = !in_reward_pool(rc.shopCards[index].id, ~std::uint64_t{0});
    Rng &rewards = rc.playerRng[PRNG_REWARDS];
    Rarity rarity = old.rarity;
    if (!colorless) {
        const float roll = rewards.next_float();
        const float threshold = (rc.ascension >= 7 ? 0.045f : 0.09f) + rc.cardRarityOdds;
        rarity = roll < threshold ? Rarity::RARE
                                 : (roll < threshold + 0.37f ? Rarity::UNCOMMON : Rarity::COMMON);
    }
    CardId id = CardId::INVALID;
    while (id == CardId::INVALID) {
        CardId pool[static_cast<int>(CardId::COUNT)];
        int n = 0;
        for (int i = 1; i < static_cast<int>(CardId::COUNT); ++i) {
            const CardId candidate = static_cast<CardId>(i);
            if (!pool_accepts(candidate, colorless, rc.nativeProgress.revealedEpochs) || card_def(candidate).rarity != rarity ||
                (!colorless && card_def(candidate).type != old.type)) continue;
            bool stocked = false;
            for (int j = 0; j < rc.shopCount; ++j)
                if (j != index && !rc.shopSold[j] && rc.shopCards[j].id == candidate) stocked = true;
            if (!stocked) pool[n++] = static_cast<CardId>(i);
        }
        if (n > 0) {
            native_sort_card_ids(pool, n);
            id = pool[shops.next_int(0, n - 1)];
        }
        else if (!colorless && rarity == Rarity::COMMON) rarity = Rarity::UNCOMMON;
        else if (!colorless && rarity == Rarity::UNCOMMON) rarity = Rarity::RARE;
        else return;
    }
    (void)rewards.next_float();  // CardFactory.RollForUpgrade
    rc.shopCards[index] = rc.make_run_card(id, false);
    merchant_card_hooks(rc, rc.shopCards[index]);
    rc.shopBasePrices[index] = shop_price_value(id, colorless, shops);
    rc.shopPrices[index] = apply_merchant_discount(rc, rc.shopBasePrices[index]);
    rc.shopSold[index] = false;
}

void refill_shop_relic(RunContext &rc, int index) {
    if (index < 0 || index >= rc.shopRelicCount) return;
    Rng &shops = rc.playerRng[PRNG_SHOPS];
    const float roll = rc.playerRng[PRNG_REWARDS].next_float();
    const Rarity rarity = roll < 0.5f ? Rarity::COMMON
                                      : (roll < 0.83f ? Rarity::UNCOMMON : Rarity::RARE);
    const RelicId id = random_shared_relic(rc, shops, rarity, true,
                                          rc.shopRelics, rc.shopRelicCount);
    if (id == RelicId::INVALID) return;
    rc.shopRelics[index] = static_cast<int>(id);
    // MerchantRelicEntry.CalcCost prices the relic actually stocked (Model.MerchantCost),
    // which differs from the rolled rarity when the bag falls back to another rarity.
    rc.shopRelicBasePrices[index] = native_round(
        static_cast<float>(relic_merchant_cost(relic_def(id).rarity)) * shops.next_float(0.85f, 1.15f));
    rc.shopRelicPrices[index] = apply_merchant_discount(rc, rc.shopRelicBasePrices[index]);
    rc.shopRelicSold[index] = false;
}

void refill_shop_potion(RunContext &rc, int index) {
    if (index < 0 || index >= rc.shopPotionCount) return;
    Rng &shops = rc.playerRng[PRNG_SHOPS];
    const float roll = shops.next_float();
    const Rarity want = roll <= 0.1f ? Rarity::RARE
                         : (roll <= 0.35f ? Rarity::UNCOMMON : Rarity::COMMON);
    int pool[static_cast<int>(PotionId::COUNT)];
    int n = 0;
    for (int i = 1; i < static_cast<int>(PotionId::COUNT); ++i) {
        const PotionDef &def = potion_def(static_cast<PotionId>(i));
        if (!def.ironclad || def.rarity != want ||
            !potion_epoch_unlocked(rc.nativeProgress.revealedEpochs, static_cast<PotionId>(i))) continue;
        bool stocked = false;
        for (int j = 0; j < rc.shopPotionCount; ++j)
            if (j != index && !rc.shopPotionSold[j] && rc.shopPotions[j] == i) stocked = true;
        if (!stocked) pool[n++] = i;
    }
    if (n == 0) return;
    const PotionId id = static_cast<PotionId>(pool[shops.next_int(0, n - 1)]);
    const Rarity rarity = potion_def(id).rarity;
    int base = 50;
    if (rarity == Rarity::UNCOMMON) base = 75;
    else if (rarity == Rarity::RARE) base = 100;
    rc.shopPotions[index] = static_cast<int>(id);
    rc.shopPotionBasePrices[index] = native_round(
        static_cast<float>(base) * shops.next_float(0.95f, 1.05f));
    rc.shopPotionPrices[index] = apply_merchant_discount(rc, rc.shopPotionBasePrices[index]);
    rc.shopPotionSold[index] = false;
}

void apply_new_shop_discount(RunContext &rc, RelicId acquired) {
    if (acquired != RelicId::MEMBERSHIP_CARD && acquired != RelicId::THE_COURIER) return;
    for (int i = 0; i < rc.shopCount; ++i) {
        if (!rc.shopSold[i]) {
            rc.shopPrices[i] = apply_merchant_discount(rc, rc.shopBasePrices[i]);
        }
    }
    for (int i = 0; i < rc.shopRelicCount; ++i) {
        if (!rc.shopRelicSold[i]) {
            rc.shopRelicPrices[i] = apply_merchant_discount(rc, rc.shopRelicBasePrices[i]);
        }
    }
    for (int i = 0; i < rc.shopPotionCount; ++i) {
        if (!rc.shopPotionSold[i]) {
            rc.shopPotionPrices[i] = apply_merchant_discount(rc, rc.shopPotionBasePrices[i]);
        }
    }
    if (!rc.removalUsed) {
        rc.removalPrice = apply_merchant_discount(rc, rc.removalBasePrice);
    }
}

// GrabBag.GrabAndRemove samples from the current bag by weight (all
// encounter weights are 1), retries rejected draws, and preserves order when
// removing. Refill occurs only after the bag is exhausted.
int take_encounter(Rng &rng, const int *pool, int poolCount,
                   int *remaining, int &remainingCount, int previous) {
    if (poolCount <= 0) return -1;
    if (remainingCount == 0) {
        for (int i = 0; i < poolCount; ++i) remaining[i] = pool[i];
        remainingCount = poolCount;
    }
    bool hasEligible = false;
    for (int i = 0; i < remainingCount; ++i) {
        if (remaining[i] != previous &&
            !encounters_share_tags(static_cast<Encounter>(remaining[i]),
                                   static_cast<Encounter>(previous))) {
            hasEligible = true;
            break;
        }
    }
    int pick;
    do {
        pick = static_cast<int>(rng.next_double() * remainingCount);
    } while (hasEligible && (remaining[pick] == previous ||
             encounters_share_tags(static_cast<Encounter>(remaining[pick]),
                                   static_cast<Encounter>(previous))));
    const int result = remaining[pick];
    for (int i = pick + 1; i < remainingCount; ++i) remaining[i - 1] = remaining[i];
    --remainingCount;
    return result;
}

void erase_relic_from_bag(RelicBagState &bag, RelicId id) {
    for (int rarity = 0; rarity < RELIC_BAG_SLOTS; ++rarity) {
        for (int i = 0; i < bag.counts[rarity];) {
            if (bag.entries[rarity][i] != static_cast<std::uint16_t>(id)) {
                ++i;
                continue;
            }
            for (int j = i + 1; j < bag.counts[rarity]; ++j)
                bag.entries[rarity][j - 1] = bag.entries[rarity][j];
            --bag.counts[rarity];
        }
    }
}

int relic_bag_slot(Rarity rarity) {
    switch (rarity) {
        case Rarity::COMMON: return 0;
        case Rarity::UNCOMMON: return 1;
        case Rarity::RARE: return 2;
        case Rarity::SPECIAL: return 3;  // merchant Shop rarity
        default: return -1;
    }
}

int free_potion_rewards(const RunContext &r) {
    int free = MAX_REWARD_POTIONS - r.pendingPotionCount;
    for (int i = 0; i < r.pendingPotionCount; ++i) free += r.pendingPotions[i] == 0;
    return free;
}

int free_card_rewards(const RunContext &r) {
    int free = 0;
    for (int i = 0; i < MAX_CARD_REWARDS; ++i)
        if (!r.rewardCardPending[i] && i != r.activeCardReward) ++free;
    return free;
}

int free_relic_rewards(const RunContext &r) {
    int free = MAX_REWARD_RELICS - r.pendingRelicCount;
    for (int i = 0; i < r.pendingRelicCount; ++i) free += r.pendingRelicClaimed[i];
    return free;
}

bool can_obtain_relic(const RunContext &r, RelicId id, int claimCredit = 0) {
    if (id == RelicId::INVALID || !relic_implemented(id) || r.relicCount+r.pendingRelicObtainCount >= MAX_RELICS ||
        (id != RelicId::CIRCLET && run_owns_relic(r, id))) return false;
    for(int i=0;i<r.pendingRelicObtainCount;++i)
        if(id!=RelicId::CIRCLET && r.pendingRelicObtains[i]==static_cast<int>(id))return false;
    // Native TouchOfOrobas.SetupForPlayer requires a starter relic (including
    // an already upgraded starter, which Touch replaces with Circlet).
    if (id == RelicId::TOUCH_OF_OROBAS) {
        bool hasStarter = false;
        for (int i = 0; i < r.relicCount; ++i)
            hasStarter |= relic_raw_rarity(static_cast<RelicId>(r.relics[i])) ==
                          static_cast<int>(RelicRawRarity::STARTER);
        if (!hasStarter) return false;
    }
    if(r.cardGrid.kind)return true; // acquire in FIFO order after the active selector
    if (id == RelicId::CAULDRON && free_potion_rewards(r) < 5) return false;
    if (id == RelicId::LOST_COFFER && (free_potion_rewards(r) < 1 || free_card_rewards(r) < 1)) return false;
    if ((id == RelicId::GLASS_EYE || id == RelicId::ORRERY) && free_card_rewards(r) < 5) return false;
    if (id == RelicId::KALEIDOSCOPE && free_card_rewards(r) < 2) return false;
    if (id == RelicId::PHIAL_HOLSTER && r.potionSlots >= MAX_POTIONS) return false;
    if (id == RelicId::NEOWS_BONES && (r.neowsBonesStage || free_relic_rewards(r) + claimCredit < 2 ||
        r.deckCount > MAX_DECK - (run_has_relic(r, RelicId::BING_BONG) ? 2 : 1))) return false;
    if (id == RelicId::SCROLL_BOXES && !can_generate_scroll_boxes(r)) return false;
    // Do not acquire a relic then strand its mandatory choice at fixed storage
    // capacity. As elsewhere in this bounded engine, reject before mutation.
    switch (id) {
        case RelicId::DISTINGUISHED_CAPE:
        case RelicId::SERE_TALON:
        case RelicId::DOWSING_ROD:
        case RelicId::HEFTY_TABLET:
        case RelicId::NEOWS_SACRIFICE:
        case RelicId::NEOWS_TORMENT: {
            const int added = id == RelicId::DISTINGUISHED_CAPE ? 5 :
                              id == RelicId::SERE_TALON ? 3 : id == RelicId::HEFTY_TABLET ? 2 : 1;
            if (r.deckCount + added * (run_has_relic(r, RelicId::BING_BONG) ? 2 : 1) > MAX_DECK)
                return false;
            break;
        }
        case RelicId::ARCHAIC_TOOTH:   // the transformed Break goes through Bing Bong's copy
            if (run_has_relic(r, RelicId::BING_BONG) && r.deckCount + 1 > MAX_DECK) return false;
            break;
        case RelicId::LEAFY_POULTICE: {
            if (!run_has_relic(r, RelicId::BING_BONG)) break;
            bool strike = false, defend = false;
            for (int i = 0; i < r.deckCount; ++i) {
                const auto &card = r.deck[i];
                if (card_def(card.id).rarity != Rarity::BASIC || !card_can_transform_from_deck(card)) continue;
                strike |= card_is_strike(card);
                defend |= card_is_defend(card);
            }
            if (r.deckCount + int(strike) + int(defend) > MAX_DECK) return false;
            break;
        }
        case RelicId::DOLLYS_MIRROR: if(!can_begin_deck_relic_choice(r,17,1))return false;break;
        case RelicId::GNARLED_HAMMER: if(!can_begin_deck_relic_choice(r,18,3))return false;break;
        case RelicId::KIFUDA: if(!can_begin_deck_relic_choice(r,19,3))return false;break;
        case RelicId::PUNCH_DAGGER: if(!can_begin_deck_relic_choice(r,20,1))return false;break;
        case RelicId::ROYAL_STAMP: if(!can_begin_deck_relic_choice(r,21,1))return false;break;
        case RelicId::POMANDER: if(!can_begin_deck_relic_choice(r,9,1))return false;break;
        case RelicId::YUMMY_COOKIE: if(!can_begin_deck_relic_choice(r,9,4))return false;break;
        case RelicId::PAELS_TOOTH: if(!can_begin_deck_relic_choice(r,10,5))return false;break;
        case RelicId::PANDORAS_BOX: {
            if(run_has_relic(r,RelicId::BING_BONG)) {
                int transformed=0;
                for(int i=0;i<r.deckCount;++i)
                    transformed+=card_def(r.deck[i].id).rarity==Rarity::BASIC &&
                                 (card_is_strike(r.deck[i])||card_is_defend(r.deck[i])) && card_can_transform_from_deck(r.deck[i]);
                if(r.deckCount+transformed>MAX_DECK)return false;
            }
            break;
        }
        case RelicId::ASTROLABE: if (!can_begin_deck_relic_choice(r, 8, 3)) return false; break;
        case RelicId::NEW_LEAF: if (!can_begin_deck_relic_choice(r, 7, 1)) return false; break;
        case RelicId::BIIIG_HUG: if (!can_begin_deck_relic_choice(r, 6, 4)) return false; break;
        case RelicId::EMPTY_CAGE:
        case RelicId::PRECARIOUS_SHEARS: if (!can_begin_deck_relic_choice(r, 6, 2)) return false; break;
        case RelicId::PRECISE_SCISSORS: if (!can_begin_deck_relic_choice(r, 6, 1)) return false; break;
        case RelicId::PRESERVED_FOG:
            if (!can_begin_deck_relic_choice(r, 6, 3, CardId::FOLLY)) return false;
            break;
        default: break;
    }
    if (id == RelicId::CALLING_BELL &&
        (free_relic_rewards(r) + claimCredit < 3 ||
         r.deckCount > MAX_DECK - (run_has_relic(r, RelicId::BING_BONG) ? 2 : 1))) return false;
    return true;
}

void activate_custom_rewards(RunContext &r) {
    if (!r.deferredCustomRewards) return;
    r.deferredCustomRewards = false;
    if (r.screen != RunScreen::REWARDS) {
        r.rewardResumeScreen = r.screen;
        r.screen = RunScreen::REWARDS;
    }
}

void clear_custom_rewards(RunContext &r) {
    r.pendingPotionCount = 0;
    for (int &p : r.pendingPotions) p = 0;
    for (int i = 0; i < MAX_CARD_REWARDS; ++i) {
        r.rewardCardPending[i] = false;
        r.rewardCardCounts[i] = 0;
        r.rewardCardCanReroll[i] = false;
        r.rewardCardRecipes[i] = RewardCardRecipe{};
    }
    r.pendingCardRemovals = 0;
    for (int i = 0; i < MAX_SPECIAL_CARD_REWARDS; ++i) {
        r.specialRewardCards[i] = Card{}; r.specialRewardPending[i] = false;
    }
    r.activeCardReward = -1;
    r.rewardResumeScreen = RunScreen::MAP;
    r.deferredCustomRewards = false;
    for (int &g : r.extraGoldRewards) g = 0;
}

bool pending_custom_reward(const RunContext &r) {
    if (r.pendingGoldReward || r.pendingRecoveredGold || r.pendingCardReward || r.pendingCardRemovals || r.cardGrid.kind ||
        r.activeCardReward >= 0 || r.deferredCustomRewards) return true;
    for (int gold : r.extraGoldRewards) if (gold) return true;
    for (bool pending : r.specialRewardPending) if (pending) return true;
    for (int i = 0; i < r.pendingPotionCount; ++i) if (r.pendingPotions[i]) return true;
    for (int i = 0; i < r.pendingRelicCount; ++i) if (!r.pendingRelicClaimed[i]) return true;
    return false;
}

void restore_neows_bones_rewards(RunContext &r) {
    const RunScreen resume = r.rewardResumeScreen;
    clear_custom_rewards(r);
    r.rewardResumeScreen = resume;
    r.pendingGoldReward = r.pendingRecoveredGold = r.pendingPotionReward = 0;
    r.pendingCardReward = r.rewardReturnToRewards = false;
    r.pendingRelicCount = 2;
    for (int i = 0; i < 2; ++i) {
        r.pendingRelics[i] = r.neowsBonesRelics[i];
        r.pendingRelicClaimed[i] = r.neowsBonesClaimed[i];
        r.pendingRelicWax[i] = false;
    }
    r.neowsBonesStage = 1;
    r.screen = RunScreen::REWARDS;
}

void resume_neows_bones(RunContext &r) {
    if (!r.neowsBonesStage || r.cardGrid.kind || r.activeCardReward >= 0 || r.deferredCustomRewards) return;
    if (r.neowsBonesStage == 2) {
        if (pending_custom_reward(r)) return;
        restore_neows_bones_rewards(r);
    }
    if (!r.neowsBonesClaimed[0] || !r.neowsBonesClaimed[1]) return;
    // NeowsBones.GetValidRelics rewards are now completely resolved. The
    // native nonterminal reward screen closes itself when its last item is
    // collected; it does not add a player confirmation for the curse.
    const RunScreen resume = r.rewardResumeScreen;
    clear_custom_rewards(r);
    r.pendingRelicCount = 0;
    r.pendingCardReward = r.rewardReturnToRewards = false;
    r.neowsBonesStage = 0;
    for (int &id : r.neowsBonesRelics) id = 0;
    for (bool &claimed : r.neowsBonesClaimed) claimed = false;
    static constexpr CardId cursePool[] = {CardId::CLUMSY, CardId::DEBT, CardId::DECAY,
        CardId::DOUBT, CardId::GUILTY, CardId::INJURY, CardId::NORMALITY,
        CardId::REGRET, CardId::SHAME, CardId::WRITHE};
    CardId eligible[10]; int count = 0;
    for (CardId id : cursePool)
        if (card_epoch_unlocked(r.nativeProgress.revealedEpochs, id)) eligible[count++] = id;
    if (!count || !r.add_card_to_deck(r.make_run_card(eligible[r.runRng[RNG_NICHE].next_int_exclusive(count)], false)))
        throw std::logic_error("NeowsBones curse cannot be obtained");
    r.screen = resume;
}

struct ActionRewardGuard {
    RunContext &run;
    bool previous;
    explicit ActionRewardGuard(RunContext &r) : run(r), previous(r.processingAction) {
        run.processingAction = true;
    }
    ~ActionRewardGuard() noexcept(false) {
        run.processingAction = previous;
        if (!previous) {
            activate_custom_rewards(run);
            if (std::uncaught_exceptions() == 0) {
                resume_neows_bones(run);
                event_resume_neow_if_ready(run);
            }
        }
    }
};

void finish_card_reward(RunContext &r) {
    if (r.activeCardReward >= 0 && r.activeCardReward < MAX_CARD_REWARDS)
        r.rewardCardPending[r.activeCardReward] = false;
    r.activeCardReward = -1;
    r.pendingCardReward = false;
    for (bool pending : r.rewardCardPending) r.pendingCardReward |= pending;
    r.rewardReturnToRewards = false;
    r.screen = RunScreen::REWARDS;
}

}  // namespace

const char *room_name(RoomType r) {
    switch (r) {
        case RoomType::MONSTER: return "MONSTER";
        case RoomType::ELITE: return "ELITE";
        case RoomType::EVENT: return "EVENT";
        case RoomType::REST: return "REST";
        case RoomType::SHOP: return "SHOP";
        case RoomType::TREASURE: return "TREASURE";
        case RoomType::BOSS: return "BOSS";
    }
    return "?";
}

void begin_neows_bones(RunContext &r) {
    if (r.neowsBonesStage) throw std::logic_error("NeowsBones acquisition already pending");
    RelicId source[30];
    const int count = native_neow_relic_pool(r, source, 30);
    RelicId eligible[30]; int n = 0;
    for (int i = 0; i < count; ++i)
        if (source[i] != RelicId::NEOWS_BONES) eligible[n++] = source[i];
    if (n < 2) throw std::logic_error("NeowsBones relic pool too small");
    r.playerRng[PRNG_REWARDS].shuffle(eligible, n);
    r.neowsBonesStage = 1;
    r.pendingRelicCount = 2;
    for (int i = 0; i < 2; ++i) {
        r.neowsBonesRelics[i] = r.pendingRelics[i] = static_cast<int>(eligible[i]);
        r.neowsBonesClaimed[i] = r.pendingRelicClaimed[i] = r.pendingRelicWax[i] = false;
    }
    r.deferredCustomRewards = true;
}

std::uint16_t RunContext::allocate_card_uid() {
    for (int attempt = 0; attempt < 65536; ++attempt) {
        const std::uint16_t uid = nextUid++;
        if (uid == 0 || uid == 65535) continue;
        bool used = false;
        for (int i = 0; i < deckCount && !used; ++i) used = deck[i].uid == uid;
        for (int i = 0; i < paelsToothCount && !used; ++i) used = paelsToothCards[i].uid == uid;
        for (int i = 0; i < offeredCount && !used; ++i) used = offered[i].uid == uid;
        for (int i = 0; i < shopCount && !used; ++i) used = shopCards[i].uid == uid;
        for (int i = 0; i < stolenSyncCount && !used; ++i)
            used = stolenOriginalPresent[i] && stolenOriginals[i].uid == uid;
        if (cardGrid.kind == 1 || cardGrid.kind == 2 || cardGrid.kind == 5 || cardGrid.kind == 13 || cardGrid.kind == 14 || cardGrid.kind == 16)
            for (int i = 0; i < cardGrid.count && !used; ++i) used = cardGrid.cards[i].uid == uid;
        for (int i = 0; i < MAX_CARD_REWARDS && !used; ++i)
            for (int j = 0; j < MAX_REWARD_CARD_CHOICES && !used; ++j)
                used = rewardCards[i][j].id != CardId::INVALID && rewardCards[i][j].uid == uid;
        for (int i = 0; i < MAX_SPECIAL_CARD_REWARDS && !used; ++i)
            used = specialRewardPending[i] && specialRewardCards[i].uid == uid;
        if (!used) return uid;
    }
    throw std::overflow_error("run card UID space exhausted");
}

Card RunContext::make_run_card(CardId id, bool upgraded) {
    Card c = make_card(id, upgraded, allocate_card_uid());
    c.bonusDamage = 0;
    return c;
}

bool RunContext::add_card_to_deck(Card c) {
    const auto type=card_type(c);
    if(card_upgradable(c) && ((type==CardType::ATTACK && run_has_relic(*this,RelicId::MOLTEN_EGG)) ||
        (type==CardType::SKILL && run_has_relic(*this,RelicId::TOXIC_EGG)) ||
        (type==CardType::POWER && run_has_relic(*this,RelicId::FROZEN_EGG)))) card_apply_upgrade(c);
    if (run_has_relic(*this, RelicId::FRESNEL_LENS))
        card_apply_enchantment(c, EnchantmentId::NIMBLE, 2);
    const bool duplicate = run_has_relic(*this, RelicId::BING_BONG);
    const int required = duplicate ? 2 : 1;
    if (deckCount < 0 || deckCount > MAX_DECK - required) return false;

    auto add_one = [&](const Card &card) {
        deck[deckCount++] = card;
        if (run_has_relic(*this, RelicId::LUCKY_FYSH)) run_gain_gold(*this, 15);
        if (hp > 0 && run_has_relic(*this, RelicId::BOOK_OF_FIVE_RINGS)) {
            ++cardsAdded;
            if (cardsAdded % 5 == 0) hp = std::min(maxHp, hp + 20);
        }
        if (card_type(card) == CardType::CURSE &&
            run_has_relic(*this, RelicId::DARKSTONE_PERIAPT)) {
            maxHp += 6;
            hp = std::min(maxHp, hp + 6);
        }
    };
    add_one(c);
    if (duplicate) {
        Card clone = c;
        // The clone is a separate card entity, even if a caller supplied an
        // explicit UID or the 16-bit allocator wrapped around.
        clone.uid = allocate_card_uid();
        add_one(clone);
    }
    return true;
}

void RunContext::init_relic_bags() {
    playerRelicBag = RelicBagState{};
    sharedRelicBag = RelicBagState{};
    // RelicGrabBag.Populate enumerates native pool declarations, inserting a
    // dictionary group on its first occurrence, then shuffles groups in that
    // insertion order. Shared Populate includes Event/Ancient rarities too;
    // player Populate filters those out before grouping. Unsupported effects
    // must not remove candidates or change the RNG used for later encounters.
    for (bool shared : {true, false}) {
        std::uint16_t groups[8][RELIC_BAG_CAPACITY]{};
        int counts[8]{}, order[8]{}, groupCount = 0;
        auto append = [&](RelicId id) {
            if (!relic_epoch_unlocked(nativeProgress.revealedEpochs, id)) return;
            const int rarity = relic_raw_rarity(id);
            if (!shared && (rarity < 1 || rarity > RELIC_BAG_SLOTS)) return;
            if (rarity < 0 || rarity >= 8) throw std::logic_error("Native relic pool has unsupported rarity");
            if (!counts[rarity]) order[groupCount++] = rarity;
            groups[rarity][counts[rarity]++] = static_cast<std::uint16_t>(id);
        };
        for (RelicId id : NATIVE_SHARED_RELICS) append(id);
        if (!shared) for (RelicId id : NATIVE_IRONCLAD_RELICS) append(id);
        RelicBagState &bag = shared ? sharedRelicBag : playerRelicBag;
        for (int i = 0; i < groupCount; ++i) {
            const int rarity = order[i];
            runRng[RNG_UP_FRONT].shuffle(groups[rarity], counts[rarity]);
            // Only the four pullable rarity deques need persistent storage.
            // Event/Ancient groups still consume their actual native shuffle.
            if (rarity < 1 || rarity > RELIC_BAG_SLOTS) continue;
            const int slot = rarity - 1;
            bag.counts[slot] = counts[rarity];
            for (int j = 0; j < counts[rarity]; ++j) bag.entries[slot][j] = groups[rarity][j];
        }
    }
    relicBagsInitialized = true;
}

RelicId RunContext::pull_relic(Rarity rarity, bool fromBack, bool shared,
                               const int *blacklist, int blacklistCount, bool shopOnly) {
    if (!relicBagsInitialized || blacklistCount < 0 || (blacklistCount > 0 && !blacklist))
        return RelicId::INVALID;
    RelicBagState &bag = shared ? sharedRelicBag : playerRelicBag;
    int slot = relic_bag_slot(rarity);
    while (slot >= 0) {
        // Shared bag may refresh its original pool; the player's bag never does.
        if (shared && bag.counts[slot] == 0) {
            for (RelicId id : NATIVE_SHARED_RELICS) {
                if (relic_epoch_unlocked(nativeProgress.revealedEpochs, id) &&
                    relic_raw_rarity(id) == slot + 1 && !run_has_relic(*this, id))
                    bag.entries[slot][bag.counts[slot]++] = static_cast<std::uint16_t>(id);
            }
        }
        int pos = fromBack ? bag.counts[slot] - 1 : 0;
        while (pos >= 0 && pos < bag.counts[slot]) {
            const RelicId id = static_cast<RelicId>(bag.entries[slot][pos]);
            const bool shopFiltered = (fromBack || shopOnly) && !relic_allowed_in_shops(id);
            bool excluded = shopFiltered;
            for (int i = 0; i < blacklistCount; ++i)
                excluded |= blacklist[i] == static_cast<int>(id);
            const bool allowed = !excluded && !run_has_relic(*this, id) && run_relic_allowed(*this, id);
            if (allowed && !relic_implemented(id))
                throw std::logic_error(std::string("unsupported native relic effect: ") + relic_def(id).key);
            // A front pull drops disallowed entries (RemoveDisallowedRelicsFromDeques)
            // but leaves relics that only fail the shop filter in place.
            if (shopFiltered && !fromBack) { ++pos; continue; }
            if (allowed || !fromBack) {
                for (int i = pos + 1; i < bag.counts[slot]; ++i)
                    bag.entries[slot][i - 1] = bag.entries[slot][i];
                --bag.counts[slot];
            }
            if (allowed) {
                if (!shared) erase_relic_from_bag(sharedRelicBag, id);
                return id;
            }
            if (fromBack) --pos;
        }
        // The reference falls back Shop -> Common -> Uncommon -> Rare.
        slot = slot == 3 ? 0 : (slot == 0 ? 1 : (slot == 1 ? 2 : -1));
    }
    // RelicFactory uses a stackable, effect-free Circlet when the bag is empty.
    return RelicId::CIRCLET;
}

void RunContext::init_seed(const std::string &seedText, int ascensionLevel) {
    const auto canonical = Rng::canonicalize_seed(seedText);
    init(Rng::deterministic_hash_code(std::string_view(canonical)), ascensionLevel);
}

void RunContext::init(std::uint64_t seedValue, int ascensionLevel) {
    // Fully unlocked profile; the first act is selected natively (act_selection).
    init_with_context(seedValue, ascensionLevel, -1, NativeProgressContext{});
}

void RunContext::init_seed_with_context(const std::string &seedText, int ascensionLevel,
                                       int firstAct, const NativeProgressContext &progress) {
    const auto canonical = Rng::canonicalize_seed(seedText);
    init_with_context(Rng::deterministic_hash_code(std::string_view(canonical)),
                      ascensionLevel, firstAct, progress);
}

void RunContext::init_with_context(std::uint64_t seedValue, int ascensionLevel,
                                  int firstAct, const NativeProgressContext &progress) {
    if (ascensionLevel < 0 || ascensionLevel > 10 || progress.numberOfRuns < 0 ||
        (firstAct != -1 && firstAct != static_cast<int>(ActType::OVERGROWTH) &&
         firstAct != static_cast<int>(ActType::UNDERDOCKS)))
        throw std::invalid_argument("Invalid ascension, first act or native progress context");
    if (firstAct == static_cast<int>(ActType::UNDERDOCKS) && !progress.underdocksUnlocked)
        throw std::invalid_argument("Underdocks must be unlocked in the supplied context");
    // Copy before resetting: callers may pass this->nativeProgress.
    const NativeProgressContext context = progress;
    *this = RunContext();
    seed = seedValue;
    ascension = ascensionLevel;
    nativeProgress = context;
    if (firstAct == -1) {
        Rng actSelection(seed, "act_selection");
        if (nativeProgress.underdocksUnlocked && !nativeProgress.underdocksDiscovered)
            actTypes[0] = ActType::UNDERDOCKS;
        else
            actTypes[0] = nativeProgress.underdocksUnlocked && actSelection.next_int_exclusive(2) == 1
                ? ActType::UNDERDOCKS : ActType::OVERGROWTH;
    } else {
        actTypes[0] = static_cast<ActType>(firstAct);
    }
    if (nativeProgress.applyDiscoveryOrder && nativeProgress.numberOfRuns == 0 &&
        actTypes[0] == ActType::OVERGROWTH) {
        for (int id = 0; id < event_count(); ++id)
            if (std::strcmp(event_info(id)->name, "BYRDONIS_NEST") == 0 &&
                event_info(id)->status == EventStatus::UNSUPPORTED)
                throw std::invalid_argument("First-run Overgrowth needs the unsupported ByrdonisNest event");
    }
    for (int i = 0; i < RNG_COUNT; ++i) runRng[i] = Rng(seed, RUN_RNG_NAMES[i]);
    // Current native uses the player SLOT, not NetId. Single-player slot is 0.
    for (int i = 0; i < PRNG_COUNT; ++i) {
        playerRng[i] = Rng(seed, PLAYER_RNG_NAMES[i]);
    }
    init_relic_bags();
    // The shared ancients (Darv) are allocated to acts 2/3 before any act's
    // rooms are generated (C# RunManager.GenerateRooms).
    event_plan_shared_ancients(*this);
    hp = 80;
    maxHp = 80;
    gold = 99;
    if (ascension >= 4) potionSlots = BASE_POTION_SLOTS - 1;
    act = 0;
    actFloor = 0;
    floor = 0;
    screen = RunScreen::MAP;
    add_relic(RelicId::BURNING_BLOOD);
    for (int i = 0; i < 5; ++i) add_card_to_deck(make_run_card(CardId::STRIKE_IRONCLAD, false));
    for (int i = 0; i < 4; ++i) add_card_to_deck(make_run_card(CardId::DEFEND_IRONCLAD, false));
    add_card_to_deck(make_run_card(CardId::BASH, false));
    if (ascension >= 5) add_card_to_deck(make_run_card(CardId::ASCENDERS_BANE, false));
    start_act(0);
}

void RunContext::roll_act_rooms() {
    normalBagN = 0;
    normalBagPos = 0;
    eliteBagN = 0;
    eliteBagPos = 0;
    eventBagN = 0;
    eventBagPos = 0;

    // Events are shuffled first in ActModel.GenerateRooms.
    Rng &rng = runRng[RNG_UP_FRONT];
    int ev[128];
    const int n = event_pool_for_act_type(actTypes[act], ev, 128, &nativeProgress);
    for (int i = 0; i < n && eventBagN < 64; ++i)
        eventBag[eventBagN++] = static_cast<std::uint16_t>(ev[i]);
    for (int i = eventBagN - 1; i > 0; --i) {
        const int j = rng.next_int(0, i);
        std::swap(eventBag[i], eventBag[j]);
    }

    // Encounter bags are consumed without replacement within each cycle.
    int weak[64], weakN = 0;
    int normal[64], normalN = 0;
    int elite[32], eliteN = 0;
    int boss[16], bossN = 0;
    // Native Underdocks.GenerateAllEncounters declaration order. In particular,
    // the legacy table's ToadpolesNormal is not in the current native act pool.
    const Encounter underdocksEncounters[] = {
        Encounter::SETUP_CORPSE_SLUGS_NORMAL, Encounter::SETUP_CORPSE_SLUGS_WEAK,
        Encounter::SETUP_CULTISTS_NORMAL, Encounter::SETUP_FOSSIL_STALKER_NORMAL,
        Encounter::SETUP_GREMLIN_MERC_NORMAL, Encounter::SETUP_HAUNTED_SHIP_NORMAL,
        Encounter::SETUP_LAGAVULIN_MATRIARCH_BOSS, Encounter::SETUP_LIVING_FOG_NORMAL,
        Encounter::SETUP_PHANTASMAL_GARDENERS_ELITE, Encounter::SETUP_PUNCH_CONSTRUCT_NORMAL,
        Encounter::SETUP_SEAPUNK_NORMAL, Encounter::SETUP_SEAPUNK_WEAK,
        Encounter::SETUP_SEWER_CLAM_NORMAL, Encounter::SETUP_SKULKING_COLONY_ELITE,
        Encounter::SETUP_SLUDGE_SPINNER_WEAK, Encounter::SETUP_SOUL_FYSH_BOSS,
        Encounter::SETUP_TERROR_EEL_ELITE, Encounter::SETUP_TOADPOLES_WEAK,
        Encounter::SETUP_TWO_TAILED_RATS_NORMAL, Encounter::SETUP_WATERFALL_GIANT_BOSS
    };
    const bool underdocks = actTypes[act] == ActType::UNDERDOCKS;
    const int encounterCount = underdocks ? 20 : static_cast<int>(Encounter::COUNT) - 1;
    for (int candidate = 0; candidate < encounterCount; ++candidate) {
        int i = underdocks ? static_cast<int>(underdocksEncounters[candidate]) : candidate + 1;
        // The class still exists in ModelDb, but Hive.GenerateAllEncounters
        // does not include this encounter in v0.111.0. Preserve its numeric ID.
        if (i == static_cast<int>(Encounter::SETUP_TUNNELER_NORMAL)) continue;
        // Glory.GenerateAllEncounters lists AeonglassBoss where the legacy
        // table's Doormaker sorts (after DevotedSculptorWeak); the appended
        // Aeonglass entry takes that slot and is not visited again.
        if (i == static_cast<int>(Encounter::SETUP_DOORMAKER_BOSS)) i = static_cast<int>(Encounter::SETUP_AEONGLASS_BOSS);
        else if (i == static_cast<int>(Encounter::SETUP_AEONGLASS_BOSS)) continue;
        const EncounterDef &d = encounter_def(i);
        const int contentAct = actTypes[act] == ActType::UNDERDOCKS ? 4 : act + 1;
        if (d.act != contentAct || d.key == nullptr) continue;
        const bool isElite = std::strstr(d.key, "ELITE") != nullptr;
        const bool isBoss = std::strstr(d.key, "BOSS") != nullptr;
        if (isBoss) {
            boss[bossN++] = i;
        } else if (isElite) {
            elite[eliteN++] = i;
        } else if (std::strstr(d.key, "WEAK") != nullptr) {
            weak[weakN++] = i;
        } else {
            normal[normalN++] = i;
        }
    }
    const int rooms = map.rooms;
    const int weakCount = act == 0 ? 3 : 2;
    int remaining[64];
    int remainingCount = 0;
    for (int i = 0; i < weakCount && normalBagN < 32 && weakN > 0; ++i) {
        const int previous = normalBagN > 0 ? normalBag[normalBagN - 1] : -1;
        normalBag[normalBagN++] = static_cast<std::uint16_t>(
            take_encounter(rng, weak, weakN, remaining, remainingCount, previous));
    }
    remainingCount = 0;
    for (int i = weakCount; i < rooms && normalBagN < 32; ++i) {
        if (normalN == 0) break;
        const int previous = normalBagN > 0 ? normalBag[normalBagN - 1] : -1;
        normalBag[normalBagN++] = static_cast<std::uint16_t>(
            take_encounter(rng, normal, normalN, remaining, remainingCount, previous));
    }
    remainingCount = 0;
    for (int i = 0; i < 15 && eliteBagN < 16 && eliteN > 0; ++i) {
        const int previous = eliteBagN > 0 ? eliteBag[eliteBagN - 1] : -1;
        eliteBag[eliteBagN++] = static_cast<std::uint16_t>(
            take_encounter(rng, elite, eliteN, remaining, remainingCount, previous));
    }
    bossEncounter = bossN > 0 ? boss[rng.next_int(0, bossN - 1)] : -1;
    // ActModel.GenerateRooms picks the Ancient last, from the same stream.
    ancientId = static_cast<std::int8_t>(event_pick_ancient(*this));
    if (nativeProgress.applyDiscoveryOrder) {
        const Encounter bossOrder[4][3] = {
            {Encounter::SETUP_VANTOM_BOSS, Encounter::SETUP_CEREMONIAL_BEAST_BOSS, Encounter::SETUP_THE_KIN_BOSS},
            {Encounter::SETUP_THE_INSATIABLE_BOSS, Encounter::SETUP_KNOWLEDGE_DEMON_BOSS, Encounter::SETUP_KAISER_CRAB_BOSS},
            {Encounter::SETUP_QUEEN_BOSS, Encounter::SETUP_TEST_SUBJECT_BOSS, Encounter::SETUP_AEONGLASS_BOSS},
            {Encounter::SETUP_WATERFALL_GIANT_BOSS, Encounter::SETUP_SOUL_FYSH_BOSS, Encounter::SETUP_LAGAVULIN_MATRIARCH_BOSS}
        };
        for (Encounter encounter : bossOrder[static_cast<int>(actTypes[act])]) {
            if (encounter == Encounter::INVALID) continue;
            const bool seen = nativeProgress.has_seen(encounter) &&
                              (encounter != Encounter::SETUP_AEONGLASS_BOSS || nativeProgress.aeonglassSeen);
            if (!seen) {
                bossEncounter = static_cast<int>(encounter);
                break;
            }
        }
        if (actTypes[act] == ActType::OVERGROWTH && nativeProgress.numberOfRuns == 0) {
            // RoomSet.SwapToOrCreateAtIndex, native Overgrowth tutorial order.
            auto place = [](std::uint16_t *bag, int &count, int position, int id) {
                int found = -1;
                for (int j = position; j < count; ++j) if (bag[j] == id) { found = j; break; }
                if (found >= 0) std::swap(bag[position], bag[found]);
                else {
                    if (position >= count) count = position + 1;
                    bag[position] = static_cast<std::uint16_t>(id);
                }
            };
            const Encounter normalOrder[] = {Encounter::SETUP_NIBBITS_WEAK, Encounter::SETUP_SLIMES_WEAK,
                Encounter::SETUP_SHRINKER_BEETLE_WEAK, Encounter::SETUP_INKLETS_NORMAL,
                Encounter::SETUP_MAWLER_NORMAL, Encounter::SETUP_RUBY_RAIDERS_NORMAL, Encounter::SETUP_NIBBITS_NORMAL};
            for (int i = 0; i < 7; ++i) place(normalBag, normalBagN, i, static_cast<int>(normalOrder[i]));
            place(eliteBag, eliteBagN, 0, static_cast<int>(Encounter::SETUP_BYRDONIS_ELITE));
            place(eliteBag, eliteBagN, 1, static_cast<int>(Encounter::SETUP_PHROG_PARASITE_ELITE));
            const char *events[] = {"BYRDONIS_NEST", "SAPPHIRE_SEED"};
            for (int i = 0; i < 2; ++i)
                for (int id = 0; id < event_count(); ++id)
                    if (std::strcmp(event_info(id)->name, events[i]) == 0) place(eventBag, eventBagN, i, id);
        }
    }
    secondBossEncounter = -1;
    if (act == MAX_ACTS - 1 && ascension >= 10 && bossN > 1) {
        int alternatives[16];
        int count = 0;
        for (int i = 0; i < bossN; ++i)
            if (boss[i] != bossEncounter) alternatives[count++] = boss[i];
        if (count > 0) secondBossEncounter = alternatives[rng.next_int(0, count - 1)];
    }
}

void RunContext::start_act(int actIndex) {
    if (actIndex < 0 || actIndex >= MAX_ACTS) throw std::invalid_argument("Invalid act position");
    act = actIndex;
    actFloor = 0;
    curRow = -1;
    curCol = -1;
    visitedLo = 0;
    visitedHi = 0;
    unknownMonsterOdds = 0.1f;
    unknownEliteOdds = -1.0f;
    unknownTreasureOdds = 0.02f;
    unknownShopOdds = 0.03f;
    char mapName[32];
    std::snprintf(mapName, sizeof(mapName), "act_%d_map", actIndex + 1);
    Rng mapRng(seed, mapName);
    generate_act_map(map, mapRng, actIndex, ascension);
    // Hook.ModifyGeneratedMap visits deck cards before relics: a Spoils Map
    // replaces act 2's map, then Golden Compass may replace that in turn.
    if (actIndex == 1 && spoils_map_count() > 0) generate_spoils_act_map(map, seed, actIndex, ascension);
    roll_act_rooms();
    if (goldenPathAct == act) generate_golden_path_map(map);
    spoilsQuestRow = spoilsQuestCol = -1;
    refresh_spoils_quest();
    fur_coat_mark();  // ModifyGeneratedMapLate
    if (act == 0 && !nativeProgress.neowUnlocked)
        map.nodes[map.startIdx].type = static_cast<std::int8_t>(MapPointType::MONSTER);
    screen = RunScreen::MAP;
    // Every act begins at its Ancient node (Neow in act 1, the act 2/3 Ancient
    // otherwise); entering it opens the event.
    enter_map_point(map.startIdx);
}

void RunContext::apply_golden_compass() {
    goldenPathAct = act;
    const ActMap previous = map;
    const auto previousLo = visitedLo;
    const auto previousHi = visitedHi;
    generate_golden_path_map(map);
    refresh_spoils_quest();
    fur_coat_mark();  // ModifyGeneratedMapLate on the regenerated map
    if (act == 0 && !nativeProgress.neowUnlocked)
        map.nodes[map.startIdx].type = static_cast<std::int8_t>(MapPointType::MONSTER);
    // Native regenerates the map and retains only visited coordinates present
    // in the replacement map. Node indices themselves are not persistent IDs.
    visitedLo = visitedHi = 0;
    for (int row = 0; row < MAP_MAX_ROWS; ++row) {
        const int old = previous.at(row, MAP_WIDTH / 2);
        const int replacement = map.at(row, MAP_WIDTH / 2);
        if (old >= 0 && replacement >= 0 &&
            (old < 64 ? ((previousLo >> old) & 1u) : ((previousHi >> (old - 64)) & 1u)))
            mark_visited(*this, replacement);
    }
}

void RunContext::add_potion(PotionId id) {
    // First empty physical slot; Sozu rejects (run_try_procure_potion).
    run_try_procure_potion(*this, id);
}

void RunContext::sync_potions_from_battle() {
    for (int i = 0; i < MAX_POTIONS; ++i) potions[i] = i < potionSlots ? battle.potions[i] : 0;
    potionCount = potion_occupied_count(potions, potionSlots);
}

bool RunContext::add_relic(RelicId id, bool wax) {
    if (!can_obtain_relic(*this, id)) return false;
    if(cardGrid.kind) {
        pendingRelicObtainWax[pendingRelicObtainCount]=wax;
        pendingRelicObtains[pendingRelicObtainCount++]=static_cast<int>(id);
        return true;
    }
    relicAux[relicCount] = 0;
    relicWax[relicCount] = wax;
    relicMelted[relicCount] = false;
    relics[relicCount++] = static_cast<int>(id);
    if (relicBagsInitialized) {
        erase_relic_from_bag(playerRelicBag, id);
        erase_relic_from_bag(sharedRelicBag, id);
    }
    relics_on_obtain(*this, id);
    if (!processingAction) activate_custom_rewards(*this);
    return true;
}

bool RunContext::replace_starter_relic(int index, RelicId replacement) {
    // TouchOfOrobas uses RelicCmd.Replace: retain the old slot, create fresh
    // replacement state, then run Obtain. Starter relics have no AfterRemoved
    // hooks; this is deliberately not a generic remove/replace operation.
    if (index < 0 || index >= relicCount ||
        relic_raw_rarity(static_cast<RelicId>(relics[index])) != static_cast<int>(RelicRawRarity::STARTER) ||
        replacement == RelicId::INVALID || !relic_implemented(replacement)) return false;
    relics[index] = static_cast<int>(replacement);
    relicAux[index] = 0;
    relicWax[index] = relicMelted[index] = false;
    if (relicBagsInitialized) {
        erase_relic_from_bag(playerRelicBag, replacement);
        erase_relic_from_bag(sharedRelicBag, replacement);
    }
    relics_on_obtain(*this, replacement);
    if (!processingAction) activate_custom_rewards(*this);
    return true;
}

void RunContext::resume_pending_relic_obtains() {
    while (!cardGrid.kind && !deferredCustomRewards && pendingRelicObtainCount) {
        const auto id = static_cast<RelicId>(pendingRelicObtains[0]);
        const bool wax = pendingRelicObtainWax[0];
        for (int i=0;i+1<pendingRelicObtainCount;++i) {
            pendingRelicObtains[i]=pendingRelicObtains[i+1];
            pendingRelicObtainWax[i]=pendingRelicObtainWax[i+1];
        }
        pendingRelicObtains[--pendingRelicObtainCount]=0;
        pendingRelicObtainWax[pendingRelicObtainCount]=false;
        if (!add_relic(id,wax)) throw std::logic_error(std::string("Queued relic obtain cannot be completed: ") + relic_name(id));
    }
    if (!cardGrid.kind && !pendingRelicObtainCount) relics_resume_lifecycle(*this);
    if (!cardGrid.kind && !pendingRelicObtainCount && !deferredCustomRewards) resume_lords_parasol();
}

bool RunContext::queue_random_relic_reward(Rng &rng, bool shared, bool wax) {
    if (pendingRelicCount >= MAX_REWARD_RELICS) return false;
    const float roll = rng.next_float();
    const Rarity wanted = roll < 0.5f ? Rarity::COMMON
                           : (roll < 0.83f ? Rarity::UNCOMMON : Rarity::RARE);
    const RelicId id = pull_relic(wanted, false, shared, pendingRelics, pendingRelicCount);
    if (id == RelicId::INVALID) return false;
    pendingRelics[pendingRelicCount] = static_cast<int>(id);
    pendingRelicClaimed[pendingRelicCount] = false;
    pendingRelicWax[pendingRelicCount] = wax;
    ++pendingRelicCount;
    return true;
}

bool RunContext::queue_relic_reward(Rarity rarity) {
    int slot = 0;
    while (slot < pendingRelicCount && !pendingRelicClaimed[slot]) ++slot;
    if (slot == MAX_REWARD_RELICS) return false;
    const RelicId id = pull_relic(rarity);
    if (id == RelicId::INVALID) return false;
    if (slot == pendingRelicCount) ++pendingRelicCount;
    pendingRelics[slot] = static_cast<int>(id);
    pendingRelicClaimed[slot] = false;
    pendingRelicWax[slot] = false;
    deferredCustomRewards = true;
    return true;
}

bool RunContext::queue_potion_rewards(int count) {
    int freeSlots = MAX_REWARD_POTIONS - pendingPotionCount;
    for (int i = 0; i < pendingPotionCount; ++i) freeSlots += pendingPotions[i] == 0;
    if (count < 0 || count > freeSlots) return false;
    for (int k = 0; k < count; ++k) {
        int slot = 0;
        while (slot < pendingPotionCount && pendingPotions[slot] != 0) ++slot;
        if (slot == pendingPotionCount) ++pendingPotionCount;
        pendingPotions[slot] = static_cast<int>(random_potion_out_of_combat(playerRng[PRNG_REWARDS], nativeProgress.revealedEpochs));
    }
    pendingPotionReward = pendingPotionCount > 0 ? pendingPotions[0] : 0;
    if (count > 0) deferredCustomRewards = true;
    return true;
}

void RunContext::queue_rest_site_rewards() {
    // Reward modifiers run in active inventory order.
    for (int i=0;i<relicCount;++i) {
        if (!run_relic_active_at(*this,i)) continue;
        if (relics[i]==static_cast<int>(RelicId::TINY_MAILBOX)) queue_potion_rewards(2);
        if (relics[i]!=static_cast<int>(RelicId::DREAM_CATCHER)) continue;
        int slot=0;
        while(slot<MAX_CARD_REWARDS && (rewardCardPending[slot] || slot==activeCardReward)) ++slot;
        if (slot==MAX_CARD_REWARDS) throw std::logic_error("Rest card reward capacity exhausted");
        int count=make_relic_card_reward_candidates(*this,RelicId::DREAM_CATCHER,rewardCards[slot],3);
        if(count<0) throw std::logic_error("Rest card reward generation failed");
        rewardCardCounts[slot]=count; rewardCardPending[slot]=pendingCardReward=deferredCustomRewards=true;
        rewardCardRecipes[slot].kind = 9;
        rewardCardCanReroll[slot] = run_has_relic(*this, RelicId::DRIFTWOOD);
    }
}

bool RunContext::queue_card_reward(Rarity fixedRarity, bool useBaseOdds, CardPool pool) {
    if (pool != CardPool::IRONCLAD && pool != CardPool::COLORLESS || !free_card_reward_slots()) return false;
    RewardCardRecipe recipe;
    recipe.kind = useBaseOdds ? (pool == CardPool::COLORLESS ? 6 : 4) : 5;
    recipe.pool = pool; recipe.rarity = fixedRarity;
    recipe.noPoolModifications = pool == CardPool::COLORLESS; // BrainLeech
    Card cards[MAX_REWARD_CARD_CHOICES];
    const int count = make_card_reward_from_recipe(*this, recipe, cards);
    return count > 0 && queue_prepared_card_reward(cards, count, recipe);
}

int RunContext::free_card_reward_slots() const {
    int free = 0;
    for (int slot = 0; slot < MAX_CARD_REWARDS; ++slot)
        free += !rewardCardPending[slot] && slot != activeCardReward;
    return free;
}

bool RunContext::queue_prepared_card_reward(const Card *cards, int count, RewardCardRecipe recipe) {
    if (count < 1 || count > 3) return false;
    int slot = 0;
    while (slot < MAX_CARD_REWARDS && (rewardCardPending[slot] || slot == activeCardReward)) ++slot;
    if (slot >= MAX_CARD_REWARDS) return false;
    for (int i = 0; i < count; ++i) rewardCards[slot][i] = cards[i];
    rewardCardCounts[slot] = count;
    rewardCardPending[slot] = true;
    rewardCardRecipes[slot] = recipe;
    rewardCardCanReroll[slot] = run_has_relic(*this, RelicId::DRIFTWOOD);
    pendingCardReward = true;
    deferredCustomRewards = true;
    return true;
}

bool RunContext::queue_special_card_reward(const Card &card) {
    for (int slot = 0; slot < MAX_SPECIAL_CARD_REWARDS; ++slot) {
        if (specialRewardPending[slot]) continue;
        specialRewardCards[slot] = card; specialRewardPending[slot] = true;
        deferredCustomRewards = true; return true;
    }
    return false;
}

bool RunContext::reroll_card_reward() {
    if (screen != RunScreen::CARD_REWARD || activeCardReward < 0 ||
        !rewardCardCanReroll[activeCardReward]) return false;
    const int slot = activeCardReward;
    Card generated[MAX_REWARD_CARD_CHOICES];
    const int count = make_card_reward_from_recipe(*this, rewardCardRecipes[slot], generated);
    if (count <= 0) throw std::logic_error("Native CardReward reroll failed to generate choices");
    rewardCardCanReroll[slot] = false;
    offeredCount = rewardCardCounts[slot] = count;
    std::copy(generated, generated + count, offered);
    std::copy(generated, generated + count, rewardCards[slot]);
    return true;
}

void RunContext::sync_relics_from_battle() {
    relicCount = battle.relicCount;
    for (int i = 0; i < relicCount; ++i) {
        relics[i] = battle.relics[i];
        relicWax[i] = battle.relicWax[i];
        relicMelted[i] = battle.relicMelted[i];
        if (relic_aux_persistent(static_cast<RelicId>(relics[i]))) {
            relicAux[i] = battle.relicAux[i];
        }
    }
}

int RunContext::current_point_type() const {
    const int idx = map.at(curRow, curCol);
    if (idx < 0) return static_cast<int>(MapPointType::UNASSIGNED);
    return map.nodes[idx].type;
}

void RunContext::begin_combat(Encounter enc) {
    stolenSyncCount = 0;
    for (int i = 0; i < MAX_PILE; ++i) {
        stolenOriginals[i] = Card{};
        stolenOriginalPresent[i] = stolenRewardPending[i] = false;
    }
    if (enc == Encounter::INVALID) {
        enc = static_cast<Encounter>(random_encounter_for_act(act, runRng[RNG_MONSTER_AI], 0));
    }
    // No stream is consumed merely to manufacture a battle seed: init receives
    // the live RunRngSet below. These derived values only support direct
    // BattleContext callers that do not provide runRngs.
    const std::uint64_t combatSeed =
        seed ^ static_cast<std::uint32_t>((floor + 1) * 0x9E3779B9u + act);
    const std::uint64_t potionSeed =
        seed ^ static_cast<std::uint32_t>((floor + 1) * 0x85EBCA6Bu + act);
    // Pantograph.AfterRoomEntered(Boss): heal 25 when the boss fight begins,
    // before the player's HP is copied into the battle.
    if (combatIsBoss && run_has_relic(*this, RelicId::PANTOGRAPH)) {
        hp = std::min(maxHp, hp + 25);
    }
    battle.init(enc, combatSeed, deck, deckCount, ascension, hp, maxHp, relics, relicCount,
                potions, potionSlots, potionSlots, run_turn1_energy(*this),
                3 + run_energy_bonus(*this), gold, potionSeed, relicAux, runRng, relicWax, relicMelted,
                // EncounterModel.GenerateMonstersWithSlots: Rng(Seed + TotalFloor + hash(Id.Entry));
                // `floor` counts map points entered, like RunState.TotalFloor.
                static_cast<std::uint64_t>(static_cast<std::int64_t>(seed) + floor) +
                    Rng::deterministic_hash_code(encounter_native_entry(enc)));
    battle.unlockedCharacterMask = nativeProgress.unlockedCharacterMask;  // UnlockState.CharacterCardPools
    battle.revealedEpochs = nativeProgress.revealedEpochs;
    teaSetPending = false;
    nextCombatEnergy = 0;
    for (int i = 0; i < relicCount; ++i) {
        if (relics[i] == static_cast<int>(RelicId::GIRYA) && relicAux[i] > 0) {
            battle.add_player_power(PowerId::STRENGTH, relicAux[i]);
        }
    }
    if (emberTeaCombats > 0) {
        battle.add_player_power(PowerId::STRENGTH, 2);
        --emberTeaCombats;
    }
    if (nextCombatUpgradeHand) {
        for (int i = 0; i < battle.handCount; ++i) {
            if (!battle.hand[i].upgraded) battle.upgrade_card(battle.hand[i]);
        }
        nextCombatUpgradeHand = false;
    }
    if (nextCombatDazed > 0) {
        // TeaOfDiscourtesy.BeforeCombatStart: AddToCombatAndPreview<Dazed>(Draw, 2, Random) ->
        // AddGeneratedCardToCombat with the player as creator. v30: was the top of the draw pile
        // without the generated-card hooks (DEVLOG 55).
        for (int i = 0; i < nextCombatDazed; ++i) {
            const Card dazed = make_card(CardId::DAZED, false, battle.require_card_uid());
            battle.add_card_to_draw_random(dazed);
            battle.notify_card_generated(dazed);
        }
        nextCombatDazed = 0;
    }
    // FurCoat.BeforeCombatStart: on a marked coordinate every hittable enemy is set to 1 HP.
    // Native compares only the coordinate, not the act the marks were made in, so a later act's
    // point on the same (row, col) is affected too -- including a boss whose (MAP_WIDTH / 2,
    // RowCount) matches a mark of a longer earlier map (DEVLOG 55). Kept as native.
    battle.furCoatActive = false;
    if (furCoatCount > 0 && run_has_relic(*this, RelicId::FUR_COAT) && fur_coat_marked(curRow, curCol)) {
        int targets[MAX_MONSTERS];
        const int n = battle.living_enemies(targets);      // HittableEnemies (v30: was every alive enemy)
        for (int k = 0; k < n; ++k) battle.monsters[targets[k]].hp = 1;
        battle.furCoatActive = true;
    }
    // GhostSeed.AfterRoomEntered: every Basic Strike and Defend in the combat deck.
    for (int i = 0; i < battle.drawCount; ++i) relics_card_entered_combat(battle, battle.draw[i]);
    for (int i = 0; i < battle.handCount; ++i) relics_card_entered_combat(battle, battle.hand[i]);
    battle.settle_forced_choices();
    battle.clear_card_uid_reservations();
    inBattle = true;
    screen = RunScreen::COMBAT;
    // A combat can already be decided on turn 1 (Whispering Earring auto-plays
    // the opening hand, and a relic damage effect can finish the encounter
    // before the player acts). Resolve it now; leaving screen=COMBAT with no
    // legal actions stalls the run.
    if (battle.outcome != Outcome::UNDECIDED) finish_combat();
}

void RunContext::roll_card_reward(bool boss) {
    offeredCount = 0;
    rewardIsBoss = boss;
    Rng &rng = playerRng[PRNG_REWARDS];
    CardId picked[3]{};
    // Prismatic Gem / Dingy Rug widen the whole reward pool (native
    // ModifyCardRewardCreationOptions); otherwise the Ironclad pool.
    CardId widePool[static_cast<int>(CardId::COUNT)];
    const int wideCount = card_reward_pool_widened(*this) ? native_card_reward_pool(*this, CardPool::IRONCLAD, widePool) : -1;
    auto pick = [&](Rarity r) {
        return wideCount < 0 ? random_card_of_rarity(rng, r, false, nativeProgress.revealedEpochs, picked, offeredCount)
                             : random_card_from_pool(rng, r, widePool, wideCount, picked, offeredCount);
    };
    int guard = 0;
    while (offeredCount < 3 && guard++ < 200) {
        // Boss rolls consume the rarity RNG too, with 100% rare and no offset.
        const float u = rng.next_float();
        Rarity want = Rarity::RARE;
        if (!boss) {
            const float offset = cardRarityOdds;
            const float baseRare = combatIsElite ? (ascension >= 7 ? 0.05f : 0.10f)
                                                   : (ascension >= 7 ? 0.0149f : 0.03f);
            const float rareThreshold = baseRare + offset;
            const float uncommonThreshold =
                rareThreshold + (combatIsElite ? 0.40f : 0.37f);
            const bool rare = u < rareThreshold;
            const bool uncommon = !rare && u < uncommonThreshold;
            if (rare) {
                want = Rarity::RARE;
                cardRarityOdds = -0.05f;
            } else {
                want = uncommon ? Rarity::UNCOMMON : Rarity::COMMON;
                cardRarityOdds = std::min(0.4f, cardRarityOdds + (ascension >= 7 ? 0.005f : 0.01f));
            }
        } else {
            cardRarityOdds = -0.05f;
        }
        CardId id = pick(want);
        if (id == CardId::INVALID && want == Rarity::COMMON) id = pick(Rarity::UNCOMMON);
        if (id == CardId::INVALID && want != Rarity::RARE) id = pick(Rarity::RARE);
        if (id == CardId::INVALID) continue;
        picked[offeredCount] = id;
        Card card = make_run_card(id, false);
        // Upgrade roll: chance = actIndex * 0.25 for non-rare cards.
        const float upOdds = card_def(id).rarity == Rarity::RARE
                                 ? 0.0f
                                 : static_cast<float>(act) * (ascension >= 7 ? 0.125f : 0.25f);
        const float upgradeRoll = rng.next_float();
        if (card_upgradable(card) && upgradeRoll <= upOdds) card_apply_upgrade(card);
        offered[offeredCount++] = card;
    }
    if (boss) {
        cardRarityOdds = -0.05f;
    }
}

void RunContext::roll_shop() {
    shopCount = 0;
    shopRelicCount = 0;
    shopPotionCount = 0;
    removalUsed = false;
    // MerchantCardRemovalEntry: A6 Inflation raises the base 75 -> 100 and the step 25 -> 50.
    removalBasePrice = (ascension >= 6 ? 100 : 75) + (ascension >= 6 ? 50 : 25) * cardShopRemovalsUsed;
    removalPrice = apply_merchant_discount(*this, removalBasePrice);
    Rng &shops = playerRng[PRNG_SHOPS];
    Rng &rewards = playerRng[PRNG_REWARDS];

    static const CardType types[5] = {CardType::ATTACK, CardType::ATTACK, CardType::SKILL,
                                      CardType::SKILL, CardType::POWER};
    const int saleIndex = shops.next_int_exclusive(5);
    CardId used[MAX_SHOP_CARDS]{};
    int usedN = 0;
    for (int i = 0; i < 5; ++i) {
        CardId id = CardId::INVALID;
        const float u = rewards.next_float();
        const float rareThreshold = (ascension >= 7 ? 0.045f : 0.09f) + cardRarityOdds;
        Rarity target = u < rareThreshold ? Rarity::RARE
                         : (u < rareThreshold + 0.37f ? Rarity::UNCOMMON : Rarity::COMMON);
        while (id == CardId::INVALID) {
            CardId pool[static_cast<int>(CardId::COUNT)];
            int n = 0;
            for (int c = 1; c < static_cast<int>(CardId::COUNT); ++c) {
                const CardId cid = static_cast<CardId>(c);
                if (!in_reward_pool(cid, nativeProgress.revealedEpochs)) continue;
                if (card_def(cid).rarity != target || card_def(cid).type != types[i]) continue;
                bool dup = false;
                for (int j = 0; j < usedN; ++j) dup = dup || used[j] == cid;
                if (!dup) pool[n++] = static_cast<CardId>(c);
            }
            if (n > 0) {
            native_sort_card_ids(pool, n);
            id = pool[shops.next_int(0, n - 1)];
        }
            else if (target == Rarity::COMMON) target = Rarity::UNCOMMON;
            else if (target == Rarity::UNCOMMON) target = Rarity::RARE;
            else break;
        }
        if (id == CardId::INVALID) continue;
        used[usedN++] = id;
        (void)rewards.next_float();  // CardFactory.RollForUpgrade, even when not upgradable
        int price = shop_price_value(id, false, shops);
        if (i == saleIndex) price = shop_price_value(id, false, shops) / 2;
        shopCards[shopCount] = make_run_card(id, false);
        merchant_card_hooks(*this, shopCards[shopCount]);
        shopBasePrices[shopCount] = price;
        shopPrices[shopCount] = apply_merchant_discount(*this, price);
        shopSold[shopCount] = false;
        ++shopCount;
    }
    // Two colorless slots (uncommon, rare).
    const Rarity colorlessRarities[2] = {Rarity::UNCOMMON, Rarity::RARE};
    for (int i = 0; i < 2; ++i) {
        CardId pool[static_cast<int>(CardId::COUNT)];
        int n = 0;
        for (int c = 1; c < static_cast<int>(CardId::COUNT); ++c) {
            const CardId cid = static_cast<CardId>(c);
            if (!in_colorless_pool(cid, nativeProgress.revealedEpochs)) continue;
            if (card_def(cid).rarity != colorlessRarities[i]) continue;
            bool dup = false;
            for (int j = 0; j < usedN; ++j) dup = dup || used[j] == cid;
            if (!dup) pool[n++] = static_cast<CardId>(c);
        }
        if (n == 0) continue;
        native_sort_card_ids(pool, n);
        const CardId id = pool[shops.next_int(0, n - 1)];
        used[usedN++] = id;
        (void)rewards.next_float();
        shopCards[shopCount] = make_run_card(id, false);
        merchant_card_hooks(*this, shopCards[shopCount]);
        shopBasePrices[shopCount] = shop_price_value(id, true, shops);
        shopPrices[shopCount] = apply_merchant_discount(*this, shopBasePrices[shopCount]);
        shopSold[shopCount] = false;
        ++shopCount;
    }

    // Relics: two rolled rarities + one shop rarity.
    for (int i = 0; i < 3; ++i) {
        Rarity want;
        if (i == 2) {
            want = Rarity::SPECIAL;
        } else {
            const float u = rewards.next_float();
            want = u < 0.5f ? Rarity::COMMON : (u < 0.83f ? Rarity::UNCOMMON : Rarity::RARE);
        }
        RelicId rid = random_shared_relic(*this, shops, want, true, shopRelics, shopRelicCount);
        if (rid == RelicId::INVALID) rid = random_shared_relic(*this, shops, Rarity::UNCOMMON, true, shopRelics, shopRelicCount);
        if (rid == RelicId::INVALID) rid = random_shared_relic(*this, shops, Rarity::COMMON, true, shopRelics, shopRelicCount);
        if (rid == RelicId::INVALID) rid = random_shared_relic(*this, shops, Rarity::RARE, true, shopRelics, shopRelicCount);
        if (rid == RelicId::INVALID) continue;
        shopRelics[shopRelicCount] = static_cast<int>(rid);
        shopRelicBasePrices[shopRelicCount] = native_round(
            static_cast<float>(relic_merchant_cost(relic_def(rid).rarity)) * shops.next_float(0.85f, 1.15f));
        shopRelicPrices[shopRelicCount] =
            apply_merchant_discount(*this, shopRelicBasePrices[shopRelicCount]);
        shopRelicSold[shopRelicCount] = false;
        ++shopRelicCount;
    }

    // Potions: one distinct batch from the out-of-combat factory.
    PotionId potion_ids[3];
    const int potion_n = random_potions_out_of_combat(shops, potion_ids, 3, nativeProgress.revealedEpochs);
    for (int i = 0; i < potion_n; ++i) {
        const PotionId pid = potion_ids[i];
        if (pid == PotionId::INVALID) continue;
        shopPotions[shopPotionCount] = static_cast<int>(pid);
        int base = 50;
        if (potion_def(pid).rarity == Rarity::UNCOMMON) base = 75;
        else if (potion_def(pid).rarity == Rarity::RARE) base = 100;
        shopPotionBasePrices[shopPotionCount] = native_round(
            static_cast<float>(base) * shops.next_float(0.95f, 1.05f));
        shopPotionPrices[shopPotionCount] =
            apply_merchant_discount(*this, shopPotionBasePrices[shopPotionCount]);
        shopPotionSold[shopPotionCount] = false;
        ++shopPotionCount;
    }
    (void)rewards;
}

int RunContext::spoils_map_count() const {
    int n = 0;
    for (int i = 0; i < deckCount; ++i) n += deck[i].id == CardId::SPOILS_MAP;
    return n;
}

// SpoilsMap.ModifyGeneratedMapLate/AfterMapGenerated (SpoilsActIndex is 1): the
// quest goes on the first Treasure in GetAllMapPoints (column-major) order of
// the final map. With no Treasure the card keeps its earlier coordinate.
// LordsParasol.PurchaseEverything: every stocked character card, colorless card, relic and
// potion via OnTryPurchaseWrapper(ignoreCost: true) -- free, so goldSpent 0 (Maw Bank stays); a
// potion without a free slot (or under Sozu) stays stocked. Then the card removal entry,
// non-cancelable and free (CardShopRemovalsUsed still increases).
// v29: each relic purchase is awaited natively, so a relic that opens a choice (Astrolabe) or a
// reward screen (Cauldron) suspends the purchases until it is resolved; relics bought later in the
// same loop (Potion Belt, Sozu, The Courier) are owned before the potions are bought. The Courier
// is checked at every purchase (Hook.ShouldRefillMerchantEntry), not once at the start.
void RunContext::lords_parasol_purchase_everything() {
    for (int i = 0; i < shopCount; ++i) {
        if (shopSold[i]) continue;
        if (deckCount > MAX_DECK - (run_has_relic(*this, RelicId::BING_BONG) ? 2 : 1)) continue;
        if (!acquire_card(*this, shopCards[i])) continue;
        shopSold[i] = true;
        if (run_has_relic(*this, RelicId::THE_COURIER)) refill_shop_card(*this, i);
    }
    parasolRelicCursor = 0;
    resume_lords_parasol();
}

void RunContext::resume_lords_parasol() {
    if (screen != RunScreen::SHOP || cardGrid.kind || pendingRelicObtainCount || deferredCustomRewards) return;
    if (parasolRelicCursor < 0) { open_parasol_removal(); return; }
    while (parasolRelicCursor < shopRelicCount) {
        const int i = parasolRelicCursor++;
        if (shopRelicSold[i]) continue;
        const RelicId acquired = static_cast<RelicId>(shopRelics[i]);
        if (!can_obtain_relic(*this, acquired) || !add_relic(acquired)) continue;
        shopRelicSold[i] = true;
        apply_new_shop_discount(*this, acquired);
        if (run_has_relic(*this, RelicId::THE_COURIER)) refill_shop_relic(*this, i);
        // The Obtain is still in progress (a selection, queued obtains or a reward screen).
        if (screen != RunScreen::SHOP || cardGrid.kind || pendingRelicObtainCount || deferredCustomRewards) return;
    }
    parasolRelicCursor = -1;
    for (int i = 0; i < shopPotionCount; ++i) {
        if (shopPotionSold[i] || potionCount >= potionSlots || run_has_relic(*this, RelicId::SOZU)) continue;
        add_potion(static_cast<PotionId>(shopPotions[i]));
        shopPotionSold[i] = true;
        if (run_has_relic(*this, RelicId::THE_COURIER)) refill_shop_potion(*this, i);
    }
    if (!removalUsed) {
        parasolRemovalPending = true;
        open_parasol_removal();
    }
}

void RunContext::open_parasol_removal() {
    if (!parasolRemovalPending || screen != RunScreen::SHOP || cardGrid.kind) return;
    parasolRemovalPending = false;
    int eligible = 0;
    for (int i = 0; i < deckCount; ++i) eligible += card_can_transform_from_deck(deck[i]);
    if (!eligible || removalUsed) return;  // FromDeckForRemoval with nothing removable returns no card
    cardGrid = RunCardGrid{}; cardGrid.kind = 6; cardGrid.count = deckCount;
    cardGrid.minSelect = cardGrid.maxSelect = 1; cardGrid.service = 5;
}

void RunContext::fur_coat_mark() {
    if (furCoatAct != act) return;  // CurrentActIndex != FurCoatActIndex: map unchanged
    bool valid = furCoatCount > 0;
    for (int i = 0; i < furCoatCount && valid; ++i) {
        const int idx = map.at(furCoatRow[i], furCoatCol[i]);
        const auto type = idx >= 0 ? static_cast<MapPointType>(map.nodes[idx].type) : MapPointType::UNASSIGNED;
        valid = type == MapPointType::MONSTER || type == MapPointType::ELITE;
    }
    if (valid) return;  // existing marks are re-attached as quests
    // Rng(player, Id) = RunState.Rng.Seed + slot 0 + hash("FUR_COAT"); GetAllMapPoints is
    // column-major; Monster/Elite points; UnstableShuffle; Take(8).
    Rng rng(static_cast<std::uint64_t>(static_cast<std::int64_t>(seed)) + Rng::deterministic_hash_code("FUR_COAT"));
    int rows[MAP_MAX_POINTS], cols[MAP_MAX_POINTS], order[MAP_MAX_POINTS], n = 0;
    for (int col = 0; col < MAP_WIDTH; ++col)
        for (int row = 0; row < MAP_MAX_ROWS; ++row) {
            const int idx = map.at(row, col);
            if (idx < 0) continue;
            const auto type = static_cast<MapPointType>(map.nodes[idx].type);
            if (type != MapPointType::MONSTER && type != MapPointType::ELITE) continue;
            rows[n] = row; cols[n] = col; order[n] = n; ++n;
        }
    rng.shuffle(order, n);
    furCoatCount = static_cast<std::uint8_t>(std::min(8, n));
    for (int i = 0; i < 8; ++i) {
        furCoatRow[i] = i < furCoatCount ? static_cast<std::int8_t>(rows[order[i]]) : 0;
        furCoatCol[i] = i < furCoatCount ? static_cast<std::int8_t>(cols[order[i]]) : 0;
    }
}

bool RunContext::fur_coat_marked(int row, int col) const {
    for (int i = 0; i < furCoatCount; ++i)
        if (furCoatRow[i] == row && furCoatCol[i] == col) return true;
    return false;
}

int RunContext::fur_coat_visible_marks() const {
    if (furCoatAct != act || !run_has_relic(*this, RelicId::FUR_COAT)) return 0;
    int n = 0;
    for (int i = 0; i < furCoatCount; ++i) n += map.at(furCoatRow[i], furCoatCol[i]) >= 0;
    return n;
}

void RunContext::refresh_spoils_quest() {
    if (act != 1 || spoils_map_count() == 0) return;
    for (int col = 0; col < MAP_WIDTH; ++col)
        for (int row = 1; row < map.mapLength; ++row) {
            const int idx = map.index[row][col];
            if (idx >= 0 && map.nodes[idx].type == static_cast<std::int8_t>(MapPointType::TREASURE)) {
                spoilsQuestRow = static_cast<std::int8_t>(row);
                spoilsQuestCol = static_cast<std::int8_t>(col);
                return;
            }
        }
}

// Removing every Spoils Map (BeforeCardRemoved) takes the quest off the map.
bool RunContext::spoils_quest_active() const {
    return act == 1 && spoilsQuestRow >= 0 && map.at(spoilsQuestRow, spoilsQuestCol) >= 0 &&
           spoils_map_count() > 0;
}

void RunContext::prepare_treasure() {
    treasureStage = 0;
    treasureRelic = 0;
    ++treasureRoomsEntered;
    if (run_has_relic(*this, RelicId::SILVER_CRUCIBLE) && !treasureSkipped) {
        treasureSkipped = true;
        return;
    }
    // TreasureRoomRelicSynchronizer.BeginRelicPicking runs on room entry.
    const float roll = runRng[RNG_TREASURE_ROOM_RELICS].next_float();
    const Rarity rarity = roll < 0.5f ? Rarity::COMMON : roll < 0.83f ? Rarity::UNCOMMON : Rarity::RARE;
    bool gorgetAvailable = false;
    for (int s = 0; s < RELIC_BAG_SLOTS; ++s)
        for (int i = 0; i < playerRelicBag.counts[s]; ++i)
            gorgetAvailable |= playerRelicBag.entries[s][i] == static_cast<int>(RelicId::GORGET);
    if (nativeProgress.numberOfRuns == 0 && treasureRoomsEntered == 1 && gorgetAvailable) {
        treasureRelic = static_cast<int>(RelicId::GORGET);
        erase_relic_from_bag(playerRelicBag, RelicId::GORGET);
        erase_relic_from_bag(sharedRelicBag, RelicId::GORGET);
    } else treasureRelic = static_cast<int>(pull_relic(rarity, false, true));
}

void RunContext::roll_treasure() {
    if (treasureRelic < 0) prepare_treasure();
    if (!treasureRelic) { treasureStage = 2; return; }
    clear_custom_rewards(*this);
    Rng &rewards = playerRng[PRNG_REWARDS];
    const int rawGold = rewards.next_int(42, 52);
    run_gain_gold(*this, ascension >= 3 ? rawGold * 3 / 4 : rawGold);
    // OneOffSynchronizer.TryHandleSpoilsMap: on the quest point every Spoils
    // Map in the deck pays 600 gold, completes and leaves the deck.
    if (spoils_quest_active() && curRow == spoilsQuestRow && curCol == spoilsQuestCol) {
        for (int i = 0; i < deckCount;) {
            if (deck[i].id != CardId::SPOILS_MAP) { ++i; continue; }
            run_gain_gold(*this, card_var(deck[i], VarId::GOLD));
            for (int j = i; j + 1 < deckCount; ++j) deck[j] = deck[j + 1];
            deck[--deckCount] = Card{};
        }
        spoilsQuestRow = spoilsQuestCol = -1;
    }
    pendingGoldReward = pendingRecoveredGold = pendingPotionReward = 0;
    pendingRelicCount = 0;
    pendingCardReward = rewardReturnToRewards = pendingReturnToEvent = rewardIsBoss = false;
    treasureStage = 1;
    screen = RunScreen::TREASURE;
}

int RunContext::roll_unknown_room_type() {
    const int priorUnknowns = unknownMapPointsVisited++;
    // UnknownMapPointOdds.Roll applies this tutorial before relic hooks/RNG.
    if (nativeProgress.numberOfRuns == 0 && priorUnknowns <= 2)
        return static_cast<int>(priorUnknowns < 2 ? RoomType::EVENT : RoomType::MONSTER);
    // BuildRoomTypeBlacklist: shops are blacklisted when the previous map point's
    // history has a Shop room (a Shop point or an Unknown that rolled Shop) or when
    // every child of the current node is a shop (single-player rules). The roll
    // happens before the current point is appended to the history, so
    // lastPointType still describes the previous point here (see enter_map_point).
    bool blacklistShop = lastPointType == static_cast<int>(MapPointType::SHOP);
    if (!blacklistShop) {
        const int idx = map.at(curRow, curCol);
        if (idx >= 0 && map.nodes[idx].childCount > 0) {
            blacklistShop = true;
            for (int i = 0; i < map.nodes[idx].childCount; ++i) {
                if (map.nodes[map.nodes[idx].children[i]].type !=
                    static_cast<int>(MapPointType::SHOP)) {
                    blacklistShop = false;
                    break;
                }
            }
        }
    }
    Rng &rng = runRng[RNG_UNKNOWN_MAP_POINT];
    const float roll = rng.next_float();
    if ((goldenPathAct == act && run_has_relic(*this, RelicId::GOLDEN_COMPASS)) || run_lantern_key_active(*this)) {
        // The allowed set is {Event}; the native roll still consumes NextFloat
        // and does not grow any non-event odds.
        return static_cast<int>(RoomType::EVENT);
    }
    RoomType rolled = RoomType::EVENT;
    float acc = 0.0f;
    bool done = false;
    // Insertion order of the reference dictionary: Monster, Elite, Treasure, Shop.
    const RoomType order[4] = {RoomType::MONSTER, RoomType::ELITE, RoomType::TREASURE,
                               RoomType::SHOP};
    for (const RoomType t : order) {
        float odds = 0.0f;
        switch (t) {
            case RoomType::MONSTER: odds = unknownMonsterOdds; break;
            case RoomType::ELITE: odds = unknownEliteOdds; break;
            case RoomType::TREASURE: odds = unknownTreasureOdds; break;
            case RoomType::SHOP: odds = unknownShopOdds; break;
            default: break;
        }
        if (odds < 0.0f || (t == RoomType::MONSTER && run_has_relic(*this, RelicId::JUZU_BRACELET))) continue;
        if (t == RoomType::SHOP && blacklistShop) continue;
        acc += odds;
        if (roll <= acc) {
            rolled = t;
            done = true;
            break;
        }
    }
    (void)done;
    // Reset the rolled outcome, grow the others by their base odds.
    const float base[4] = {0.1f, -1.0f, 0.02f, 0.03f};
    float *odds[4] = {&unknownMonsterOdds, &unknownEliteOdds, &unknownTreasureOdds,
                      &unknownShopOdds};
    for (int i = 0; i < 4; ++i) {
        if (order[i] == RoomType::SHOP && blacklistShop) continue;
        if (order[i] == RoomType::MONSTER && run_has_relic(*this, RelicId::JUZU_BRACELET)) continue;
        if (rolled == order[i]) {
            *odds[i] = base[i];
        } else {
            *odds[i] += base[i];
        }
    }
    return static_cast<int>(rolled);
}

void RunContext::complete_rest_option(int bit) {
    restUsedOptions |= static_cast<std::uint8_t>(1u << bit);
    if (!run_has_relic(*this, RelicId::MINIATURE_TENT)) restUsedOptions = 255;
    if (hp <= 0) screen = RunScreen::RUN_OVER;
}

void RunContext::finish_room() {
    screen = hp > 0 ? RunScreen::MAP : RunScreen::RUN_OVER;
}

void RunContext::enter_map_point(int nodeIdx) {
    if (nodeIdx < 0 || nodeIdx >= map.pointCount) return;
    int row = -1;
    int col = -1;
    const int lastRow = map.mapLength + (map.secondBossIdx >= 0 ? 1 : 0);
    for (int r = 0; r <= lastRow && r < MAP_MAX_ROWS && row < 0; ++r) {
        for (int c = 0; c < MAP_WIDTH; ++c) {
            if (map.index[r][c] == nodeIdx) {
                row = r;
                col = c;
                break;
            }
        }
    }
    if (row < 0) return;
    const int previous = map.at(curRow, curCol);
    if (previous >= 0) {
        const auto &point = map.nodes[previous];
        bool linked = false;
        for (int i = 0; i < point.childCount; ++i) linked |= point.children[i] == nodeIdx;
        if (!linked)
            for (int i = 0; i < relicCount; ++i)
                if (relics[i] == static_cast<int>(RelicId::WINGED_BOOTS) &&
                    run_relic_active_at(*this, i) && relicAux[i] < 3) ++relicAux[i];
    }
    curRow = static_cast<std::int8_t>(row);
    curCol = static_cast<std::int8_t>(col);
    mark_visited(*this, nodeIdx);
    actFloor = row + 1;
    ++floor;
    // MawBank.AfterRoomEntered: +12 gold once the room has been created and entered
    // (after the event is picked and started, the shop stocked, ...), not before.
    auto mawBank = [&]() {
        if (run_has_relic(*this, RelicId::MAW_BANK) && !mawBankPurchased) run_gain_gold(*this, 12);
    };
    const MapPointType point = static_cast<MapPointType>(map.nodes[nodeIdx].type);
    // lastPointType records this point for the NEXT Unknown roll: SHOP iff its
    // room is a Shop (MapPointHistoryEntry.HasRoomOfType(Shop)). It is assigned
    // after the room type is known, never before roll_unknown_room_type().

    // Dowsing.BeforeRoomEntered: the map point (not its rolled room type)
    // advances each quest card. Nested event combats never enter this method.
    auto advanceDowsing = [&]() {
        if (point != MapPointType::UNKNOWN) return;
        std::uint16_t quests[MAX_DECK]; int questCount = 0;
        for (int i = 0; i < deckCount; ++i)
            if (deck[i].id == CardId::DOWSING) quests[questCount++] = deck[i].uid;
        for (int q = 0; q < questCount; ++q) {
            int i = 0;
            while (i < deckCount && deck[i].uid != quests[q]) ++i;
            if (i == deckCount || ++deck[i].guiltyCombatsSeen < 5) continue;
            // CardCmd.Transform appends its replacement to the deck and runs
            // the normal added-card hooks (eggs, BingBong, LuckyFysh, etc.).
            const Card replacement = make_run_card(CardId::ABUNDANCE, false);
            for (int j = i; j + 1 < deckCount; ++j) deck[j] = deck[j + 1];
            deck[--deckCount] = Card{};
            if (!add_card_to_deck(replacement))
                throw std::logic_error("Dowsing transformation exceeds deck capacity");
        }
    };

    RoomType room = RoomType::MONSTER;
    switch (point) {
        case MapPointType::ANCIENT:
            lastPointType = static_cast<std::int8_t>(point);
            event_begin(*this, event_ancient_for_act(*this), true);
            mawBank();
            return;
        case MapPointType::UNKNOWN:
            room = static_cast<RoomType>(roll_unknown_room_type());
            break;
        case MapPointType::SHOP: room = RoomType::SHOP; break;
        case MapPointType::TREASURE: room = RoomType::TREASURE; break;
        case MapPointType::REST: room = RoomType::REST; break;
        case MapPointType::MONSTER: room = RoomType::MONSTER; break;
        case MapPointType::ELITE: room = RoomType::ELITE; break;
        case MapPointType::BOSS: room = RoomType::BOSS; break;
        default: room = RoomType::MONSTER; break;
    }
    lastPointType = static_cast<std::int8_t>(room == RoomType::SHOP ? MapPointType::SHOP : point);

    // Native creates/selects the room before BeforeRoomEntered. Events must
    // therefore run their eligibility check before this card transforms.
    if (room != RoomType::EVENT) advanceDowsing();
    // Planisphere.AfterRoomEntered (Unknown points): heal 5 once the room exists. For a
    // fight the battle copies the run HP, so it heals first; other rooms heal after the
    // room is set up (an event's IsAllowed and first page see the HP before the heal).
    auto planisphere = [&]() {
        if (point == MapPointType::UNKNOWN && run_has_relic(*this, RelicId::PLANISPHERE) && hp > 0)
            hp = std::min(maxHp, hp + 5);  // Planisphere Heal 5
    };
    const bool combatRoom = room == RoomType::MONSTER || room == RoomType::ELITE || room == RoomType::BOSS;
    if (combatRoom) planisphere();

    // Combat copies the run gold into the battle and writes it back afterwards; no
    // combat-start effect reads gold, so the bank pays before the fight is set up.
    if (room == RoomType::MONSTER || room == RoomType::ELITE || room == RoomType::BOSS) mawBank();
    switch (room) {
        case RoomType::MONSTER:
            combatIsElite = false;
            combatIsBoss = false;
            ++combatsFought;
            begin_combat(static_cast<Encounter>(
                normalBagN > 0 ? normalBag[normalBagPos % normalBagN]
                               : static_cast<std::uint16_t>(Encounter::INVALID)));
            if (normalBagN > 0) ++normalBagPos;
            break;
        case RoomType::ELITE:
            combatIsElite = true;
            combatIsBoss = false;
            ++combatsFought;
            ++elitesFought;
            begin_combat(static_cast<Encounter>(
                eliteBagN > 0 ? eliteBag[eliteBagPos % eliteBagN]
                              : static_cast<std::uint16_t>(Encounter::INVALID)));
            if (eliteBagN > 0) ++eliteBagPos;
            break;
        case RoomType::BOSS:
            combatIsBoss = true;
            combatIsElite = false;
            ++combatsFought;
            ++bossesFought;
            begin_combat(static_cast<Encounter>(
                nodeIdx == map.secondBossIdx && secondBossEncounter > 0 ? secondBossEncounter
                : (bossEncounter > 0 ? bossEncounter : static_cast<int>(Encounter::INVALID))));
            break;
        case RoomType::EVENT: {
            int evt = -1;
            if (eventBagN > 0) {
                // RoomSet::EnsureNextEventIsValid examines at most one bag
                // cycle; if exhausted, the reference allows repetition.
                for (int i = 0; i < eventBagN; ++i) {
                    const int candidate = eventBag[eventBagPos % eventBagN];
                    const bool seen = candidate < MAX_EVENTS &&
                        ((visitedEvents[candidate / 64] >> (candidate % 64)) & 1u) != 0;
                    if (!seen && event_is_allowed(*this, candidate)) break;
                    ++eventBagPos;
                }
                evt = eventBag[eventBagPos % eventBagN];
                ++eventBagPos;
                evt = event_modify_next(*this, evt);  // Hook.ModifyNextEvent (Lantern Key)
                if (evt >= 0 && evt < MAX_EVENTS)
                    visitedEvents[evt / 64] |= std::uint64_t{1} << (evt % 64);
            }
            advanceDowsing();
            event_begin(*this, evt, false);
            mawBank();
            planisphere();
            break;
        }
        case RoomType::REST:
            restUsedOptions = 0;
            screen = RunScreen::REST;
            relic_persistent_rest_entered(*this);
            // Both relics trigger on entering the room, before choosing an option.
            if (run_has_relic(*this, RelicId::ETERNAL_FEATHER))
                hp = std::min(maxHp, hp + 3 * (deckCount / 5));
            if (run_has_relic(*this, RelicId::VENERABLE_TEA_SET)) teaSetPending = true;
            mawBank();
            break;
        case RoomType::SHOP:
            roll_shop();
            if (run_has_relic(*this, RelicId::MEAL_TICKET)) hp = std::min(maxHp, hp + 15);
            screen = RunScreen::SHOP;
            parasolRelicCursor = -1;
            // LordsParasol and MawBank are both AfterRoomEntered relics: relic-bar order decides
            // whether the bank pays before Parasol's purchases disable it.
            {
                int bankSlot = -1, parasolSlot = -1;
                for (int i = 0; i < relicCount; ++i) {
                    if (relics[i] == static_cast<int>(RelicId::MAW_BANK) && bankSlot < 0) bankSlot = i;
                    if (relics[i] == static_cast<int>(RelicId::LORDS_PARASOL) && parasolSlot < 0) parasolSlot = i;
                }
                const bool bankFirst = parasolSlot < 0 || (bankSlot >= 0 && bankSlot < parasolSlot);
                if (bankFirst) mawBank();
                // LordsParasol.AfterRoomEntered (relic order: Meal Ticket's heal is unaffected).
                if (run_has_relic(*this, RelicId::LORDS_PARASOL)) lords_parasol_purchase_everything();
                if (!bankFirst) mawBank();
            }
            planisphere();
            break;
        case RoomType::TREASURE:
            prepare_treasure();
            screen = RunScreen::TREASURE;
            mawBank();
            planisphere();
            break;
    }
}

void RunContext::finish_combat() {
    sync_stolen_cards();
    inBattle = false;
    // Combat uses the same long-lived run streams as the reference. Persist
    // their advanced states before the next room/event draw.
    runRng[RNG_SHUFFLE] = battle.shuffleRng;
    runRng[RNG_COMBAT_CARD_GENERATION] = battle.cardGenerationRng;
    runRng[RNG_COMBAT_POTION_GENERATION] = battle.potionRng;
    runRng[RNG_COMBAT_CARD_SELECTION] = battle.cardSelectionRng;
    runRng[RNG_COMBAT_ENERGY_COSTS] = battle.energyCostRng;
    runRng[RNG_COMBAT_TARGETS] = battle.targetRng;
    runRng[RNG_MONSTER_AI] = battle.monsterAiRng;
    runRng[RNG_NICHE] = battle.nicheRng;
    runRng[RNG_COMBAT_ORBS] = battle.orbRng;
    sync_potions_from_battle();
    sync_relics_from_battle();
    // Seal of Gold spends real run gold during combat.
    gold = std::max(0, battle.gold);
    // Goopy grows its DeckVersion on every play (Goopy.AfterCardPlayed).
    for (int g = 0; g < battle.goopyCount; ++g)
        for (int i = 0; i < deckCount; ++i)
            if (deck[i].uid == battle.goopyUids[g] && deck[i].enchantment == EnchantmentId::GOOPY) {
                deck[i].enchantmentAmount = static_cast<std::int16_t>(
                    std::min(32767, deck[i].enchantmentAmount + battle.goopyGrowth[g]));
                break;
            }
    const bool eventFight = eventCombat;
    if (battle.outcome == Outcome::TRUNCATED) {
        hp = battle.player.hp;
        maxHp = battle.player.maxHp;
        truncated = true;
        won = false;
        screen = RunScreen::RUN_OVER;
        return;
    }
    if (battle.outcome == Outcome::PLAYER_VICTORY) {
        clear_custom_rewards(*this);
        bool hasStolenRewards = false;
        for (int i = 0; i < stolenSyncCount; ++i) {
            stolenRewardPending[i] = stolenOriginalPresent[i] && battle.theftReturned[i] &&
                                     !(combatIsBoss && act == MAX_ACTS - 1);
            hasStolenRewards |= stolenRewardPending[i];
        }
        hp = battle.player.hp;
        maxHp = battle.player.maxHp;
        // ImprovementPower.AfterCombatEnd: upgrade Amount random upgradable deck
        // cards (CombatCardSelection NextItem, without replacement).
        if (battle.player_power(PowerId::IMPROVEMENT) > 0) {
            int candidates[MAX_DECK], n = 0;
            for (int i = 0; i < deckCount; ++i) if (card_upgradable(deck[i])) candidates[n++] = i;
            for (int k = 0; k < battle.player_power(PowerId::IMPROVEMENT) && n > 0; ++k) {
                const int pick = runRng[RNG_COMBAT_CARD_SELECTION].next_int_range(0, n);
                card_apply_upgrade(deck[candidates[pick]]);
                for (int i = pick; i + 1 < n; ++i) candidates[i] = candidates[i + 1];
                --n;
            }
        }
        pendingGoldReward = 0;
        pendingRecoveredGold = battle.recoveredStolenGold;
        pendingPotionReward = 0;
        pendingRelicCount = 0;
        for (int i = 0; i < MAX_REWARD_RELICS; ++i) {
            pendingRelics[i] = 0;
            pendingRelicClaimed[i] = false;
        }
        pendingCardReward = false;
        rewardReturnToRewards = false;
        pendingReturnToEvent = false;
        // Guilty belongs to the persistent deck. Each physical copy keeps its
        // own counter and is removed after its fifth completed combat.
        for (int i = 0; i < deckCount;) {
            Card &card = deck[i];
            if (card.id == CardId::GUILTY && ++card.guiltyCombatsSeen >= 5) {
                for (int j = i + 1; j < deckCount; ++j) deck[j - 1] = deck[j];
                --deckCount;
            } else {
                ++i;
            }
        }
        relics_combat_end(*this, true, combatIsBoss);
        // WarHammer.AfterCombatVictory (Elite rooms): upgrade 4 random upgradable
        // deck cards (StableShuffle with the run Niche stream, take 4).
        if (combatIsElite && run_has_relic(*this, RelicId::WAR_HAMMER)) {
            int candidates[MAX_DECK], n = 0;
            for (int i = 0; i < deckCount; ++i) if (card_upgradable(deck[i])) candidates[n++] = i;
            native_sort_card_indices(*this, candidates, n);
            runRng[RNG_NICHE].shuffle(candidates, n);
            for (int i = 0; i < std::min(4, n); ++i) card_apply_upgrade(deck[candidates[i]]);
        }
        relics_after_combat_end_lifecycle(*this);
        // WongosMysteryTicket.TryModifyRewards: once five combats are done, the
        // next combat-room reward set gets three relics (GaveRelic: counter 6).
        // Encounters with ShouldGiveRewards == false skip reward generation.
        const bool wongoDue = run_has_relic(*this, RelicId::WONGOS_MYSTERY_TICKET) && wongoCombats == 5;
        Rng &rewards = playerRng[PRNG_REWARDS];
        auto grantWongo = [&] {
            for (int i = 0; i < 3; ++i) queue_random_relic_reward(rewards);
            wongoCombats = 6;
        };
        if (eventFight && !event_fight_room_rewards(*this)) {
            eventCombat = false;
            if (pendingRelicCount > 0 || pendingRecoveredGold > 0 || hasStolenRewards) {
                pendingReturnToEvent = true;
                screen = RunScreen::REWARDS;
            } else {
                event_resume_after_combat(*this);
            }
            return;
        }
        if (combatIsBoss && act == MAX_ACTS - 1) {
            // WithRewardsFromRoom returns before appending CombatRoom extra
            // rewards for either final-act boss; modifier rewards still apply.
            pendingRecoveredGold = 0;
            const bool anotherBoss = map.secondBossIdx >= 0 &&
                                     map.at(curRow, curCol) != map.secondBossIdx;
            rewardIsBoss = !anotherBoss;
            if (wongoDue) grantWongo();
            if (pendingRelicCount > 0 || pendingRecoveredGold > 0) {
                screen = RunScreen::REWARDS;
            } else if (anotherBoss) {
                finish_room();
            } else {
                won = true;
                screen = RunScreen::RUN_OVER;
            }
            return;
        }
        int minGold = 10;
        int maxGold = 20;
        if (combatIsElite) {
            minGold = 35;
            maxGold = 45;
        } else if (combatIsBoss) {
            minGold = 100;
            maxGold = 100;
        }
        if (ascension >= 3) {
            minGold = minGold * 3 / 4;
            maxGold = maxGold * 3 / 4;
        }
        // Event encounters are Monster rooms; FakeMerchantEventEncounter
        // overrides Min/MaxGoldReward (without the Poverty multiplier).
        if (eventFight && event_fight_gold(*this) >= 0) minGold = maxGold = event_fight_gold(*this);
        // PotionRewardOdds.Roll: ShouldForcePotionReward (White Beast Statue) returns
        // before any RNG or odds change. Otherwise the threshold is the current odds
        // plus eliteBonus * 0.5 in Elite rooms, and that same comparison decides
        // both the drop and the update (-0.1 when dropped, +0.1 when not).
        bool potionDropped = true;
        if (!run_has_relic(*this, RelicId::WHITE_BEAST_STATUE)) {
            const float threshold = potionRewardOdds + (combatIsElite ? 0.25f * 0.5f : 0.0f);
            potionDropped = rewards.next_float() < threshold;
            if (potionDropped) potionRewardOdds -= 0.1f;
            else potionRewardOdds += 0.1f;
        }
        // EncounterModel.CalculateGoldProportion: Monster rooms scale gold by the
        // share of spawned enemy kinds that did not escape and give no gold reward
        // at all when it is zero (Elite/Boss rooms always give full gold).
        const float goldProportion = combatIsElite || combatIsBoss ? 1.0f : battle_gold_proportion(battle);
        // RewardsSet rolls potion availability while building the list, then
        // populates gold, potion, cards and relics in that order.
        if (goldProportion > 0.0f) {
            if (goldProportion < 1.0f) {
                minGold = native_round(static_cast<float>(minGold) * goldProportion);
                maxGold = native_round(static_cast<float>(maxGold) * goldProportion);
            }
            pendingGoldReward = rewards.next_int(minGold, maxGold);
        }
        if (potionDropped) {
            pendingPotionReward = static_cast<int>(random_potion_out_of_combat(rewards, nativeProgress.revealedEpochs));
            pendingPotions[0] = pendingPotionReward;
            pendingPotionCount = 1;
        }
        roll_card_reward(combatIsBoss);
        // CardFactory.CreateForReward -> Hook.TryModifyCardRewardOptions(+Late):
        // Lasting Candy, then eggs / Silver Crucible / Lava Lamp / ... in order.
        offeredCount = apply_card_reward_hooks(*this, offered, offeredCount, MAX_REWARD_CARD_CHOICES,
                                               combatIsBoss ? 2 : combatIsElite ? 1 : 0,
                                               !battle.lavaLampTookQualifyingDamage);
        pendingCardReward = offeredCount > 0;
        if (combatIsElite) queue_random_relic_reward(rewards);
        if (pendingCardReward) {
            rewardCardCounts[0] = offeredCount;
            rewardCardPending[0] = true;
            rewardCardRecipes[0].kind = combatIsBoss ? 3 : combatIsElite ? 2 : 1;
            rewardCardCanReroll[0] = run_has_relic(*this, RelicId::DRIFTWOOD);
            for (int i = 0; i < offeredCount; ++i) rewardCards[0][i] = offered[i];
        }
        // RewardsSet.TryModifyRewards appends in inventory order, then Populate
        // generates the appended rewards after the original gold/potion/card/relic.
        int cardRewardSlot=1;
        const bool originalElite=combatIsElite, originalBossReward=rewardIsBoss;
        const int originalOfferedCount=offeredCount;
        Card originalOffered[MAX_REWARD_CARD_CHOICES];std::copy(offered,offered+offeredCount,originalOffered);
        for(int slot=0;slot<relicCount;++slot) {
            if(!run_relic_active_at(*this,slot))continue;
            const auto relic=static_cast<RelicId>(relics[slot]);
            if(relic==RelicId::BLACK_STAR && originalElite) queue_random_relic_reward(rewards);
            // AmethystAubergine.TryModifyRewards: an already-populated GoldReward(15)
            // (no RNG) in every combat room except the final act's bosses.
            if(relic==RelicId::AMETHYST_AUBERGINE) {
                bool queued=false;
                for(int &g:extraGoldRewards) if(g==0){g=15;queued=true;break;}
                if(!queued) throw std::logic_error("Amethyst Aubergine gold reward capacity");
            }
            if(relic==RelicId::LAVA_ROCK && combatIsBoss && act==0 && !lavaRockTriggered) {
                queue_random_relic_reward(rewards);queue_random_relic_reward(rewards);lavaRockTriggered=true;
            }
            const bool prayer=relic==RelicId::PRAYER_WHEEL && !originalElite && !combatIsBoss;
            const bool white=relic==RelicId::WHITE_STAR && originalElite;
            if(!prayer && !white)continue;
            combatIsElite=false;roll_card_reward(white);combatIsElite=originalElite;
            offeredCount=apply_card_reward_hooks(*this,offered,offeredCount,MAX_REWARD_CARD_CHOICES,
                white?2:0,!battle.lavaLampTookQualifyingDamage);
            if(cardRewardSlot>=MAX_CARD_REWARDS)throw std::logic_error("Combat card reward capacity exhausted");
            rewardCardCounts[cardRewardSlot]=offeredCount;rewardCardPending[cardRewardSlot]=offeredCount>0;
            rewardCardRecipes[cardRewardSlot].kind = white ? 3 : 1;
            rewardCardCanReroll[cardRewardSlot] = run_has_relic(*this, RelicId::DRIFTWOOD);
            std::copy(offered,offered+offeredCount,rewardCards[cardRewardSlot++]);
        }
        offeredCount=originalOfferedCount;std::copy(originalOffered,originalOffered+offeredCount,offered);
        rewardIsBoss=originalBossReward;
        // Once per complete reward set, after every CardReward was populated.
        if(pendingCardReward)for(int slot=0;slot<relicCount;++slot)
            if(run_relic_active_at(*this,slot) && relics[slot]==static_cast<int>(RelicId::LASTING_CANDY))++relicAux[slot];
        if (wongoDue) grantWongo();
        if (eventFight) {
            // CombatRoom.ExtraRewards follow the room rewards; afterwards the
            // event resumes or (shouldResumeAfterCombat false) the room ends.
            eventCombat = false;
            event_fight_extra_rewards(*this);
            pendingReturnToEvent = true;
        }
        // RoyaltiesPower.AfterCombatEnd -> CombatRoom.AddExtraReward(GoldReward),
        // after any extras the event attached when the fight began.
        if (const int royalties = battle.player_power(PowerId::ROYALTIES); royalties > 0) {
            for (int &g : extraGoldRewards)
                if (g == 0) { g = royalties; break; }
        }
        pendingCardRemovals = std::max(0, battle.player_power(PowerId::FORBIDDEN_GRIMOIRE));
        // These extras already belong to the combat reward screen; they are
        // not a nested OfferCustom continuation waiting for an action guard.
        deferredCustomRewards = false;
        screen = RunScreen::REWARDS;
    } else {
        hp = 0;
        won = false;
        screen = RunScreen::RUN_OVER;
    }
}

std::vector<int> RunContext::available_map_nodes() const {
    std::vector<int> out;
    const int idx = map.at(curRow, curCol);
    if (idx >= 0) {
        const MapNode &n = map.nodes[idx];
        bool freeTravel = false;
        for (int i = 0; i < relicCount; ++i)
            freeTravel |= relics[i] == static_cast<int>(RelicId::WINGED_BOOTS) &&
                          run_relic_active_at(*this, i) && relicAux[i] < 3;
        if (freeTravel) {
            for (int col = 0; col < MAP_WIDTH; ++col) {
                const int target = map.at(curRow + 1, col);
                if (target >= 0) out.push_back(target);
            }
            std::sort(out.begin(), out.end());
            return out;
        }
        for (int i = 0; i < n.childCount && i < MAP_MAX_EDGES; ++i) {
            out.push_back(n.children[i]);
        }
        std::sort(out.begin(), out.end());
        return out;
    }
    // Act start: any node in row 1.
    for (int c = 0; c < MAP_WIDTH; ++c) {
        const int v = map.at(1, c);
        if (v >= 0) out.push_back(v);
    }
    return out;
}

std::vector<RunAction> RunContext::legal_actions() const {
    std::vector<RunAction> out;
    auto append_potions = [&] {
        if (screen == RunScreen::COMBAT || screen == RunScreen::RUN_OVER || hp <= 0 ||
            !event_can_remove_potions(*this)) return;
        for (int i = 0; i < potionSlots; ++i) {
            if (!potions[i]) continue;
            out.push_back({RunActionType::DISCARD_POTION, i});
            const PotionId id = static_cast<PotionId>(potions[i]);
            if (potion_def(id).usage == PotionUsage::ANY_TIME &&
                (id != PotionId::FOUL_POTION || foul_potion_usable_out_of_combat(*this)))
                out.push_back({RunActionType::USE_POTION, i});
        }
    };
    if (cardGrid.kind) {
        if ((cardGrid.kind == 3 || cardGrid.kind >= 13 || ((cardGrid.kind == 5 || cardGrid.kind >= 6) && cardGrid.preview)) &&
            cardGrid.selectedCount >= cardGrid.minSelect)
            out.push_back({RunActionType::CONFIRM_GRID_CARDS, 0});
        if (cardGrid.preview) out.push_back({RunActionType::CANCEL_GRID_PREVIEW, 0});
        else if (cardGrid.service && cardGrid.service != 5) out.push_back({RunActionType::CANCEL_GRID_SELECTION, 0});
        for (int i = 0; i < cardGrid.count; ++i)
            if (card_grid_can_select(*this, i)) out.push_back({RunActionType::SELECT_GRID_CARD, i});
        append_potions();
        return out;
    }
    switch (screen) {
        case RunScreen::MAP:
            for (const int idx : available_map_nodes()) {
                out.push_back({RunActionType::MOVE, idx});
            }
            break;
        case RunScreen::CARD_REWARD:
            if (activeCardReward >= 0 && rewardCardCanReroll[activeCardReward])
                out.push_back({RunActionType::REROLL_CARD_REWARD, 0});
            if (deckCount <= MAX_DECK - (run_has_relic(*this, RelicId::BING_BONG) ? 2 : 1))
                for (int i = 0; i < offeredCount; ++i) out.push_back({RunActionType::TAKE_CARD, i});
            out.push_back({RunActionType::SKIP_CARD, 0});
            if (run_has_relic(*this, RelicId::PAELS_WING) &&
                ((paelsWingSkips + 1) % 2 != 0 || relicCount < MAX_RELICS))
                out.push_back({RunActionType::SACRIFICE_CARD_REWARD, 0});
            break;
        case RunScreen::REST:
            if(restUsedOptions) out.push_back({RunActionType::REST_PROCEED,0});
            if(!(restUsedOptions & 32) && relic_persistent_can_hatch(*this)) out.push_back({RunActionType::REST_HATCH,0});
            if(!(restUsedOptions & 64) && run_has_relic(*this,RelicId::PUMPKIN_CANDLE))out.push_back({RunActionType::REST_KINDLE,0});
            if(!(restUsedOptions & 1)) out.push_back({RunActionType::REST_HEAL, 0});
            for (int i = 0; i < deckCount; ++i) {
                if (!(restUsedOptions & 2) && card_upgradable(deck[i])) { out.push_back({RunActionType::REST_UPGRADE, 0}); break; }
            }
            if (!(restUsedOptions & 4) && run_has_relic(*this, RelicId::SHOVEL)) out.push_back({RunActionType::REST_DIG, 0});
            // MeatCleaver adds CookRestSiteOption, enabled with >= 2 removable cards.
            if (!(restUsedOptions & 128) && run_has_relic(*this, RelicId::MEAT_CLEAVER)) {
                int removable = 0;
                for (int i = 0; i < deckCount; ++i) removable += card_can_transform_from_deck(deck[i]);
                if (removable >= 2) out.push_back({RunActionType::REST_COOK, 0});
            }
            if (!(restUsedOptions & 16) && run_has_relic(*this, RelicId::PAELS_GROWTH)) {
                int marked = 0;
                for (int i = 0; i < deckCount; ++i)
                    if (deck[i].enchantment == EnchantmentId::CLONE) ++marked;
                const int copies = run_has_relic(*this, RelicId::BING_BONG) ? 2 : 1;
                if (marked * copies <= MAX_DECK - deckCount)
                    out.push_back({RunActionType::REST_CLONE, 0});
            }
            if (run_has_relic(*this, RelicId::GIRYA)) {
                int lifts = 0;
                for (int i = 0; i < relicCount; ++i) {
                    if (relics[i] == static_cast<int>(RelicId::GIRYA)) lifts = relicAux[i];
                }
                if (!(restUsedOptions & 8) && lifts < 3) out.push_back({RunActionType::REST_LIFT, 0});
            }
            break;
        case RunScreen::SHOP:
            for (int i = 0; i < shopCount; ++i) {
                if (!shopSold[i] && gold >= shopPrices[i] &&
                    deckCount <= MAX_DECK - (run_has_relic(*this, RelicId::BING_BONG) ? 2 : 1)) {
                    out.push_back({RunActionType::BUY_CARD, i});
                }
            }
            for (int i = 0; i < shopRelicCount; ++i) {
                if (!shopRelicSold[i] && gold >= shopRelicPrices[i] &&
                    can_obtain_relic(*this, static_cast<RelicId>(shopRelics[i]))) {
                    out.push_back({RunActionType::BUY_RELIC, i});
                }
            }
            for (int i = 0; i < shopPotionCount; ++i) {
                if (!shopPotionSold[i] && gold >= shopPotionPrices[i] &&
                    potionCount < potionSlots && !run_has_relic(*this, RelicId::SOZU)) {
                    out.push_back({RunActionType::BUY_POTION, i});
                }
            }
            if (!removalUsed && gold >= removalPrice) {
                for (int i = 0; i < deckCount; ++i) {
                    if (!card_can_transform_from_deck(deck[i])) continue;
                    out.push_back({RunActionType::REMOVE_CARD, 0});
                    break;
                }
            }
            out.push_back({RunActionType::LEAVE_SHOP, 0});
            break;
        case RunScreen::EVENT:
            if (crystalSphere.active) {
                for (int cell = 0; cell < CRYSTAL_SPHERE_CELLS; ++cell)
                    if (crystal_sphere_cell_clickable(*this, cell)) {
                        out.push_back({RunActionType::CRYSTAL_SPHERE_SMALL, cell});
                        out.push_back({RunActionType::CRYSTAL_SPHERE_BIG, cell});
                    }
            } else if (eventCardSelection) {
                for (int i = 0; i < deckCount; ++i)
                    if (event_card_selectable(*this, i)) out.push_back({RunActionType::EVENT_SELECT_CARD, i});
            } else {
                for (int i = 0; i < event_option_count(*this); ++i)
                    if (event_option_available(*this, i)) out.push_back({RunActionType::EVENT_CHOICE, i});
            }
            break;
        case RunScreen::TREASURE:
            if (treasureStage == 0) out.push_back({RunActionType::COLLECT, 0});
            else {
                if (treasureStage == 1 && treasureRelic > 0 &&
                    can_obtain_relic(*this, static_cast<RelicId>(treasureRelic)))
                    out.push_back({RunActionType::TAKE_TREASURE_RELIC, 0});
                out.push_back({RunActionType::LEAVE_TREASURE, 0});
            }
            break;
        case RunScreen::REWARDS:
            if (pendingGoldReward > 0) out.push_back({RunActionType::TAKE_GOLD_REWARD, 0});
            if (pendingRecoveredGold > 0) out.push_back({RunActionType::TAKE_GOLD_REWARD, 1});
            for (int i = 0; i < MAX_EXTRA_GOLD_REWARDS; ++i)
                if (extraGoldRewards[i] > 0) out.push_back({RunActionType::TAKE_GOLD_REWARD, 2 + i});
            if (pendingPotionCount > 0) {
                for (int i = 0; i < pendingPotionCount; ++i)
                    if (pendingPotions[i] && (potionCount < potionSlots || run_has_relic(*this, RelicId::SOZU)))
                        out.push_back({RunActionType::TAKE_POTION_REWARD, i});
            }
            for (int i = 0; i < pendingRelicCount; ++i) {
                const RelicId id = static_cast<RelicId>(pendingRelics[i]);
                if (!pendingRelicClaimed[i] && can_obtain_relic(*this, id, 1))
                    out.push_back({RunActionType::TAKE_RELIC_REWARD, i});
            }
            for (int i = 0; i < MAX_CARD_REWARDS; ++i)
                if (rewardCardPending[i]) out.push_back({RunActionType::OPEN_CARD_REWARD, i});
            for (int i = 0; i < pendingCardRemovals; ++i)
                out.push_back({RunActionType::OPEN_CARD_REMOVAL_REWARD, i});
            for (int i = 0; i < MAX_SPECIAL_CARD_REWARDS; ++i)
                if (specialRewardPending[i] && deckCount <= MAX_DECK - (run_has_relic(*this, RelicId::BING_BONG) ? 2 : 1))
                    out.push_back({RunActionType::TAKE_SPECIAL_CARD_REWARD, i});
            for (int i = 0; i < stolenSyncCount; ++i) {
                if (!stolenRewardPending[i]) continue;
                if (deckCount <= MAX_DECK - (run_has_relic(*this, RelicId::BING_BONG) ? 2 : 1))
                    out.push_back({RunActionType::TAKE_STOLEN_CARD_REWARD, i});

            }
            if (neowsBonesStage != 1) out.push_back({RunActionType::LEAVE_REWARDS, 0});
            break;
        case RunScreen::COMBAT:
        case RunScreen::RUN_OVER:
            break;
    }
    append_potions();
    return out;
}

bool RunContext::use_potion_out_of_combat(int idx) {
    if (!event_can_remove_potions(*this)) return false;
    if (idx < 0 || idx >= potionSlots || !potions[idx]) return false;
    const PotionId id = static_cast<PotionId>(potions[idx]);
    if (potion_def(id).usage != PotionUsage::ANY_TIME) return false;
    if (id == PotionId::FOUL_POTION && !foul_potion_usable_out_of_combat(*this)) return false;
    potion_remove_at(potions, potionSlots, potionCount, idx);
    if (id == PotionId::FOUL_POTION && screen == RunScreen::EVENT) {
        event_fake_merchant_foul_potion(*this);
        return true;
    }
    switch (id) {
        case PotionId::BLOOD_POTION:
            hp = std::min(maxHp, hp + maxHp * 20 / 100);
            break;
        case PotionId::AMBERGRIS:
            hp = std::min(maxHp, hp + maxHp / 2);
            break;
        case PotionId::FRUIT_JUICE:
            maxHp += 5;
            hp += 5;
            break;
        case PotionId::ENTROPIC_BREW:
            // EntropicBrew.cs: fill open slots with CreateRandomPotionOutOfCombat
            // rolls from CombatPotionGeneration; TryToProcure failure (Sozu)
            // breaks instead of spinning forever.
            while (potionCount < potionSlots) {
                const PotionId next = random_potion_out_of_combat(runRng[RNG_COMBAT_POTION_GENERATION],
                                                                  nativeProgress.revealedEpochs);
                if (next == PotionId::INVALID) break;
                const int before = potionCount;
                add_potion(next);
                if (potionCount == before) break;
            }
            break;
        case PotionId::FOUL_POTION:
            run_gain_gold(*this, 100);
            break;
        default:
            break;
    }
    return true;
}

void RunContext::sync_stolen_cards() {
    while (stolenSyncCount < battle.theftCount && stolenSyncCount < MAX_PILE) {
        const int slot = stolenSyncCount++;
        for (int i = 0; i < deckCount; ++i) {
            if (deck[i].uid != battle.theftUids[slot]) continue;
            stolenOriginals[slot] = deck[i];
            stolenOriginalPresent[slot] = true;
            for (int j = i + 1; j < deckCount; ++j) deck[j - 1] = deck[j];
            --deckCount;
            break;
        }
    }
}

bool RunContext::step_combat(const Action &action) {
    if (screen != RunScreen::COMBAT) return false;
    sync_stolen_cards();
    if (battle.outcome != Outcome::UNDECIDED) {
        finish_combat();
        return true;
    }
    if (!battle.step(action)) return false;
    sync_stolen_cards();
    if (battle.outcome != Outcome::UNDECIDED) finish_combat();
    return true;
}

bool RunContext::step(const RunAction &action) {
    ActionRewardGuard rewardGuard(*this);
    if (cardGrid.kind && action.type != RunActionType::USE_POTION &&
        action.type != RunActionType::DISCARD_POTION) {
        if (action.type == RunActionType::SELECT_GRID_CARD) return select_card_grid(*this, action.index);
        if (action.type == RunActionType::CONFIRM_GRID_CARDS) return confirm_card_grid(*this);
        if (action.type == RunActionType::CANCEL_GRID_PREVIEW) return cancel_card_grid_preview(*this);
        if (action.type == RunActionType::CANCEL_GRID_SELECTION && cardGrid.service && cardGrid.service != 5 && !cardGrid.preview) { cardGrid=RunCardGrid{};return true; }
        return false;
    }
    switch (action.type) {
        case RunActionType::REROLL_CARD_REWARD:
            return reroll_card_reward();
        case RunActionType::OPEN_CARD_REMOVAL_REWARD:
            if (screen != RunScreen::REWARDS || action.index < 0 || action.index >= pendingCardRemovals) return false;
            {
            int eligible = 0;
            for (int i = 0; i < deckCount; ++i) eligible += card_eligible_for_deck_choice(deck[i], 6);
            // Manual confirmation applies even to a sole removable card.
            // An empty list returns without consuming the native reward.
            if (!eligible) return true;
            cardGrid = RunCardGrid{}; cardGrid.kind = 6; cardGrid.count = deckCount;
            cardGrid.minSelect = cardGrid.maxSelect = 1; cardGrid.service = 3;
            return true;
            }
        case RunActionType::TAKE_SPECIAL_CARD_REWARD:
            if (screen != RunScreen::REWARDS || action.index < 0 || action.index >= MAX_SPECIAL_CARD_REWARDS ||
                !specialRewardPending[action.index]) return false;
            if (!add_card_to_deck(specialRewardCards[action.index])) return false;
            specialRewardPending[action.index] = false;
            return true;
        case RunActionType::MOVE:
            if (screen != RunScreen::MAP) return false;
            if (action.index < 0) return false;
            {
                const auto nodes = available_map_nodes();
                bool ok = false;
                for (const int n : nodes) ok = ok || n == action.index;
                if (!ok) return false;
            }
            enter_map_point(action.index);
            return true;
        case RunActionType::TAKE_CARD: {
            if (screen != RunScreen::CARD_REWARD) return false;
            if (action.index < 0 || action.index >= offeredCount) return false;
            if (!acquire_card(*this, offered[action.index])) return false;
            if (rewardReturnToRewards) {
                finish_card_reward(*this);
                return true;
            }
            if (rewardIsBoss) {
                rewardIsBoss = false;
                if (act + 1 < MAX_ACTS) {
                    start_act(act + 1);
                } else {
                    won = true;
                    screen = RunScreen::RUN_OVER;
                }
            } else {
                finish_room();
            }
            return true;
        }
        case RunActionType::SKIP_CARD:
        case RunActionType::SACRIFICE_CARD_REWARD:
            if (screen != RunScreen::CARD_REWARD) return false;
            if (action.type == RunActionType::SACRIFICE_CARD_REWARD) {
                if (!run_has_relic(*this, RelicId::PAELS_WING) ||
                    ((paelsWingSkips + 1) % 2 == 0 && relicCount >= MAX_RELICS)) return false;
                ++paelsWingSkips;
                if (paelsWingSkips % 2 == 0) add_relic(roll_shared_relic(*this, playerRng[PRNG_REWARDS]));
            }
            if (rewardReturnToRewards) {
                if(action.type==RunActionType::SKIP_CARD) {
                    // Native skipping only closes this offer; its reward row
                    // remains available, with the same cards, until Proceed.
                    activeCardReward=-1;rewardReturnToRewards=false;screen=RunScreen::REWARDS;
                } else finish_card_reward(*this);
                return true;
            }
            if (rewardIsBoss) {
                rewardIsBoss = false;
                if (act + 1 < MAX_ACTS) {
                    start_act(act + 1);
                } else {
                    won = true;
                    screen = RunScreen::RUN_OVER;
                }
            } else {
                finish_room();
            }
            return true;
        case RunActionType::CRYSTAL_SPHERE_SMALL:
        case RunActionType::CRYSTAL_SPHERE_BIG:
            return crystal_sphere_click(*this, action.type == RunActionType::CRYSTAL_SPHERE_BIG, action.index);
        case RunActionType::REST_KINDLE:
            if(screen!=RunScreen::REST || (restUsedOptions&64) || !run_has_relic(*this,RelicId::PUMPKIN_CANDLE))return false;
            for(int i=0;i<relicCount;++i)if(run_relic_active_at(*this,i) && relics[i]==static_cast<int>(RelicId::PUMPKIN_CANDLE))relicAux[i]+=5;
            complete_rest_option(6);return true;
        case RunActionType::REST_PROCEED:
            if(screen!=RunScreen::REST || !restUsedOptions) return false;
            finish_room(); return true;
        case RunActionType::REST_HATCH:
            if (screen!=RunScreen::REST || (restUsedOptions & 32) || !relic_persistent_hatch(*this)) return false;
            complete_rest_option(5); return true;
        case RunActionType::REST_HEAL: {
            if (screen != RunScreen::REST || (restUsedOptions & 1)) return false;
            int heal = maxHp * 3 / 10;
            if (run_has_relic(*this, RelicId::REGAL_PILLOW)) heal += 15;
            hp = std::min(maxHp, hp + heal);
            if (run_has_relic(*this, RelicId::STONE_HUMIDIFIER)) {
                maxHp += 5;
                hp += 5;
            }
            queue_rest_site_rewards();
            complete_rest_option(0);
            return true;
        }
        case RunActionType::REST_COOK: {
            // CookRestSiteOption: remove exactly 2 removable cards (cancelable,
            // manual confirmation), then gain 5 max HP. Cancelling keeps the option.
            if (screen != RunScreen::REST || (restUsedOptions & 128) || action.index != 0 ||
                !run_has_relic(*this, RelicId::MEAT_CLEAVER)) return false;
            int removable = 0;
            for (int i = 0; i < deckCount; ++i) removable += card_can_transform_from_deck(deck[i]);
            if (removable < 2) return false;
            cardGrid = RunCardGrid{}; cardGrid.kind = 6; cardGrid.count = deckCount;
            cardGrid.minSelect = cardGrid.maxSelect = 2; cardGrid.service = 4;
            return true;
        }
        case RunActionType::REST_UPGRADE: {
            if (screen != RunScreen::REST || (restUsedOptions & 2) || action.index != 0) return false;
            int eligible=0;for(int i=0;i<deckCount;++i)eligible+=card_upgradable(deck[i]);
            if(!eligible) return false;
            cardGrid=RunCardGrid{};cardGrid.kind=9;cardGrid.count=deckCount;
            cardGrid.minSelect=cardGrid.maxSelect=1;cardGrid.service=1;return true;
        }
        case RunActionType::REST_CLONE: {
            if (screen != RunScreen::REST || (restUsedOptions & 16) || !run_has_relic(*this, RelicId::PAELS_GROWTH)) return false;
            Card originals[MAX_DECK];
            int count = 0;
            for (int i = 0; i < deckCount; ++i)
                if (deck[i].enchantment == EnchantmentId::CLONE) originals[count++] = deck[i];
            const int copies = run_has_relic(*this, RelicId::BING_BONG) ? 2 : 1;
            if (count * copies > MAX_DECK - deckCount) return false;
            for (int i = 0; i < count; ++i) {
                originals[i].uid = allocate_card_uid();
                if (!add_card_to_deck(originals[i])) return false;
            }
            complete_rest_option(4);
            return true;
        }
        case RunActionType::REST_DIG: {
            if (screen != RunScreen::REST || (restUsedOptions & 4)) return false;
            if (!run_has_relic(*this, RelicId::SHOVEL)) return false;
            add_relic(roll_shared_relic(*this, playerRng[PRNG_REWARDS]));
            complete_rest_option(2);
            return true;
        }
        case RunActionType::REST_LIFT: {
            if (screen != RunScreen::REST || (restUsedOptions & 8) || !run_has_relic(*this,RelicId::GIRYA)) return false;
            for (int i = 0; i < relicCount; ++i) {
                if (relics[i] == static_cast<int>(RelicId::GIRYA)) {
                    if (relicAux[i] >= 3) return false;
                    ++relicAux[i];
                }
            }
            complete_rest_option(3);
            return true;
        }
        case RunActionType::BUY_CARD: {
            if (screen != RunScreen::SHOP) return false;
            if (action.index < 0 || action.index >= shopCount) return false;
            if (shopSold[action.index] || gold < shopPrices[action.index]) return false;
            if (deckCount > MAX_DECK - (run_has_relic(*this, RelicId::BING_BONG) ? 2 : 1)) return false;
            if (!acquire_card(*this, shopCards[action.index])) return false;
            gold -= shopPrices[action.index];
            mawBankPurchased = true;
            shopSold[action.index] = true;
            if (run_has_relic(*this, RelicId::THE_COURIER)) {
                refill_shop_card(*this, action.index);
            }
            return true;
        }
        case RunActionType::BUY_RELIC: {
            if (screen != RunScreen::SHOP) return false;
            if (action.index < 0 || action.index >= shopRelicCount) return false;
            if (shopRelicSold[action.index] || gold < shopRelicPrices[action.index]) return false;
            const RelicId acquired =
                static_cast<RelicId>(shopRelics[action.index]);
            if (!can_obtain_relic(*this, acquired)) return false;
            gold -= shopRelicPrices[action.index];
            mawBankPurchased = true;
            if (!add_relic(acquired)) return false;
            shopRelicSold[action.index] = true;
            apply_new_shop_discount(*this, acquired);
            for (int i = 0; i < shopCount; ++i)
                if (!shopSold[i]) merchant_card_hooks(*this, shopCards[i], true);
            if (run_has_relic(*this, RelicId::THE_COURIER)) {
                refill_shop_relic(*this, action.index);
            }
            return true;
        }
        case RunActionType::BUY_POTION: {
            if (screen != RunScreen::SHOP) return false;
            if (action.index < 0 || action.index >= shopPotionCount) return false;
            if (shopPotionSold[action.index] || gold < shopPotionPrices[action.index]) return false;
            if (potionCount >= potionSlots) return false;
            if (run_has_relic(*this, RelicId::SOZU)) return false;
            gold -= shopPotionPrices[action.index];
            mawBankPurchased = true;
            add_potion(static_cast<PotionId>(shopPotions[action.index]));
            shopPotionSold[action.index] = true;
            if (run_has_relic(*this, RelicId::THE_COURIER)) {
                refill_shop_potion(*this, action.index);
            }
            return true;
        }
        case RunActionType::REMOVE_CARD: {
            if (screen != RunScreen::SHOP || removalUsed || gold < removalPrice || action.index != 0) return false;
            int eligible=0;for(int i=0;i<deckCount;++i)eligible+=card_can_transform_from_deck(deck[i]);
            if(!eligible) return false;
            cardGrid=RunCardGrid{};cardGrid.kind=6;cardGrid.count=deckCount;
            cardGrid.minSelect=cardGrid.maxSelect=1;cardGrid.service=2;return true;
        }
        case RunActionType::LEAVE_SHOP:
            if (screen != RunScreen::SHOP) return false;
            finish_room();
            return true;
        case RunActionType::EVENT_CHOICE:
            if (screen != RunScreen::EVENT) return false;
            return event_choose(*this, action.index);
        case RunActionType::EVENT_SELECT_CARD:
            return event_select_card(*this, action.index);
        case RunActionType::COLLECT:
            if (screen != RunScreen::TREASURE || treasureStage != 0 || action.index != 0) return false;
            roll_treasure();
            return true;
        case RunActionType::TAKE_TREASURE_RELIC:
            if (screen != RunScreen::TREASURE || treasureStage != 1 || action.index != 0 ||
                treasureRelic <= 0 || !can_obtain_relic(*this, static_cast<RelicId>(treasureRelic))) return false;
            treasureStage = 2;
            return add_relic(static_cast<RelicId>(treasureRelic));
        case RunActionType::LEAVE_TREASURE:
            if (screen != RunScreen::TREASURE || treasureStage == 0 || action.index != 0) return false;
            treasureStage = 2;
            finish_room();
            return true;
        case RunActionType::USE_POTION:
            if (screen == RunScreen::COMBAT || screen == RunScreen::RUN_OVER) return false;
            return use_potion_out_of_combat(action.index);
        case RunActionType::TAKE_GOLD_REWARD: {
            if (screen != RunScreen::REWARDS || action.index < 0 || action.index >= 2 + MAX_EXTRA_GOLD_REWARDS)
                return false;
            int &amount = action.index == 0 ? pendingGoldReward : action.index == 1 ? pendingRecoveredGold
                                                                                    : extraGoldRewards[action.index - 2];
            if (amount <= 0) return false;
            run_gain_gold(*this, amount);
            amount = 0;
            return true;
        }
        case RunActionType::TAKE_POTION_REWARD:
            if (screen != RunScreen::REWARDS || action.index < 0 || action.index >= pendingPotionCount ||
                pendingPotions[action.index] == 0) return false;
            if (run_has_relic(*this, RelicId::SOZU)) {
                pendingPotions[action.index] = 0;
                pendingPotionReward = pendingPotions[0];
                return true;
            }
            if (potionCount >= potionSlots) return false;
            add_potion(static_cast<PotionId>(pendingPotions[action.index]));
            pendingPotions[action.index] = 0;
            pendingPotionReward = pendingPotions[0];
            return true;
        case RunActionType::TAKE_RELIC_REWARD: {
            if (screen != RunScreen::REWARDS || action.index < 0 || action.index >= pendingRelicCount ||
                pendingRelicClaimed[action.index]) return false;
            const RelicId id = static_cast<RelicId>(pendingRelics[action.index]);
            if (!can_obtain_relic(*this, id, 1)) return false;
            const bool bonesClaim = neowsBonesStage == 1;
            pendingRelicClaimed[action.index] = true;
            if (!add_relic(id,pendingRelicWax[action.index])) { pendingRelicClaimed[action.index] = false; return false; }
            if (bonesClaim) {
                if (action.index >= 2 || neowsBonesRelics[action.index] != static_cast<int>(id))
                    throw std::logic_error("NeowsBones reward identity changed");
                neowsBonesClaimed[action.index] = true;
                if (deferredCustomRewards) {
                    // Await the obtained relic's own reward set before returning
                    // to the two mandatory outer rewards.
                    neowsBonesStage = 2;
                    pendingRelicCount = 0;
                }
            }
            return true;
        }
        case RunActionType::OPEN_CARD_REWARD:
            if (screen != RunScreen::REWARDS || action.index < 0 || action.index >= MAX_CARD_REWARDS ||
                !rewardCardPending[action.index]) return false;
            activeCardReward = action.index;
            offeredCount = rewardCardCounts[action.index];
            for (int i = 0; i < offeredCount; ++i) offered[i] = rewardCards[action.index][i];
            rewardReturnToRewards = true;
            screen = RunScreen::CARD_REWARD;
            return true;
        case RunActionType::DISCARD_POTION:
            if (screen == RunScreen::COMBAT || screen == RunScreen::RUN_OVER ||
                hp <= 0 || !event_can_remove_potions(*this)) return false;
            return potion_remove_at(potions, potionSlots, potionCount, action.index);
        case RunActionType::TAKE_STOLEN_CARD_REWARD:
        case RunActionType::SKIP_STOLEN_CARD_REWARD:
            if (screen != RunScreen::REWARDS || action.index < 0 || action.index >= stolenSyncCount ||
                !stolenRewardPending[action.index]) return false;
            if (action.type == RunActionType::TAKE_STOLEN_CARD_REWARD &&
                !add_card_to_deck(stolenOriginals[action.index])) return false;
            stolenRewardPending[action.index] = false;
            return true;
        case RunActionType::LEAVE_REWARDS:
            if (screen != RunScreen::REWARDS) return false;
            if (neowsBonesStage == 1) return false;
            if (neowsBonesStage == 2) {
                restore_neows_bones_rewards(*this);
                return true;
            }
            {
            const RunScreen resume = rewardResumeScreen;
            pendingGoldReward = pendingRecoveredGold = pendingPotionReward = 0;
            for (int &g : extraGoldRewards) g = 0;
            pendingRelicCount = 0;
            pendingCardReward = rewardReturnToRewards = false;
            for (bool &pending : stolenRewardPending) pending = false;
            clear_custom_rewards(*this);
            resume_pending_relic_obtains();
            if (cardGrid.kind || deferredCustomRewards) { screen=resume; return true; }
            if (pendingReturnToEvent) {
                pendingReturnToEvent = false;
                event_resume_after_combat(*this);
            } else if (resume != RunScreen::MAP) {
                screen = resume;
                if (resume == RunScreen::EVENT) event_resume_after_rewards(*this);
                if (resume == RunScreen::SHOP) resume_lords_parasol();   // a relic's reward screen closed
            } else if (rewardIsBoss) {
                rewardIsBoss = false;
                if (act + 1 < MAX_ACTS) start_act(act + 1);
                else { won = true; screen = RunScreen::RUN_OVER; }
            } else {
                finish_room();
            }
            return true;
            }
    }
    return false;
}

namespace {

// Reject extreme externally supplied scalar values before they can overflow
// arithmetic or cause unbounded loops. This is a snapshot input limit, not a
// change to combat rules; values outside it cannot be restored.
constexpr int SNAPSHOT_VALUE_LIMIT = 10000000;
bool snapshot_nonnegative(int value) {
    return value >= 0 && value <= SNAPSHOT_VALUE_LIMIT;
}
bool snapshot_signed(int value) {
    return value >= -SNAPSHOT_VALUE_LIMIT && value <= SNAPSHOT_VALUE_LIMIT;
}

// A snapshot is a raw in-build object image. Inspect bool representations as
// bytes before reading them: a hostile input may contain values other than
// the two representations produced by this build.
bool snapshot_bool(const bool &value) {
    static_assert(sizeof(bool) == 1, "snapshot validation assumes one-byte bool");
    unsigned char byte = 0;
    std::memcpy(&byte, &value, sizeof(byte));
    return byte <= 1;
}

bool snapshot_card(const Card &card, bool active) {
    if (!snapshot_bool(card.hexed)) return false;
    if (card.hexed && (card.bound || card.galvanized || card.tainted)) return false;
    if(card.momentumExtraDamage<0 || card.momentumExtraDamage>SNAPSHOT_VALUE_LIMIT ||
       (card.enchantment!=EnchantmentId::MOMENTUM && card.momentumExtraDamage!=0))return false;
    if (active && (card.uid == 0 || card.uid == 65535 || !card_native_available(card.id))) return false;
    const int id = static_cast<int>(card.id);
    if (id < (active ? 1 : 0) || id >= static_cast<int>(CardId::COUNT) ||
        static_cast<int>(card.enchantment) > static_cast<int>(ENCHANTMENT_LAST) ||
        !snapshot_bool(card.enchantmentDisabled) ||
        !std::isfinite(card.bonusDamage) ||
        card.bonusDamage < -SNAPSHOT_VALUE_LIMIT || card.bonusDamage > SNAPSHOT_VALUE_LIMIT) return false;
    if (card.enchantment == EnchantmentId::NONE) {
        if (card.enchantmentAmount != 0 || card.enchantmentDisabled) return false;
    } else {
        if (card.enchantmentAmount <= 0) return false;
        if (active && (card.enchantment == EnchantmentId::SPIRAL ||
                       card.enchantment == EnchantmentId::NIMBLE ||
                       card.enchantment == EnchantmentId::SLITHER ||
                       card.enchantment == EnchantmentId::CORRUPTED ||
                       card.enchantment == EnchantmentId::SHARP ||
                       card.enchantment == EnchantmentId::IMBUED ||
                       card.enchantment == EnchantmentId::ADROIT ||
                       card.enchantment == EnchantmentId::MOMENTUM ||
                       card.enchantment == EnchantmentId::ROYALLY_APPROVED ||
                       card.enchantment == EnchantmentId::GOOPY ||
                       card.enchantment == EnchantmentId::INSTINCT)) {
            Card clear = card; clear.enchantment = EnchantmentId::NONE;
            if (!card_can_enchant(clear, card.enchantment)) return false;
        }
        if (active && (!card_is_playable(card) || card_type(card) == CardType::CURSE ||
                       card_type(card) == CardType::STATUS ||
                       (card.enchantment == EnchantmentId::VIGOROUS && !card_is_attack(card))))
            return false;
    }
    return
           (!active || (card.id != CardId::GUILTY && card.id != CardId::DOWSING) ||
            card.guiltyCombatsSeen < 5) &&
           card.tinkerType <= 3 && card.tinkerRider <= 9 &&
           (card.id == CardId::MAD_SCIENCE || (!card.tinkerType && !card.tinkerRider)) &&
           snapshot_bool(card.upgraded) && snapshot_bool(card.freeCombat) &&
           snapshot_bool(card.costThisTurn) && snapshot_bool(card.etherealThisCombat) &&
           snapshot_bool(card.retainThisCombat);
}

template <std::size_t N>
bool snapshot_cards(const Card (&cards)[N], int count) {
    if (count < 0 || count > static_cast<int>(N)) return false;
    for (std::size_t i = 0; i < N; ++i)
        if (!snapshot_card(cards[i], static_cast<int>(i) < count)) return false;
    return true;
}

template <std::size_t N>
bool snapshot_bools(const bool (&values)[N]) {
    for (const bool &value : values)
        if (!snapshot_bool(value)) return false;
    return true;
}

template <std::size_t N>
bool snapshot_ids(const int (&values)[N], int count, int limit) {
    if (count < 0 || count > static_cast<int>(N)) return false;
    for (int i = 0; i < count; ++i)
        if (values[i] <= 0 || values[i] >= limit) return false;
    return true;
}

bool snapshot_relic_bag(const RelicBagState &bag, bool shared) {
    bool seen[static_cast<int>(RelicId::COUNT)]{};
    for (int slot = 0; slot < RELIC_BAG_SLOTS; ++slot) {
        if (bag.counts[slot] < 0 || bag.counts[slot] > RELIC_BAG_CAPACITY) return false;
        for (int i = 0; i < bag.counts[slot]; ++i) {
            const int index = bag.entries[slot][i];
            if (index <= 0 || index >= static_cast<int>(RelicId::COUNT) || seen[index]) return false;
            const RelicId id = static_cast<RelicId>(index);
            if (relic_raw_rarity(id) != slot + 1 || !native_relic_pool_contains(id, shared)) return false;
            seen[index] = true;
        }
    }
    return true;
}

// Step-2 character, play-frame and turn-flow state: counts must stay inside
// their fixed arrays so a malformed blob cannot index out of bounds.
bool snapshot_character_state(const BattleContext &b) {
    auto count = [](int n, int cap) { return n >= 0 && n <= cap; };
    const int pool = static_cast<int>(b.characterPool);
    if (pool > static_cast<int>(CardPool::QUEST)) return false;
    if (b.turnFlow.stage < TURN_FLOW_IDLE || b.turnFlow.stage > TURN_FLOW_FINISH_START || b.turnFlow.relicCursor < 0 || b.turnFlow.relicCursor > b.relicCount ||
        !count(b.suspendedPlayCount, MAX_PLAY_DEPTH) ||
        !count(b.autoPlayQueueCount, MAX_PILE) || !snapshot_nonnegative(b.pendingDrawRemainder) ||
        !snapshot_bool(b.runningPlayLoop) || b.runningPlayLoop) return false;
    // VakuuCardSelector is pushed only inside the synchronous Whispering Earring sequence.
    if (!snapshot_bool(b.vakuuSelecting) || b.vakuuSelecting) return false;
    for (int i = 0; i < MAX_PILE; ++i)
        if (b.autoPlayQueue[i].xOverride < -1 || b.autoPlayQueue[i].xOverride > 999 ||
            (i >= b.autoPlayQueueCount && b.autoPlayQueue[i].xOverride != -1)) return false;
    if(b.manualCardsPlayedThisTurn<0 || b.manualCardsPlayedThisTurn>b.cardsPlayedThisTurn ||
       b.turnFlow.paelsEyeExhaustCount<0 || b.turnFlow.paelsEyeExhaustCount>MAX_HAND ||
       b.turnFlow.paelsEyeExhaustIndex<0 || b.turnFlow.paelsEyeExhaustIndex>b.turnFlow.paelsEyeExhaustCount ||
       !snapshot_bool(b.turnFlow.paelsEyeExtraTurn)||!snapshot_bool(b.turnFlow.extraTurn))return false;
    for(int i=0;i<b.turnFlow.paelsEyeExhaustCount;++i) {
        if(b.turnFlow.paelsEyeExhaustUids[i]<=0 || b.turnFlow.paelsEyeExhaustUids[i]>=65535)return false;
        for(int j=0;j<i;++j)if(b.turnFlow.paelsEyeExhaustUids[j]==b.turnFlow.paelsEyeExhaustUids[i])return false;
    }
    if(b.confirmedExhaustCount<0 || b.confirmedExhaustCount>MAX_PLAY_DEPTH ||
       !snapshot_bool(b.runningConfirmedExhaust) || b.runningConfirmedExhaust)return false;
    for(int i=0;i<b.confirmedExhaustCount;++i) {
        const auto &frame=b.confirmedExhaustChoices[i];
        if(frame.count<0 || frame.count>MAX_HAND || frame.index<0 || frame.index>frame.count ||
           frame.ownerDepth<-1 || frame.ownerDepth>b.suspendedPlayCount ||
           !snapshot_bool(frame.hasSource) || !snapshot_bool(frame.sourceExhaust) ||
           !snapshot_card(frame.sourceCard,frame.hasSource) || !snapshot_signed(frame.payload))return false;
        for(int j=0;j<frame.count;++j) {
            if(frame.uids[j]<=0 || frame.uids[j]>=65535)return false;
            for(int k=0;k<j;++k)if(frame.uids[k]==frame.uids[j])return false;
        }
    }
    const DefectState &d = b.defect;
    if (!count(d.orbCount, MAX_ORBS) || !count(d.orbCapacity, MAX_ORBS) ||
        !count(d.powerOrderCount, 32) || !count(d.geneticCount, 160) || d.drawDepth != 0) return false;
    for (const OrbState &orb : d.orbs)
        if (static_cast<int>(orb.id) > static_cast<int>(OrbId::GLASS)) return false;
    const NecrobinderState &n = b.necro;
    if (!snapshot_bool(n.ostyPresent) || !snapshot_bool(n.doomAppliedThisTurn) ||
        !snapshot_bool(n.dealingOstyDamage) || !snapshot_bool(n.generatingSoulbound) ||
        !snapshot_nonnegative(n.ostyHp) || !snapshot_nonnegative(n.ostyMaxHp) || n.ostyHp > n.ostyMaxHp ||
        !count(n.cacophonyCount, 160) || !count(n.finishedUidCount, 160) || !count(n.scytheCount, 160))
        return false;
    const RegentState &r = b.regent;
    if (!snapshot_nonnegative(r.stars) || !snapshot_bool(r.paleBlueActivated) ||
        !snapshot_bool(r.endTurnRequested) || !count(r.monologueCount, 160) || !count(r.orbitCount, 160))
        return false;
    const SilentState &si = b.silent;
    if (!count(si.nightmareCount, 160) || !count(si.turnStartSelectedCount, 10)) return false;
    const ActivePlay &a = b.activePlay;
    if (!count(a.silent.selectedCount, 10) || !count(a.defect.drawnCount, 160) ||
        !count(a.regent.monologueCount, 160) || !count(a.regent.selectedCount, 10)) return false;
    return true;
}

bool snapshot_battle(const BattleContext &b) {
    if (!snapshot_nonnegative(b.tenderCardsPlayedThisTurn) ||
        !snapshot_nonnegative(b.slothCardsPlayedThisTurn)) return false;
    if (b.pending.selectedCount < 0 || b.pending.selectedCount > MAX_HAND ||
        b.pending.selectedCount > b.pending.remaining ||
        (b.pending.selectedCount && b.pending.pile != ChoicePile::HAND) ||
        b.queuedPotionActionCount < 0 || b.queuedPotionActionCount > MAX_POTIONS) return false;
    for (int i = 0; i < b.pending.selectedCount; ++i) {
        bool offered = false;
        for (int j = 0; j < b.pending.count && j < MAX_PILE; ++j)
            offered |= b.pending.cards[j].uid == b.pending.selectedUids[i];
        if (!offered) return false;
        for (int j = 0; j < i; ++j)
            if (b.pending.selectedUids[j] == b.pending.selectedUids[i]) return false;
    }
    for (int i = 0; i < b.queuedPotionActionCount; ++i) {
        const Action &a = b.queuedPotionActions[i];
        if ((a.type != ActionType::USE_POTION && a.type != ActionType::DISCARD_POTION) ||
            a.hand >= b.potionSlots || a.hand >= MAX_POTIONS || !b.potions[a.hand] ||
            a.target >= MAX_MONSTERS) return false;
        for (int j = 0; j < i; ++j) if (b.queuedPotionActions[j].hand == a.hand) return false;
    }
    for (auto word : b.uidReservations) if (word != 0) return false;
    if (!snapshot_bool(b.player.surroundedFacingRight) ||
        !snapshot_bool(b.player.infernoBeforeCrimsonMantle) ||
        !snapshot_bool(b.player.tookUnblockedDamageThisTurn) ||
        !snapshot_bool(b.player.tookUnblockedAttackDamageThisCombat) ||
        !snapshot_bool(b.nextPlayIsDupe) || !snapshot_bool(b.vitalSparkTriggeredThisEnemyTurn) ||
        !snapshot_bool(b.lavaLampTookQualifyingDamage) || !snapshot_bool(b.battlewornRanOutOfTime) ||
        !snapshot_bool(b.fatGremlinEscaped) || !snapshot_bool(b.mercGoldStolen) ||
        b.goopyCount < 0 || b.goopyCount > MAX_PILE ||
        b.escapedMonsterCount > MAX_MONSTERS * 8 ||
        !snapshot_bool(b.gainedBlockFromCardThisTurn) ||
        !snapshot_nonnegative(b.blockGainEntriesThisTurn) || b.blockGainEntriesThisPlay < 0 ||
        b.blockGainEntriesThisPlay > b.blockGainEntriesThisTurn ||
        !snapshot_bool(b.playedAttackOrSkillThisTurn) || !snapshot_bool(b.jugglingTriggeredThisTurn) ||
        !snapshot_bool(b.returnToHand) || !snapshot_bool(b.reboundPending) ||
        !snapshot_bool(b.skillsLocked) || !snapshot_bool(b.inMonsterTurn) || !snapshot_bool(b.furCoatActive) || !snapshot_bool(b.toastyMittensPending) ||
        !snapshot_bool(b.boundCardPlayed) ||
        b.suspendedTurnK < -1 || b.suspendedTurnK > MAX_MONSTERS ||
        b.suspendedOrderN < 0 || b.suspendedOrderN > MAX_MONSTERS || b.boundAfflictedThisTurn < 0 ||
        !snapshot_bool(b.resolvingCard) || !snapshot_bool(b.weakSkipTick) ||
        !snapshot_bool(b.frailSkipTick) || !snapshot_bool(b.vulnerableSkipTick) ||
        !snapshot_bool(b.hasLastPlayed) || !snapshot_bools(b.panachePrimed) ||
        !snapshot_bools(b.theftReturned) ||
        !snapshot_bool(b.pending.optional) ||
        !snapshot_bool(b.pending.hasSource) || !snapshot_bool(b.pending.sourceExhaust) ||
        !snapshot_bool(b.activePlay.active) || !snapshot_bool(b.activePlay.autoPlay) ||
        !snapshot_bool(b.activePlay.forceExhaust) || !snapshot_bool(b.activePlay.dupe) ||
        !snapshot_bool(b.activePlay.resultsToDraw) || !snapshot_bool(b.activePlay.awaitingAfter) ||
        !snapshot_bool(b.activePlay.swiftAwaitingDraw))
        return false;
    if (!b.rng.valid_snapshot_state() || !b.shuffleRng.valid_snapshot_state() ||
        !b.cardGenerationRng.valid_snapshot_state() || !b.potionRng.valid_snapshot_state() ||
        !b.cardSelectionRng.valid_snapshot_state() || !b.energyCostRng.valid_snapshot_state() ||
        !b.targetRng.valid_snapshot_state() || !b.monsterAiRng.valid_snapshot_state() ||
        !b.nicheRng.valid_snapshot_state() || !b.orbRng.valid_snapshot_state()) return false;
    if (b.monsterCount < 0 || b.monsterCount > MAX_MONSTERS ||
        // Physical belt slots keep holes (potion_slots.h); count is occupancy.
        !potion_slots_valid(b.potions, b.potionSlots, b.potionCount) ||
        !snapshot_ids(b.relics, b.relicCount, static_cast<int>(RelicId::COUNT)) ||
        !snapshot_cards(b.hand, b.handCount) || !snapshot_cards(b.draw, b.drawCount) ||
        !snapshot_cards(b.discard, b.discardCount) || !snapshot_cards(b.exhaust, b.exhaustCount) ||
        !snapshot_cards(b.playPile, b.playCount) ||
        !snapshot_cards(b.returnNextTurn, b.returnNextTurnCount) ||
        !snapshot_cards(b.theftCards, b.theftCount) ||
        !snapshot_cards(b.pending.cards, b.pending.count) ||
        !snapshot_card(b.pending.sourceCard, b.pending.hasSource) ||
        !snapshot_card(b.activePlay.card, b.activePlay.active) ||
        !snapshot_card(b.lastPlayedCard, b.hasLastPlayed)) return false;
    for(int i=0;i<b.relicCount;++i) {
        if(!snapshot_signed(b.relicAux[i]) || !snapshot_signed(b.relicAux2[i]))return false;
        if(b.relics[i]==static_cast<int>(RelicId::UNSETTLING_LAMP)) {
            if(b.relicAux[i]<-1 || b.relicAux[i]>=65535 ||
               (b.relicAux[i]==0 ? b.relicAux2[i]!=0 :
                b.relicAux2[i]<1 || b.relicAux2[i]>static_cast<int>(PowerId::COUNT)))return false;
        }
    }
    if (b.originalDeckCount < 0 || b.originalDeckCount > MAX_PILE ||
        b.theftCount < 0 || b.theftCount > MAX_PILE) return false;
    for (int i = 0; i < b.theftCount; ++i)
        if (b.theftOwners[i] < -1 || b.theftOwners[i] >= MAX_MONSTERS ||
            b.theftCards[i].uid != b.theftUids[i]) return false;
    if (!snapshot_nonnegative(b.player.maxHp) || !snapshot_nonnegative(b.player.hp) ||
        b.player.hp > b.player.maxHp || !snapshot_nonnegative(b.gold) ||
        !snapshot_nonnegative(b.recoveredStolenGold) || !snapshot_nonnegative(b.player.block) ||
        !snapshot_nonnegative(b.player.energy) || !snapshot_nonnegative(b.player.energyPerTurn) ||
        !snapshot_nonnegative(b.player.drawPerTurn) || !snapshot_signed(b.player.strength) ||
        !snapshot_signed(b.player.dexterity) || !snapshot_signed(b.player.tempStrength) ||
        !snapshot_signed(b.player.tempDexterity) || !snapshot_nonnegative(b.player.vulnerable) ||
        !snapshot_nonnegative(b.player.weak) || !snapshot_nonnegative(b.player.frail) ||
        !snapshot_nonnegative(b.player.crimsonMantleSelfDamage) ||
        !snapshot_nonnegative(b.player.infernoSelfDamage) ||
        b.turn < 0 || b.turn > 200 || b.combatRound < 0 || b.combatRound > b.turn ||
        b.ascension < 0 || b.ascension > 10 ||
        !snapshot_nonnegative(b.cardsPlayedThisTurn) || !snapshot_nonnegative(b.hpLostThisTurn) ||
        !snapshot_nonnegative(b.cardsPlayedThisCombat) || b.cardsFinishedThisCombat < 0 ||
        b.cardsFinishedThisCombat > b.cardsPlayedThisCombat ||
        b.knownTopCount < 0 || b.knownTopCount > b.drawCount ||
        b.playedThisTurnCount < 0 || b.playedThisTurnCount > MAX_PILE ||
        b.playedLastTurnCount < 0 || b.playedLastTurnCount > MAX_PILE ||
        b.bombCount < 0 || b.bombCount > BattleContext::MAX_BOMBS ||
        b.automationCount < 0 || b.automationCount > BattleContext::MAX_AUTOMATION ||
        b.toricCount < 0 || b.toricCount > MAX_PILE ||
        b.rollingCount < 0 || b.rollingCount > MAX_PILE ||
        b.panacheCount < 0 || b.panacheCount > MAX_PILE ||
        b.pendingDrawRemainder < 0 || b.pendingDrawRemainder > MAX_PILE ||
        b.pending.remaining < 0 || b.pending.remaining > MAX_PILE ||
        ((b.pending.op == ChoiceOp::DUPLICATE || b.pending.op == ChoiceOp::DISCARD_ANY) &&
         (b.pending.payload < 0 || b.pending.payload > MAX_PILE)) ||
        static_cast<int>(b.pending.op) > static_cast<int>(ChoiceOp::GAMBLING_CHIP) ||
        static_cast<int>(b.pending.pile) > static_cast<int>(ChoicePile::OFFER) ||
        static_cast<int>(b.outcome) > static_cast<int>(Outcome::TRUNCATED) ||
        static_cast<int>(b.encounter) >= static_cast<int>(Encounter::COUNT)) return false;
    if(b.pending.selectedCount<0 || b.pending.selectedCount>MAX_HAND ||
       b.pending.selectedCount>b.pending.count || b.pending.selectedCount>b.pending.remaining ||
       (b.pending.selectedCount && b.pending.pile!=ChoicePile::HAND))return false;
    for(int i=0;i<b.pending.selectedCount;++i) {
        bool found=false;for(int j=0;j<b.pending.count;++j)found|=b.pending.cards[j].uid==b.pending.selectedUids[i];
        if(!found)return false;
        for(int j=0;j<i;++j)if(b.pending.selectedUids[j]==b.pending.selectedUids[i])return false;
    }
    for (int power : b.player.power) if (!snapshot_signed(power)) return false;
    if (b.activePlay.active && (b.activePlay.target < 0 || b.activePlay.target >= MAX_MONSTERS ||
        b.activePlay.playCount < 1 || b.activePlay.playCount > 4096 ||
        b.activePlay.nextPlay < 0 || b.activePlay.nextPlay > b.activePlay.playCount)) return false;
    for (int i = 0; i < b.toricCount; ++i)
        if (b.toricBlock[i] < 0 || b.toricTurns[i] < 0) return false;
    for (int i = 0; i < b.rollingCount; ++i)
        if (b.rollingDamage[i] < 0) return false;
    for (int i = 0; i < b.panacheCount; ++i)
        if (b.panacheDamage[i] < 0 || b.panacheLeft[i] < 0 || b.panacheLeft[i] > 5) return false;
    for (int i = 0; i < MAX_MONSTERS; ++i) {
        const Monster &m = b.monsters[i];
        if (m.id == MonsterId::AEONGLASS && m.alive &&
            m.power[static_cast<int>(PowerId::WITHERING_PRESENCE)] > 0 &&
            (m.aux[2] < 1 || m.aux[2] > 6)) return false;
        if (m.id == MonsterId::LOUSE_PROGENITOR && m.aux[0] != 0) {
            if (b.suspendedPlayCount < 0 || b.suspendedPlayCount > MAX_PLAY_DEPTH) return false;
            const auto uid = static_cast<std::uint16_t>(m.aux[0]);
            bool owner = b.activePlay.active && b.activePlay.card.uid == uid;
            for (int j = 0; j < b.suspendedPlayCount; ++j)
                owner |= b.suspendedPlays[j].play.active && b.suspendedPlays[j].play.card.uid == uid;
            if (!owner || m.power[static_cast<int>(PowerId::CURL_UP)] <= 0) return false;
        }
        if (!snapshot_bool(m.alive) || !snapshot_bool(m.offBalance) ||
            !snapshot_bool(m.combatEndBlocker) || !snapshot_bool(m.reviving) ||
            !snapshot_bool(m.stunned) || !snapshot_bool(m.nemesisIntangible) ||
            !snapshot_bool(m.skittishTriggeredThisTurn) ||
            static_cast<int>(m.id) >= static_cast<int>(MonsterId::COUNT) || m.stateLogN > 8 ||
            m.grappleCount < 0 || m.grappleCount > MAX_PILE || !snapshot_nonnegative(m.stolenGold) ||
            !snapshot_nonnegative(m.steamEruptionDamage) || !snapshot_nonnegative(m.block))
            return false;
        for (int j = 0; j < m.grappleCount; ++j)
            if (m.grappleAmounts[j] < 0) return false;
        if (i < b.monsterCount && (m.id == MonsterId::INVALID || m.slot >= MAX_MONSTERS ||
            m.maxHp < 0 || m.hp < 0 || m.hp > m.maxHp)) return false;
        if (i < b.monsterCount) {
            const MonsterDef &def = monster_def(m.id);
            // Waterfall Giant's death phase intentionally uses this exact
            // sentinel as max/current HP in the reference implementation.
            const bool waterfallSentinel = m.id == MonsterId::WATERFALL_GIANT &&
                                           m.maxHp == 999999999 && m.hp <= m.maxHp;
            if (m.move >= def.stateCount ||
                (!waterfallSentinel && (!snapshot_nonnegative(m.maxHp) || !snapshot_nonnegative(m.hp))) ||
                !snapshot_signed(m.strength)) return false;
            for (int power : m.power) if (!snapshot_signed(power)) return false;
            for (int j = 0; j < m.stateLogN; ++j)
                if (m.stateLog[j] >= def.stateCount) return false;
        }
    }
    return snapshot_character_state(b);
}

bool snapshot_run(const RunContext &r) {
    // Bits 0-7: heal, smith, dig, lift, clone, hatch, kindle, cook (all eight may be set).
    if (r.treasureStage > 2 || r.treasureRelic < -1 ||
        r.treasureRelic >= static_cast<int>(RelicId::COUNT) ||
        !snapshot_nonnegative(r.treasureRoomsEntered)) return false;
    if (!snapshot_bool(r.won) || !snapshot_bool(r.truncated) || !snapshot_bools(r.sharedAncientInAct) ||
        !snapshot_bool(r.inBattle) || !snapshot_bool(r.combatIsElite) ||
        !snapshot_bool(r.combatIsBoss) || !snapshot_bool(r.rewardIsBoss) ||
        !snapshot_bools(r.pendingRelicClaimed) || !snapshot_bools(r.neowsBonesClaimed) ||
        !snapshot_bool(r.pendingCardReward) ||
        !snapshot_bools(r.rewardCardPending) || !snapshot_bools(r.rewardCardCanReroll) ||
        !snapshot_bools(r.specialRewardPending) || !snapshot_bool(r.deferredCustomRewards) ||
        !snapshot_bools(r.stolenOriginalPresent) || !snapshot_bools(r.stolenRewardPending) ||
        !snapshot_bools(r.cardGrid.selected) || !snapshot_bool(r.cardGrid.preview) ||
        !snapshot_bool(r.processingAction) ||
        !snapshot_bool(r.rewardReturnToRewards) || !snapshot_bool(r.pendingReturnToEvent) ||
        !snapshot_bool(r.lavaRockTriggered) ||
        !snapshot_bools(r.shopSold) || !snapshot_bools(r.shopRelicSold) ||
        !snapshot_bools(r.shopPotionSold) || !snapshot_bool(r.removalUsed) ||
        !snapshot_bool(r.eventCombat) || !snapshot_bool(r.teaSetPending) ||
        !snapshot_bool(r.nextCombatUpgradeHand) || !snapshot_bool(r.mawBankPurchased) ||
        !snapshot_bool(r.treasureSkipped) || !snapshot_bool(r.relicBagsInitialized)) return false;
    const auto &progress = r.nativeProgress;
    if (!snapshot_bool(progress.applyDiscoveryOrder) || !snapshot_bool(progress.neowUnlocked) ||
        !snapshot_bool(progress.orobasUnlocked) || !snapshot_bool(progress.darvUnlocked) ||
        !snapshot_bool(progress.underdocksUnlocked) || !snapshot_bool(progress.underdocksDiscovered) ||
        !snapshot_bool(progress.aeonglassSeen) || !snapshot_bool(progress.event1EpochRevealed) ||
        !snapshot_bool(progress.event2EpochRevealed) || !snapshot_bool(progress.event3EpochRevealed) ||
        progress.numberOfRuns < 0 || r.unknownMapPointsVisited < 0 || r.unknownMapPointsVisited > 1000 ||
        (r.actTypes[0] != ActType::OVERGROWTH && r.actTypes[0] != ActType::UNDERDOCKS) ||
        r.actTypes[1] != ActType::HIVE || r.actTypes[2] != ActType::GLORY ||
        (r.actTypes[0] == ActType::UNDERDOCKS && !progress.underdocksUnlocked) ||
        r.goldenPathAct < -1 || r.goldenPathAct > r.act) return false;
    if (r.ascension < 0 || r.ascension > 10 || r.act < 0 || r.act >= MAX_ACTS ||
        !snapshot_nonnegative(r.maxHp) || !snapshot_nonnegative(r.hp) || r.hp > r.maxHp ||
        !snapshot_nonnegative(r.gold) || r.floor < 0 ||
        r.floor > 1000 || r.cardShopRemovalsUsed < 0 || r.cardShopRemovalsUsed > MAX_DECK ||
        !snapshot_nonnegative(r.removalPrice) || !snapshot_nonnegative(r.removalBasePrice) ||
        !snapshot_nonnegative(r.cardsAdded) || !snapshot_nonnegative(r.combatsFought) ||
        !snapshot_nonnegative(r.elitesFought) || !snapshot_nonnegative(r.bossesFought) ||
        !snapshot_nonnegative(r.nextCombatEnergy) || r.nextCombatDazed < 0 || r.nextCombatDazed > MAX_PILE ||
        r.actFloor < 0 || r.actFloor > MAP_MAX_ROWS ||
        static_cast<int>(r.screen) > static_cast<int>(RunScreen::REWARDS) ||
        !snapshot_nonnegative(r.pendingGoldReward) || !snapshot_nonnegative(r.pendingRecoveredGold) ||
        !crystal_sphere_snapshot_valid(r) ||
        r.pendingPotionReward < 0 || r.pendingPotionReward >= static_cast<int>(PotionId::COUNT) ||
        r.pendingPotionCount < 0 || r.pendingPotionCount > MAX_REWARD_POTIONS ||
        r.stolenSyncCount < 0 || r.stolenSyncCount > MAX_PILE ||
        r.activeCardReward < -1 || r.activeCardReward >= MAX_CARD_REWARDS ||
        !snapshot_nonnegative(r.pendingCardRemovals) ||
        r.eventLastOption < -1 || r.eventLastOption >= MAX_EVENT_CHOICES ||
        r.eventLastChoicePage < -1 || r.eventLastChoicePage > 127 ||
        r.eventLastChoiceCount < 0 || r.eventLastChoiceCount > MAX_EVENT_CHOICES ||
        r.eventLastRelic < 0 || r.eventLastRelic >= static_cast<int>(RelicId::COUNT) ||
        static_cast<int>(r.rewardResumeScreen) > static_cast<int>(RunScreen::REWARDS) ||
        r.processingAction || r.deferredCustomRewards ||
        !snapshot_ids(r.pendingRelics, r.pendingRelicCount, static_cast<int>(RelicId::COUNT)) ||
        !snapshot_cards(r.deck, r.deckCount) || !snapshot_cards(r.offered, r.offeredCount) ||
        !snapshot_cards(r.shopCards, r.shopCount) ||
        !snapshot_ids(r.shopRelics, r.shopRelicCount, static_cast<int>(RelicId::COUNT)) ||
        !snapshot_ids(r.shopPotions, r.shopPotionCount, static_cast<int>(PotionId::COUNT)) ||
        !potion_slots_valid(r.potions, r.potionSlots, r.potionCount) ||
        !snapshot_ids(r.relics, r.relicCount, static_cast<int>(RelicId::COUNT)) ||
        r.paelsToothCount<0 || r.paelsToothCount>5 ||
        !snapshot_cards(r.paelsToothCards,r.paelsToothCount) ||
        !snapshot_ids(r.pendingRelicObtains,r.pendingRelicObtainCount,static_cast<int>(RelicId::COUNT)) ||
        r.relicCount+r.pendingRelicObtainCount>MAX_RELICS ||
        !r.relicBagsInitialized || !snapshot_relic_bag(r.playerRelicBag, false) ||
        !snapshot_relic_bag(r.sharedRelicBag, true) ||
        r.normalBagN < 0 || r.normalBagN > 32 || r.normalBagPos < 0 || r.normalBagPos > 1000000 ||
        r.eliteBagN < 0 || r.eliteBagN > 16 || r.eliteBagPos < 0 || r.eliteBagPos > 1000000 ||
        r.eventBagN < 0 || r.eventBagN > 64 || r.eventBagPos < 0 || r.eventBagPos > 1000000 ||
        r.eventId < -1 || r.eventId >= event_count() || r.eventPage < 0 ||
        r.eventCardSelection > 15 ||
        (r.eventCardSelection && r.screen != RunScreen::EVENT &&
         !(r.screen == RunScreen::REWARDS && r.rewardResumeScreen == RunScreen::EVENT)) ||
        r.ancientId < -1 || r.ancientId >= event_count() ||
        (r.ancientId == -1 && (r.act != 0 || progress.neowUnlocked)) ||
        r.lastPointType < 0 || r.lastPointType > static_cast<int>(MapPointType::ANCIENT) ||
        r.eventChoiceCount < 0 || r.eventChoiceCount > MAX_EVENT_CHOICES ||
        r.bossEncounter < -1 || r.bossEncounter >= static_cast<int>(Encounter::COUNT) ||
        r.secondBossEncounter < -1 || r.secondBossEncounter >= static_cast<int>(Encounter::COUNT)) return false;
    if (r.neowsBonesStage > 2) return false;
    if (r.neowsBonesStage) {
        if (!run_has_relic(r, RelicId::NEOWS_BONES) ||
            !snapshot_ids(r.neowsBonesRelics, 2, static_cast<int>(RelicId::COUNT)) ||
            r.neowsBonesRelics[0] == r.neowsBonesRelics[1]) return false;
        if (r.neowsBonesStage == 1) {
            if (r.pendingRelicCount != 2) return false;
            for (int i = 0; i < 2; ++i)
                if (r.pendingRelics[i] != r.neowsBonesRelics[i] ||
                    r.pendingRelicClaimed[i] != r.neowsBonesClaimed[i]) return false;
        }
    } else if (r.neowsBonesRelics[0] || r.neowsBonesRelics[1] ||
               r.neowsBonesClaimed[0] || r.neowsBonesClaimed[1]) return false;
    for (int i = 0; i < r.normalBagN; ++i)
        if (r.normalBag[i] == 0 || r.normalBag[i] >= static_cast<int>(Encounter::COUNT)) return false;
    for (int i = 0; i < MAX_REWARD_POTIONS; ++i)
        if (r.pendingPotions[i] < 0 || r.pendingPotions[i] >= static_cast<int>(PotionId::COUNT)) return false;
    for (int i = 0; i < r.deckCount; ++i)
        for (int j = 0; j < i; ++j) if (r.deck[i].uid == r.deck[j].uid) return false;
    if(r.paelsToothCount && !run_has_relic(r,RelicId::PAELS_TOOTH))return false;
    for(int i=0;i<5;++i) {
        if(i>=r.paelsToothCount) {if(r.paelsToothCards[i].id!=CardId::INVALID)return false;continue;}
        if(!card_eligible_for_deck_choice(r.paelsToothCards[i],10))return false;
        for(int j=0;j<r.deckCount;++j)if(r.deck[j].uid==r.paelsToothCards[i].uid)return false;
        for(int j=0;j<i;++j)if(r.paelsToothCards[j].uid==r.paelsToothCards[i].uid)return false;
    }
    if(r.pendingRelicObtainCount && !r.cardGrid.kind)return false;
    for(int i=0;i<MAX_RELICS;++i) {
        if(i>=r.pendingRelicObtainCount) {if(r.pendingRelicObtains[i])return false;continue;}
        const auto id=static_cast<RelicId>(r.pendingRelicObtains[i]);
        if(!relic_implemented(id))return false;
        if(id!=RelicId::CIRCLET) {
            if(run_has_relic(r,id))return false;
            for(int j=0;j<i;++j)if(r.pendingRelicObtains[j]==r.pendingRelicObtains[i])return false;
        }
    }
    for (int i = 0; i < MAX_PILE; ++i) {
        if (!snapshot_card(r.stolenOriginals[i], r.stolenOriginalPresent[i]) ||
            (i >= r.stolenSyncCount && (r.stolenOriginalPresent[i] || r.stolenRewardPending[i])) ||
            (r.stolenRewardPending[i] && !r.stolenOriginalPresent[i]) ||
            (r.stolenOriginalPresent[i] && r.stolenOriginals[i].uid != r.battle.theftUids[i])) return false;
    }
    if (r.pendingPotionReward != (r.pendingPotionCount ? r.pendingPotions[0] : 0)) return false;
    bool cardPending = false;
    for (int i = 0; i < MAX_CARD_REWARDS; ++i) {
        const auto &recipe = r.rewardCardRecipes[i];
        if (recipe.kind > 9 || static_cast<int>(recipe.pool) > static_cast<int>(CardPool::QUEST) ||
            static_cast<int>(recipe.rarity) > static_cast<int>(Rarity::SPECIAL) ||
            recipe.typeFilter < -1 || recipe.typeFilter > static_cast<int>(CardType::POWER) ||
            !snapshot_bool(recipe.noPoolModifications) || !snapshot_bool(recipe.upgradeAll) ||
            !snapshot_bool(recipe.upgradeRoll)) return false;
        if (!snapshot_cards(r.rewardCards[i], r.rewardCardCounts[i]) ||
            (r.rewardCardPending[i] && !r.rewardCardCounts[i])) return false;
        cardPending |= r.rewardCardPending[i];
    }
    for (int i = 0; i < MAX_SPECIAL_CARD_REWARDS; ++i)
        if (!snapshot_card(r.specialRewardCards[i], r.specialRewardPending[i])) return false;
    if (cardPending != r.pendingCardReward ||
        (r.rewardReturnToRewards != (r.activeCardReward >= 0)) ||
        (r.activeCardReward >= 0 && !r.rewardCardPending[r.activeCardReward])) return false;
    for (int i = 0; i < r.eliteBagN; ++i)
        if (r.eliteBag[i] == 0 || r.eliteBag[i] >= static_cast<int>(Encounter::COUNT)) return false;
    for (int i = 0; i < r.eventBagN; ++i)
        if (r.eventBag[i] >= event_count()) return false;
    for (int i = 0; i < r.shopCount; ++i)
        if (!snapshot_nonnegative(r.shopPrices[i]) || !snapshot_nonnegative(r.shopBasePrices[i])) return false;
    for (int i = 0; i < r.shopRelicCount; ++i)
        if (!snapshot_nonnegative(r.shopRelicPrices[i]) || !snapshot_nonnegative(r.shopRelicBasePrices[i])) return false;
    for (int i = 0; i < r.shopPotionCount; ++i)
        if (!snapshot_nonnegative(r.shopPotionPrices[i]) || !snapshot_nonnegative(r.shopPotionBasePrices[i])) return false;
    for (int value : r.eventData) if (!snapshot_nonnegative(value)) return false;
    for (int i = r.deckCount; i < MAX_DECK; ++i)
        if ((r.eventDeckMask[i / 64] >> (i % 64)) & 1u) return false;
    if ((r.eventDeckMask[0] || r.eventDeckMask[1]) && r.eventId < 0) return false;
    for (int i = 0; i < r.relicCount; ++i) if (!snapshot_signed(r.relicAux[i])) return false;
    for (int i = 0; i < MAX_EVENT_CHOICES; ++i)
        if (r.eventRelics[i] < 0 || r.eventRelics[i] >= static_cast<int>(RelicId::COUNT)) return false;
    for (const Rng &rng : r.runRng) if (!rng.valid_snapshot_state()) return false;
    for (const Rng &rng : r.playerRng) if (!rng.valid_snapshot_state()) return false;
    if (!r.eventRng.valid_snapshot_state()) return false;
    if (!std::isfinite(r.cardRarityOdds) || !std::isfinite(r.potionRewardOdds) ||
        !std::isfinite(r.unknownMonsterOdds) || !std::isfinite(r.unknownEliteOdds) ||
        !std::isfinite(r.unknownTreasureOdds) || !std::isfinite(r.unknownShopOdds)) return false;
    const ActMap &map = r.map;
    if (map.rooms < 0 || map.rooms >= MAP_MAX_ROWS || map.mapLength < 0 ||
        map.mapLength >= MAP_MAX_ROWS || map.pointCount > MAP_MAX_POINTS ||
        map.startIdx < 0 || map.startIdx >= map.pointCount ||
        map.bossIdx < 0 || map.bossIdx >= map.pointCount ||
        map.secondBossIdx < -1 || map.secondBossIdx >= map.pointCount ||
        r.curRow < -1 || r.curRow >= MAP_MAX_ROWS || r.curCol < -1 || r.curCol >= MAP_WIDTH ||
        ((r.curRow == -1) != (r.curCol == -1))) return false;
    // The battle copies the run's unlock state at combat start.
    if (r.inBattle && (r.battle.revealedEpochs != r.nativeProgress.revealedEpochs ||
                       r.battle.unlockedCharacterMask != r.nativeProgress.unlockedCharacterMask)) return false;
    if (r.spoilsQuestRow < -1 || r.spoilsQuestRow >= MAP_MAX_ROWS || r.spoilsQuestCol < -1 ||
        r.spoilsQuestCol >= MAP_WIDTH || ((r.spoilsQuestRow == -1) != (r.spoilsQuestCol == -1)))
        return false;
    if (r.furCoatAct < -1 || r.furCoatAct >= MAX_ACTS || r.furCoatCount > 8 || r.furCoatCombats != 0) return false;
    if (!snapshot_bool(r.parasolRemovalPending) || (r.parasolRemovalPending && r.screen != RunScreen::SHOP)) return false;
    if (r.parasolRelicCursor < -1 || r.parasolRelicCursor > r.shopRelicCount) return false;
    for (int i = 0; i < 8; ++i)
        if (r.furCoatRow[i] < 0 || r.furCoatRow[i] >= MAP_MAX_ROWS || r.furCoatCol[i] < 0 || r.furCoatCol[i] >= MAP_WIDTH ||
            (i >= r.furCoatCount && (r.furCoatRow[i] || r.furCoatCol[i]))) return false;
    if (map.secondBossIdx >= 0) {
        if (r.ascension < 10 || r.act != MAX_ACTS - 1 || map.mapLength + 1 >= MAP_MAX_ROWS ||
            r.secondBossEncounter <= 0 || r.secondBossEncounter == r.bossEncounter ||
            map.at(map.mapLength + 1, MAP_WIDTH / 2) != map.secondBossIdx) return false;
        const MapNode &first = map.nodes[map.bossIdx];
        const MapNode &second = map.nodes[map.secondBossIdx];
        if (first.childCount != 1 || first.children[0] != map.secondBossIdx ||
            second.parentCount != 1 || second.parents[0] != map.bossIdx ||
            second.type != static_cast<int>(MapPointType::BOSS)) return false;
    } else if (r.secondBossEncounter != -1 && r.goldenPathAct != r.act) return false;
    if (r.goldenPathAct == r.act) {
        ActMap golden;
        generate_golden_path_map(golden);
        if (map.rooms != golden.rooms || map.mapLength != golden.mapLength ||
            map.pointCount != golden.pointCount || map.secondBossIdx != -1) return false;
        for (int row = 0; row < MAP_MAX_ROWS; ++row) {
            const int index = map.at(row, MAP_WIDTH / 2);
            if (index < 0 || index >= map.pointCount) return false;
            const auto &actual = map.nodes[index];
            const auto &expected = golden.nodes[golden.at(row, MAP_WIDTH / 2)];
            const bool noNeowStart = row == 0 && r.act == 0 && !progress.neowUnlocked;
            if (actual.type != (noNeowStart ? static_cast<int>(MapPointType::MONSTER) : expected.type) ||
                actual.childCount != expected.childCount || actual.parentCount != expected.parentCount)
                return false;
            if (row > 0 && actual.parents[0] != map.at(row - 1, MAP_WIDTH / 2)) return false;
            if (row < 17 && actual.children[0] != map.at(row + 1, MAP_WIDTH / 2)) return false;
            for (int col = 0; col < MAP_WIDTH; ++col)
                if (col != MAP_WIDTH / 2 && map.at(row, col) != -1) return false;
        }
        if (map.at(0, MAP_WIDTH / 2) != map.startIdx || map.at(17, MAP_WIDTH / 2) != map.bossIdx)
            return false;
    }
    for (int row = 0; row < MAP_MAX_ROWS; ++row)
        for (int col = 0; col < MAP_WIDTH; ++col)
            if (map.index[row][col] < -1 || map.index[row][col] >= map.pointCount) return false;
    for (int i = 0; i < map.pointCount; ++i) {
        const MapNode &node = map.nodes[i];
        if (node.type < 0 || node.type > static_cast<int>(MapPointType::ANCIENT) ||
            node.childCount > MAP_MAX_EDGES || node.parentCount > MAP_MAX_EDGES) return false;
        for (int j = 0; j < node.childCount; ++j) if (node.children[j] >= map.pointCount) return false;
        for (int j = 0; j < node.parentCount; ++j) if (node.parents[j] >= map.pointCount) return false;
    }
    if ((r.screen == RunScreen::COMBAT) != r.inBattle ||
        (r.screen == RunScreen::EVENT && r.eventId < 0) ||
        !event_card_selection_valid(r) || !card_grid_valid(r) ||
        ((r.cardGrid.kind < 3 || r.cardGrid.kind == 5) && r.cardGrid.kind &&
         !snapshot_cards(r.cardGrid.cards, r.cardGrid.count)) ||
        (r.rewardReturnToRewards && r.screen != RunScreen::CARD_REWARD) ||
        (r.truncated && (r.screen != RunScreen::RUN_OVER || r.won))) return false;
    return snapshot_battle(r.battle);
}

}  // namespace

std::string RunContext::serialize() const {
    // In-build snapshot: POD layout behind a magic/version/size header.
    struct Header {
        std::uint32_t magic;
        std::uint16_t version;
        std::uint16_t reserved;
        std::uint32_t size;
    } header{0x53545332u, 20u, 0u, static_cast<std::uint32_t>(sizeof(RunContext))};
    std::string out(sizeof(Header), '\0');
    std::memcpy(&out[0], &header, sizeof(Header));
    const char *bytes = reinterpret_cast<const char *>(this);
    out.append(bytes, sizeof(RunContext));
    return out;
}

bool RunContext::restore(const std::string &blob, RunContext &out) {
    if (blob.size() < 12) return false;
    std::uint32_t magic = 0;
    std::uint16_t version = 0;
    std::uint32_t size = 0;
    std::memcpy(&magic, blob.data(), 4);
    std::memcpy(&version, blob.data() + 4, 2);
    std::memcpy(&size, blob.data() + 8, 4);
    if (magic != 0x53545332u || version != 20u) return false;   // v20: relic arrays hold 64 (v19: per-enemy play state holds all 6 enemy slots (v18: Unmovable BlockGainedEntry counters (v17: Fur Coat marked coordinates (v16: Goopy DeckVersion growth, three ancient enchantments, Cook (v15: escaped-creature gold state)
    if (size != sizeof(RunContext) || blob.size() != 12 + sizeof(RunContext)) return false;
    // Validate a temporary object and do not mutate the destination on error.
    RunContext candidate;
    std::memcpy(&candidate, blob.data() + 12, sizeof(RunContext));
    if (!snapshot_run(candidate)) return false;
    std::memcpy(&out, &candidate, sizeof(RunContext));
    return true;
}

std::uint64_t RunContext::state_hash() const {
    const std::string blob = serialize();
    std::uint64_t h = 1469598103934665603ull;
    for (const unsigned char c : blob) {
        h ^= c;
        h *= 1099511628211ull;
    }
    return h;
}

double RunContext::terminal_reward() const {
    if (screen != RunScreen::RUN_OVER) return 0.0;
    if (truncated) return 0.0;
    if (won) return 1.0;
    // Partial credit for progress on death (keeps the signal dense).
    return -1.0 + 0.5 * (static_cast<double>(act) * 100 + actFloor) / 340.0;
}

}  // namespace sts2
