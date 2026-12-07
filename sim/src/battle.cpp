#include "sts2/potion_slots.h"
#include "sts2/regent.h"
#include "sts2/silent.h"
#include "sts2/defect.h"
#include "sts2/necrobinder.h"
#include "sts2/battle.h"
#include "sts2/card_candidates.h"
#include "sts2/exact.h"
#include "sts2/monsters.h"
#include "sts2/effects.h"
#include "sts2/relics.h"
#include "sts2/relic_persistent.h"

#include <algorithm>
#include <cstring>
#include <cstdio>
#include <stdexcept>
#include <tuple>

namespace sts2 {
#include "sts2/cards_generated.inc"
}

namespace sts2 {

void BattleContext::clear_card_uid_reservations() {
    std::memset(uidReservations, 0, sizeof(uidReservations));
}

std::uint16_t BattleContext::allocate_card_uid() {
    // Suspended outer play frames and queued auto-plays still own their card
    // entities; a nested play must never reuse those identities.
    auto in_flight = [this](std::uint16_t uid) {
        for (int i = 0; i < suspendedPlayCount; ++i)
            if (suspendedPlays[i].play.active && suspendedPlays[i].play.card.uid == uid) return true;
        for (int i = 0; i < autoPlayQueueCount; ++i)
            if (autoPlayQueue[i].card.uid == uid) return true;
        for(int i=0;i<confirmedExhaustCount;++i)
            if(confirmedExhaustChoices[i].hasSource && confirmedExhaustChoices[i].sourceCard.uid==uid)return true;
        return false;
    };
    auto used = [this, &in_flight](std::uint16_t uid) {
        if (uidReservations[uid / 64] & (std::uint64_t{1} << (uid % 64))) return true;
        for (int i = 0; i < originalDeckCount; ++i) if (originalDeckUids[i] == uid) return true;
        for (int i = 0; i < theftCount; ++i) if (theftUids[i] == uid) return true;
        for (int i = 0; i < playedThisTurnCount; ++i) if (playedThisTurn[i] == uid) return true;
        for (int i = 0; i < playedLastTurnCount; ++i) if (playedLastTurn[i] == uid) return true;
        if (hasLastPlayed && lastPlayedCard.uid == uid) return true;
        auto in = [uid](const Card *cards, int count) {
            for (int i = 0; i < count; ++i) if (cards[i].uid == uid) return true;
            return false;
        };
        return in(hand, handCount) || in(draw, drawCount) || in(discard, discardCount) ||
               in(exhaust, exhaustCount) || in(playPile, playCount) ||
               in(returnNextTurn, returnNextTurnCount) || in(pending.cards, pending.count) ||
               (pending.hasSource && pending.sourceCard.uid == uid) ||
               (activePlay.active && activePlay.card.uid == uid) || in_flight(uid);
    };
    unsigned candidate = nextUid;
    if (candidate == 0 || candidate == 65535) candidate = 1;
    for (unsigned i = 0; i < 65534; ++i) {
        auto uid = static_cast<std::uint16_t>(candidate);
        candidate = candidate == 65534 ? 1 : candidate + 1;
        if (used(uid)) continue;
        uidReservations[uid / 64] |= std::uint64_t{1} << (uid % 64);
        nextUid = static_cast<std::uint16_t>(candidate);
        return uid;
    }
    return 0;
}

std::uint16_t BattleContext::require_card_uid() {
    const std::uint16_t uid = allocate_card_uid();
    if (uid == 0) throw std::overflow_error("battle card UID space exhausted");
    return uid;
}

static void remove_at(Card *arr, int &count, int idx) {
    for (int i = idx; i < count - 1; ++i) arr[i] = arr[i + 1];
    --count;
}

// Normality: while it is in hand, no more cards can be played once three have
// been played this turn (C# Normality.ShouldPlay).
static bool normality_blocks(const BattleContext &bc) {
    if (bc.cardsPlayedThisTurn < 3) return false;
    for (int i = 0; i < bc.handCount; ++i) {
        if (bc.hand[i].id == CardId::NORMALITY) return true;
    }
    return false;
}

// Character-specific CardModel.IsPlayable conditions (Grand Finale, High Five).
static bool character_playable(const BattleContext &bc, const Card &card) {
    return silent_card_playable(bc, card) && necrobinder_card_playable(bc, card);
}

static bool enthralled_blocks(const BattleContext &bc, const Card &card) {
    if (card.id == CardId::ENTHRALLED) return false;
    for (int i = 0; i < bc.handCount; ++i) {
        if (bc.hand[i].id == CardId::ENTHRALLED) return true;
    }
    return false;
}

void BattleContext::face_surrounded_target(int target) {
    if (player_power(PowerId::SURROUNDED) <= 0 ||
        target < 0 || target >= monsterCount) return;
    const Monster &monster = monsters[target];
    if (monster.power[static_cast<int>(PowerId::BACK_ATTACK_LEFT)] > 0)
        player.surroundedFacingRight = false;
    else if (monster.power[static_cast<int>(PowerId::BACK_ATTACK_RIGHT)] > 0)
        player.surroundedFacingRight = true;
}

int &power_ref(Player &p, PowerId id) {
    switch (id) {
        case PowerId::STRENGTH: return p.strength;
        case PowerId::DEXTERITY: return p.dexterity;
        case PowerId::VULNERABLE: return p.vulnerable;
        case PowerId::WEAK: return p.weak;
        case PowerId::FRAIL: return p.frail;
        default: return p.power[static_cast<int>(id)];
    }
}

int &power_ref(Monster &m, PowerId id) {
    switch (id) {
        case PowerId::STRENGTH: return m.strength;
        case PowerId::VULNERABLE: return m.vulnerable;
        case PowerId::WEAK: return m.weak;
        default: return m.power[static_cast<int>(id)];
    }
}

int BattleContext::player_power(PowerId id) const {
    switch (id) {
        case PowerId::STRENGTH: return player.strength;
        case PowerId::DEXTERITY: return player.dexterity;
        case PowerId::VULNERABLE: return player.vulnerable;
        case PowerId::WEAK: return player.weak;
        case PowerId::FRAIL: return player.frail;
        default: return player.power[static_cast<int>(id)];
    }
}

int BattleContext::monster_power(int idx, PowerId id) const {
    if (idx < 0 || idx >= monsterCount) return 0;
    const Monster &m = monsters[idx];
    switch (id) {
        case PowerId::STRENGTH: return m.strength;
        case PowerId::VULNERABLE: return m.vulnerable;
        case PowerId::WEAK: return m.weak;
        default: return m.power[static_cast<int>(id)];
    }
}

bool BattleContext::can_trigger_fatal(int target) const {
    if (target < 0 || target >= monsterCount || !monsters[target].alive ||
        monsters[target].reviving || monsters[target].power[static_cast<int>(PowerId::MINION)] > 0)
        return false;
    if (monsters[target].power[static_cast<int>(PowerId::REATTACH)] > 0) {
        for (int i = 0; i < monsterCount; ++i) {
            if (i != target && monsters[i].id == MonsterId::DECIMILLIPEDE_SEGMENT &&
                monsters[i].alive && !monsters[i].reviving && monsters[i].hp > 0) return false;
        }
    }
    return true;
}

void BattleContext::gain_gold(int amount) {
    // PlayerCmd.GainGold: Bowler Hat multiplies by 1.25 (one gain, truncated),
    // Ectoplasm zeroes it; Dragon Fruit fires once per gain.
    if (amount <= 0 || relic_has(*this, RelicId::ECTOPLASM)) return;
    const int gained = relic_has(*this, RelicId::BOWLER_HAT) ? amount * 5 / 4 : amount;
    gold += gained;
    combatGold += gained;
    if (relic_has(*this, RelicId::DRAGON_FRUIT)) {
        player.maxHp += 1;
        heal_hp(1);
    }
}

// Powers that count as visible Debuffs for ArtifactPower (a positive amount of
// one of these is intercepted by Artifact, whatever its source).






static bool card_exhausts(const BattleContext &bc, const Card &c) {
    if (card_has(c, CF_EXHAUST)) return true;
    if (bc.player_power(PowerId::CORRUPTION) > 0 && card_is_skill(c)) return true;
    // Power cards leave combat (PileType.None); they are never exhausted and do
    // not trigger exhaust hooks.
    return false;
}

void BattleContext::init(Encounter enc, std::uint64_t seed, const Card *deck, int deckCount,
                         int ascensionLevel, int playerHp, int playerMaxHp,
                         const int *relicIds, int relicN,
                         const int *potionIds, int potionN,
                         int slotCount, int turn1Energy, int energyPerTurn, int runGold,
                         std::uint64_t potionSeed, const int *relicAuxIn,
                         const Rng *runRngs, const bool *relicWaxIn, const bool *relicMeltedIn,
                         std::uint64_t encounterSeed) {
    *this = BattleContext();
    ascension = ascensionLevel;
    rng = Rng(seed);
    shuffleRng = Rng(seed ^ 0x243F6A88u);
    cardGenerationRng = Rng(seed ^ 0x85A308D3u);
    potionRng = Rng(potionSeed != 0 ? potionSeed : seed ^ 0x5F3759DFu);
    cardSelectionRng = Rng(seed ^ 0x13198A2Eu);
    energyCostRng = Rng(seed ^ 0x03707344u);
    targetRng = Rng(seed ^ 0xA4093822u);
    monsterAiRng = Rng(seed ^ 0x299F31D0u);
    nicheRng = Rng(seed ^ 0x082EFA98u);
    orbRng = Rng(seed ^ 0x3C6EF372u);
    if (runRngs != nullptr) {
        // RunRngType order: shuffle=1, card generation=3, potion generation=4,
        // card selection=5, energy costs=6, targets=7, monster AI=8, niche=9,
        // combat orbs=10 (RunRngSet.CombatOrbGeneration: Chaos, Trash to Treasure).
        shuffleRng = runRngs[1];
        cardGenerationRng = runRngs[3];
        potionRng = runRngs[4];
        cardSelectionRng = runRngs[5];
        energyCostRng = runRngs[6];
        targetRng = runRngs[7];
        monsterAiRng = runRngs[8];
        nicheRng = runRngs[9];
        orbRng = runRngs[10];
        rng = monsterAiRng;
    }
    player.maxHp = playerMaxHp > 0 ? playerMaxHp : 80;
    player.hp = playerHp >= 0 ? playerHp : player.maxHp;
    player.energyPerTurn = energyPerTurn;
    player.drawPerTurn = 5;
    this->turn1Energy = turn1Energy;
    gold = runGold;
    potionSlots = std::min(slotCount, MAX_POTIONS);
    // potionIds are physical belt slots (holes are zero); a packed list is a
    // valid prefix. potionCount is occupancy (potion_slots.h).
    for (int i = 0; i < std::min(potionN, potionSlots); ++i) potions[i] = potionIds[i];
    potionCount = potion_occupied_count(potions, potionSlots);
    relicCount = std::min(relicN, MAX_RELICS);
    for (int i = 0; i < relicCount; ++i) {
        relics[i] = relicIds[i];
        relicWax[i] = relicWaxIn && relicWaxIn[i];
        relicMelted[i] = relicMeltedIn && relicMeltedIn[i];
        if (!relicAuxIn && static_cast<RelicId>(relics[i]) == RelicId::BONE_TEA)
            relicAux[i] = 1;
        if (relicAuxIn && relic_aux_persistent(static_cast<RelicId>(relics[i]))) {
            relicAux[i] = relicAuxIn[i];
        }
    }
    for (int i = 0; i < deckCount && i < MAX_PILE; ++i) {
        originalDeckUids[originalDeckCount++] = deck[i].uid;
        draw[drawCount] = deck[i];
        draw[drawCount].enchantmentDisabled = false;
        draw[drawCount++].momentumExtraDamage = 0;
    }
    shuffleRng.shuffle(draw, drawCount);
    // Native draw piles draw index 0; this simulator stores the top at the end.
    std::reverse(draw, draw + drawCount);
    // Native EncounterModel.GenerateMonstersWithSlots uses its own
    // Rng(RunState.Rng.Seed + TotalFloor + hash(Id.Entry)); RunContext passes that
    // seed. Direct BattleContext callers get one derived from the battle seed.
    setup_encounter(*this, enc, encounterSeed != 0 ? encounterSeed : (seed ^ 0x6A09E667F3BCC908ull));
    nextUid = 1000;
    // GalvanicPower / VitalSparkPower.BeforeCombatStart afflict every Power / Skill card
    // already in the player's combat piles.
    for (int i = 0; i < drawCount; ++i) afflict_entering_card(draw[i]);
    defect_init(*this);
    relic_persistent_before_combat(*this);
    necrobinder_before_combat(*this);  // Bound Phylactery / Phylactery Unbound
    relics_combat_start(*this);
    start_player_turn();
    clear_card_uid_reservations();
}

int BattleContext::alive_monster_count() const {
    int n = 0;
    for (int i = 0; i < monsterCount; ++i) n += monsters[i].alive ? 1 : 0;
    return n;
}

int BattleContext::first_alive_monster() const {
    for (int i = 0; i < monsterCount; ++i) if (monsters[i].alive) return i;
    return -1;
}

int BattleContext::random_alive_monster() {
    // Random target among the living enemies, in native list order.
    int order[MAX_MONSTERS];
    const int total = enemy_order(order);
    int alive[MAX_MONSTERS];
    int n = 0;
    for (int k = 0; k < total; ++k)
        if (monsters[order[k]].alive && !monsters[order[k]].reviving) alive[n++] = order[k];
    if (n == 0) return -1;
    return alive[targetRng.next_int(0, n - 1)];
}

// Creature.RemoveAllPowersAfterDeath: the dead player's powers (and the
// counters they carry) are removed; no player power is exempt.
void BattleContext::clear_player_powers_after_death() {
    for (int &power : player.power) power = 0;
    player.strength = player.dexterity = player.tempStrength = player.tempDexterity = 0;
    player.vulnerable = player.weak = player.frail = 0;
    player.crimsonMantleSelfDamage = player.infernoSelfDamage = 0;
    player.toricToughnessBlock = 0;
    automationCount = rollingCount = panacheCount = bombCount = 0;
}

void BattleContext::check_outcome() {
    if (outcome != Outcome::UNDECIDED) return;
    if (player.hp <= 0) {
        outcome = Outcome::PLAYER_LOSS;
        clear_player_powers_after_death();
    }
    else {
        bool can_end = true;
        for (int i = 0; i < monsterCount; ++i) {
            if ((monsters[i].alive && !monsters[i].reviving &&
                 monsters[i].power[static_cast<int>(PowerId::MINION)] <= 0) ||
                monsters[i].combatEndBlocker) {
                can_end = false;
                break;
            }
        }
        if (can_end) outcome = Outcome::PLAYER_VICTORY;
    }
}

Card *BattleContext::find_in_hand(std::uint16_t uid) {
    for (int i = 0; i < handCount; ++i) if (hand[i].uid == uid) return &hand[i];
    return nullptr;
}
Card *BattleContext::find_in_discard(std::uint16_t uid) {
    for (int i = 0; i < discardCount; ++i) if (discard[i].uid == uid) return &discard[i];
    return nullptr;
}
Card *BattleContext::find_in_draw(std::uint16_t uid) {
    for (int i = 0; i < drawCount; ++i) if (draw[i].uid == uid) return &draw[i];
    return nullptr;
}

// ---------------------------------------------------------------- turn flow

void BattleContext::resample_hidden(std::uint32_t seed) {
    Rng shuffle(seed);
    // Preserve the exact order of cards the player already knows are on top
    // (Headbutt, Nostalgia, known status placements); only shuffle the unknown
    // remainder of the draw pile.
    const int hidden = std::max(0, drawCount - knownTopCount);
    // Canonicalize before randomizing: sort by every card field except the UID
    // (card_canonical_less). Otherwise a fixed search seed would map different
    // original hidden permutations to different samples. The old 5-field key
    // let same-name cards with different growth/cost keep their hidden order
    // (NoSL audit 2026-11-10).
    std::sort(draw, draw + hidden, card_canonical_less);
    for (int i = hidden - 1; i > 0; --i) {
        const int j = shuffle.next_int(0, i);
        Card t = draw[i];
        draw[i] = draw[j];
        draw[j] = t;
    }
    std::sort(discard, discard + discardCount, card_canonical_less);
    for (int i = discardCount - 1; i > 0; --i) {
        const int j = shuffle.next_int(0, i);
        Card t = discard[i];
        discard[i] = discard[j];
        discard[j] = t;
    }
    // Every hidden future stream is replaced together.
    rng = Rng(seed ^ 0x9E3779B9u);
    shuffleRng = Rng(seed ^ 0x243F6A88u);
    cardGenerationRng = Rng(seed ^ 0x85A308D3u);
    potionRng = Rng(seed ^ 0x5F3759DFu);
    cardSelectionRng = Rng(seed ^ 0x13198A2Eu);
    energyCostRng = Rng(seed ^ 0x03707344u);
    targetRng = Rng(seed ^ 0xA4093822u);
    monsterAiRng = Rng(seed ^ 0x299F31D0u);
    nicheRng = Rng(seed ^ 0x082EFA98u);
    orbRng = Rng(seed ^ 0x3C6EF372u);
}







// ---------------------------------------------------------------- piles

void BattleContext::shuffle_discard_into_draw(bool force) {
    if (discardCount == 0 && !force) return;
    if (drawCount + discardCount > MAX_PILE)
        throw std::overflow_error("Combined draw/discard pile exceeds simulator capacity");
    // PerfectFit.ModifyShuffleOrder listeners iterate AllPiles order (draw pile
    // from its top, then discard); each moves its card to list index 0, which
    // becomes the top of the draw pile. Record them before the piles merge.
    std::uint16_t perfectFit[MAX_PILE];
    int perfectFitCount = 0;
    for (int i = drawCount - 1; i >= 0; --i)
        if (draw[i].enchantment == EnchantmentId::PERFECT_FIT) perfectFit[perfectFitCount++] = draw[i].uid;
    for (int i = 0; i < discardCount; ++i)
        if (discard[i].enchantment == EnchantmentId::PERFECT_FIT) perfectFit[perfectFitCount++] = discard[i].uid;
    // CardPileCmd.Shuffle: list = discard, then the draw pile (top first). StableShuffle sorts it
    // with .NET List.Sort (CardModel.CompareTo: ModelId.Entry, then upgrade), then Fisher-Yates.
    Card merged[MAX_PILE];
    int order[MAX_PILE];
    const int mergedCount = discardCount + drawCount;
    for (int i = 0; i < discardCount; ++i) merged[i] = discard[i];
    for (int i = 0; i < drawCount; ++i) merged[discardCount + i] = draw[drawCount - 1 - i];
    for (int i = 0; i < mergedCount; ++i) order[i] = i;
    native_sort_card_indices(merged, order, mergedCount);
    for (int i = 0; i < mergedCount; ++i) draw[i] = merged[order[i]];
    drawCount = mergedCount;
    discardCount = 0;
    shuffleRng.shuffle(draw, drawCount);
    std::reverse(draw, draw + drawCount);
    for (int k = 0; k < perfectFitCount; ++k)
        for (int i = 0; i < drawCount; ++i)
            if (draw[i].uid == perfectFit[k]) {
                std::rotate(draw + i, draw + i + 1, draw + drawCount);  // to the top
                break;
            }
    knownTopCount = 0;
    relics_shuffled(*this);
    // StratagemPower.AfterShuffle: the player picks Amount cards from the fresh
    // draw pile (manual selection, not a random single card).
    if (player_power(PowerId::STRATAGEM) > 0 && drawCount > 0) {
        Card dummy{};
        dummy.uid = 0xFFFF;
        start_choice(ChoiceOp::DRAW_TO_HAND, ChoicePile::DRAW,
                     std::min(player_power(PowerId::STRATAGEM), drawCount), false, dummy,
                     false, 0, drawCount);
        if (pending.op != ChoiceOp::NONE) pending.hasSource = false;
    }
}

void BattleContext::afflict_entering_card(Card &c) const {
    if (c.galvanized != 0 || c.tainted != 0 || c.bound || c.hexed) return;   // one affliction per card
    if (player_power(PowerId::HEX) > 0) { c.hexed = true; return; }
    for (int i = 0; i < monsterCount; ++i) {
        if (!monsters[i].alive) continue;
        const int galvanic = monsters[i].power[static_cast<int>(PowerId::GALVANIC)];
        if (galvanic > 0 && card_is_power(c)) { c.galvanized = static_cast<std::int16_t>(galvanic); return; }
        const int spark = monsters[i].power[static_cast<int>(PowerId::VITAL_SPARK)];
        if (spark > 0 && card_is_skill(c)) { c.tainted = static_cast<std::int16_t>(spark); return; }
    }
}

void BattleContext::update_hex_afflictions(bool apply) {
    auto update = [apply](Card &c) {
        if (!apply) c.hexed = false;
        else if (!c.bound && !c.galvanized && !c.tainted) c.hexed = true;
    };
    Card *piles[] = {hand, draw, discard, exhaust, playPile, returnNextTurn};
    const int counts[] = {handCount, drawCount, discardCount, exhaustCount, playCount, returnNextTurnCount};
    for (int p = 0; p < 6; ++p) for (int i = 0; i < counts[p]; ++i) update(piles[p][i]);
    if (activePlay.active) update(activePlay.card);
    for (int i = 0; i < suspendedPlayCount; ++i) if (suspendedPlays[i].play.active) update(suspendedPlays[i].play.card);
    for (int i = 0; i < pending.count; ++i) update(pending.cards[i]);
}

void BattleContext::dampen_apply() {
    Card *piles[] = {hand, draw, discard, exhaust, playPile, returnNextTurn};
    const int counts[] = {handCount, drawCount, discardCount, exhaustCount, playCount, returnNextTurnCount};
    for (int p = 0; p < 6; ++p) for (int i = 0; i < counts[p]; ++i) {
        Card &c = piles[p][i];
        if (!c.upgraded) continue;
        card_apply_downgrade(c);   // CardCmd.Downgrade -> DowngradeInternal
        c.dampened = true;
    }
}

void BattleContext::dampen_remove() {
    player.power[static_cast<int>(PowerId::DAMPEN)] = 0;
    Card *piles[] = {hand, draw, discard, exhaust, playPile, returnNextTurn};
    const int counts[] = {handCount, drawCount, discardCount, exhaustCount, playCount, returnNextTurnCount};
    for (int p = 0; p < 6; ++p) for (int i = 0; i < counts[p]; ++i) {
        Card &c = piles[p][i];
        if (!c.dampened) continue;
        c.dampened = false;
        card_apply_upgrade(c);     // CardCmd.Upgrade (no-op if upgraded again meanwhile)
    }
}

int BattleContext::turn_affliction(const Card &c) const {
    if (c.bound || c.tainted || c.galvanized || c.hexed) return 0;
    // RingingPower.AfterApplied / AfterCardEnteredCombat: every unafflicted card.
    if (player_power(PowerId::RINGING) > 0) return 1;
    // TangledPower: every unafflicted Attack.
    if (player_power(PowerId::TANGLED) > 0 && card_is_attack(c)) return 2;
    // SmoggyPower.AfterCardPlayed: every unafflicted Skill once a Skill was played this turn.
    if (skillsLocked && card_is_skill(c)) return 3;
    return 0;
}

bool BattleContext::hook_blocks_play(const Card &c) const {
    // SlothPower.ShouldPlay: no more than Amount cards per turn.
    if (player_power(PowerId::SLOTH) > 0 && slothCardsPlayedThisTurn >= player_power(PowerId::SLOTH)) return true;
    // ChainsOfBindingPower.ShouldPlay: only one Bound card per turn.
    if (c.bound && boundCardPlayed && player_power(PowerId::CHAINS_OF_BINDING) > 0) return true;
    return false;
}

void BattleContext::draw_cards(int count, bool fromHandDraw) {
    if (!fromHandDraw && player_power(PowerId::NO_DRAW) > 0) return;
    // Fiddle.ShouldDraw: no draws except the hand draw while it is the player's side.
    if (!fromHandDraw && !inMonsterTurn && relic_has(*this, RelicId::FIDDLE)) return;
    // Nesting depth of CardPileCmd.Draw calls; Scrape only uses cards returned
    // by its own draw, not those drawn by AfterCardDrawn hooks inside it.
    struct DepthGuard {
        int &depth;
        explicit DepthGuard(int &d) : depth(d) {++depth;}
        ~DepthGuard() {--depth;}
    } depthGuard(defect.drawDepth);
    for (int i = 0; i < count; ++i) {
        // CardPileCmd.Draw stops when the hand is full; cards must not fall
        // through to the discard pile.
        if (handCount >= MAX_HAND) break;
        if (drawCount == 0) {
            shuffle_discard_into_draw();
            if (drawCount == 0) break;
        }
        // StratagemPower.AfterShuffle opens a selection before the draw
        // continues; resume the remaining draws once it is resolved.
        if (pending.op != ChoiceOp::NONE) {
            pendingDrawRemainder += count - i;
            break;
        }
        if (knownTopCount > 0) --knownTopCount;
        Card c = draw[--drawCount];
        ++cardsDrawnThisTurn;
        // AutomationPower.AfterCardDrawn: each instance counts down its own
        // ten cards, regardless of turn boundaries.
        for (int a = 0; a < automationCount; ++a) {
            if (--automationLeft[a] <= 0) {
                player.energy += automationAmount[a];
                automationLeft[a] = 10;
            }
        }
        if (player_power(PowerId::HELLRAISER) > 0 && card_is_strike(c)) {
            // HellraiserPower.AfterCardDrawnEarly -> CardCmd.AutoPlay.
            auto_play_random(c, false);
            // Hook.AfterCardDrawn still runs for the auto-played card after the Early
            // phase, wherever it now is. ConfusedPower and ChainsOfBindingPower do not
            // check its pile (Slither does: it needs the card in hand).
            if (outcome == Outcome::UNDECIDED) {
                Card *played = nullptr;
                Card *piles[] = {hand, draw, discard, exhaust, playPile};
                const int counts[] = {handCount, drawCount, discardCount, exhaustCount, playCount};
                for (int p = 0; p < 5 && !played; ++p)
                    for (int i = 0; i < counts[p]; ++i)
                        if (piles[p][i].uid == c.uid) { played = &piles[p][i]; break; }
                if (played) {
                    if (player_power(PowerId::CONFUSED) > 0) {
                        const CardDef &d = card_def(played->id);
                        const int canonical = played->upgraded ? d.costUp : d.cost;
                        if (canonical >= 0)
                            card_modify_cost(*played, energyCostRng.next_int(0, 3), true, 0);
                    }
                    if (!inMonsterTurn && player_power(PowerId::CHAINS_OF_BINDING) > 0 &&
                        boundAfflictedThisTurn < player_power(PowerId::CHAINS_OF_BINDING) &&
                        !played->bound && played->galvanized == 0 && played->tainted == 0 && !played->hexed) {
                        played->bound = true;
                        ++boundAfflictedThisTurn;
                    }
                }
            }
            continue;
        }
        // ConfusedPower.AfterCardDrawn (Snecko Eye): every drawn card with a
        // non-X canonical cost gets a random cost for the whole combat.
        if (player_power(PowerId::CONFUSED) > 0) {
            const CardDef &d = card_def(c.id);
            const int canonical = c.upgraded ? d.costUp : d.cost;
            if (canonical >= 0)  // EnergyCost.SetThisCombat(random 0..3)
                card_modify_cost(c, energyCostRng.next_int(0, 3), true, 0);
        }
        add_card_to_hand(c);
        if (c.id == CardId::VOID) {
            player.energy -= card_var(c, VarId::ENERGY);
            if (player.energy < 0) player.energy = 0;
        }
        // ChainsOfBindingPower.AfterCardDrawn: on the player's own side turn, Bound the
        // drawn card unless Amount cards were already Bound this turn. Bound.CanAfflict:
        // a card with another affliction cannot be Bound.
        if (!inMonsterTurn && player_power(PowerId::CHAINS_OF_BINDING) > 0 &&
            boundAfflictedThisTurn < player_power(PowerId::CHAINS_OF_BINDING)) {
            if (Card *inHand = find_in_hand(c.uid)) {
                if (!inHand->bound && inHand->galvanized == 0 && inHand->tainted == 0 && !inHand->hexed) {
                    inHand->bound = true;
                    ++boundAfflictedThisTurn;
                }
            }
        }
        // Hook.AfterCardDrawn: character-specific listeners.
        if (Card *inHand = find_in_hand(c.uid)) {
            silent_card_drawn(*this, *inHand, fromHandDraw);
            defect_after_card_drawn(*this, *inHand);
            necrobinder_card_drawn(*this, *inHand, fromHandDraw);
            regent_card_drawn(*this, *inHand);
        }
        // Slither.AfterCardDrawn (only while still in hand): enchantments
        // iterate after powers, relics, potions and orbs. SetThisCombat(
        // CombatEnergyCosts.NextInt(4)), represented like ConfusedPower above.
        if (Card *slither = find_in_hand(c.uid);
            slither && slither->enchantment == EnchantmentId::SLITHER) {
            card_modify_cost(*slither, energyCostRng.next_int_exclusive(4), true, 0);
        }
    }
}



void BattleContext::move_to_discard(const Card &c) {
    if (discardCount < MAX_PILE) discard[discardCount++] = c;
}

void BattleContext::move_to_exhaust(const Card &c, bool causedByEthereal) {
    if (exhaustCount < MAX_PILE) exhaust[exhaustCount++] = c;
    ++exhaustedThisTurn;
    ++exhaustedThisCombat;
    trigger_exhaust_hooks(c, causedByEthereal);
}

void BattleContext::add_card_to_hand(const Card &c) {
    Card card = c;
    afflict_entering_card(card);
    // Stomp.AfterCardEnteredCombat catches up on this turn's attacks. A Stomp
    // that sat in a pile already took them one by one (its EndOfTurn entry).
    if (card.id == CardId::STOMP && attacksPlayedThisTurn > 0) {
        bool caughtUp = false;
        for (int i = 0; i < card.costModifierCount; ++i)
            caughtUp |= card.costModifiers[i].expiration == 2 && !card.costModifiers[i].absolute;
        if (!caughtUp) card_modify_cost(card, -attacksPlayedThisTurn, false, 2);
    }
    if (handCount < MAX_HAND) hand[handCount++] = card;
    else move_to_discard(card);
}

void BattleContext::add_card_to_discard(const Card &c) {
    Card card = c;
    afflict_entering_card(card);
    move_to_discard(card);
}

void BattleContext::add_card_to_draw_top(const Card &c) {
    if (drawCount < MAX_PILE) {
        Card card = c;
        afflict_entering_card(card);
        draw[drawCount++] = card;
        // Cards placed on top are visible to the player, so hidden-info
        // resampling must not move them.
        if (knownTopCount < drawCount) ++knownTopCount;
    } else {
        add_card_to_discard(c);
    }
}

void BattleContext::add_card_to_draw_random(const Card &c) {
    if (drawCount >= MAX_PILE) {
        add_card_to_discard(c);
        return;
    }
    add_card_to_draw_top(c);
    Card inserted = take_draw_top();
    // CardPileCmd.Add(Random): Rng.Shuffle.NextInt(count + 1) is an index from
    // the top of the pile; C++ stores the top at draw[drawCount - 1].
    const int fromTop = shuffleRng.next_int_exclusive(drawCount + 1);
    const int pos = drawCount - fromTop;
    for (int i = drawCount; i > pos; --i) draw[i] = draw[i - 1];
    draw[pos] = inserted;
    ++drawCount;
    knownTopCount = 0;
}

void BattleContext::remove_draw_at(int idx) {
    if (idx < 0 || idx >= drawCount) return;
    // Known cards are the contiguous top prefix; removing one shrinks it by one.
    if (idx >= drawCount - knownTopCount && knownTopCount > 0) --knownTopCount;
    remove_at(draw, drawCount, idx);
}

Card BattleContext::take_draw_top() {
    if (drawCount == 0) return Card{};
    if (knownTopCount > 0) --knownTopCount;
    return draw[--drawCount];
}

void BattleContext::queue_return_next_turn(const Card &c) {
    for (int i = 0; i < returnNextTurnCount; ++i) {
        if (returnNextTurn[i].uid == c.uid) return;
    }
    if (returnNextTurnCount < MAX_HAND) returnNextTurn[returnNextTurnCount++] = c;
}

void BattleContext::recall_played_last_turn(CardId id) {
    for (int i = 0; i < playedLastTurnCount; ++i) {
        const std::uint16_t uid = playedLastTurn[i];
        Card found{};
        bool ok = false;
        for (int j = 0; j < handCount; ++j) {
            if (hand[j].uid == uid && hand[j].id == id) return;  // already in hand
        }
        for (int j = 0; j < discardCount && !ok; ++j) {
            if (discard[j].uid == uid && discard[j].id == id) {
                found = discard[j];
                remove_at(discard, discardCount, j);
                ok = true;
            }
        }
        for (int j = 0; j < drawCount && !ok; ++j) {
            if (draw[j].uid == uid && draw[j].id == id) {
                found = draw[j];
                remove_draw_at(j);
                ok = true;
            }
        }
        for (int j = 0; j < exhaustCount && !ok; ++j) {
            if (exhaust[j].uid == uid && exhaust[j].id == id) {
                found = exhaust[j];
                remove_at(exhaust, exhaustCount, j);
                ok = true;
            }
        }
        if (ok) add_card_to_hand(found);
    }
}

bool BattleContext::detach_card(std::uint16_t uid) {
    for (int i = 0; i < handCount; ++i) {
        if (hand[i].uid == uid) { remove_at(hand, handCount, i); return true; }
    }
    for (int i = 0; i < drawCount; ++i) {
        if (draw[i].uid == uid) { remove_draw_at(i); return true; }
    }
    for (int i = 0; i < discardCount; ++i) {
        if (discard[i].uid == uid) { remove_at(discard, discardCount, i); return true; }
    }
    for (int i = 0; i < exhaustCount; ++i) {
        if (exhaust[i].uid == uid) { remove_at(exhaust, exhaustCount, i); return true; }
    }
    return false;
}

void BattleContext::trigger_exhaust_hooks(const Card &c, bool causedByEthereal) {
    if (outcome != Outcome::UNDECIDED) return;
    if (player_power(PowerId::DARK_EMBRACE) > 0) {
        if (causedByEthereal) ++darkEmbraceEthereal;
        else draw_cards(player_power(PowerId::DARK_EMBRACE));
    }
    if (player_power(PowerId::FEEL_NO_PAIN) > 0) {
        // FeelNoPainPower uses ValueProp.Unpowered: no dexterity/frail.
        gain_block(player_power(PowerId::FEEL_NO_PAIN), false, false);
    }
    relics_exhausted(*this, c, causedByEthereal);
    // Card listeners follow relics (IterateHookListeners: powers, relics, potions, orbs, cards).
    if (c.id == CardId::DRUM_OF_BATTLE_CARD && outcome == Outcome::UNDECIDED) {
        // Native DrumOfBattle.AfterCardExhausted runs GeneratePlayCount, with
        // the same replay modifiers and consumption hooks as a normal play.
        player.energy += card_var(c, VarId::ENERGY) * generate_play_count(c);
    }
}

void BattleContext::flush_ethereal_exhaust_hooks() {
    if (darkEmbraceEthereal > 0) {
        const int n = player_power(PowerId::DARK_EMBRACE) * darkEmbraceEthereal;
        darkEmbraceEthereal = 0;
        if (n > 0) draw_cards(n);
    }
    relics_ethereal_turn_end(*this);
}

// ---------------------------------------------------------------- damage

double BattleContext::thrash_damage_growth(const Card &selected) const {
    // Thrash.cs calls CalculatedDamage.Calculate(null), then Hook.ModifyDamage
    // with target=null and cardSource=the selected (still in Hand) card. Do not
    // use an attack path: it would consume powers and apply enemy modifiers.
    double base = card_base_damage(selected);
    switch (selected.id) {
        case CardId::BODY_SLAM:
            base = card_var(selected, VarId::CALC_BASE) +
                   card_var(selected, VarId::EXTRA_DAMAGE) * player.block;
            break;
        case CardId::ASHEN_STRIKE:
            base = card_var(selected, VarId::CALC_BASE) +
                   card_var(selected, VarId::EXTRA_DAMAGE) * exhaustCount;
            break;
        case CardId::BULLY:
            // A null target has zero Vulnerable, regardless of Thrash's target.
            base = card_var(selected, VarId::CALC_BASE);
            break;
        case CardId::PERFECTED_STRIKE: {
            int strikes = 0;
            const Card *piles[] = {hand, draw, discard, exhaust, playPile, returnNextTurn};
            const int counts[] = {handCount, drawCount, discardCount, exhaustCount,
                                  playCount, returnNextTurnCount};
            for (int p = 0; p < 6; ++p)
                for (int i = 0; i < counts[p]; ++i)
                    strikes += card_is_strike(piles[p][i]) ? 1 : 0;
            base = card_var(selected, VarId::CALC_BASE) +
                   card_var(selected, VarId::EXTRA_DAMAGE) * strikes;
            break;
        }
        case CardId::MIND_BLAST:
            base = card_var(selected, VarId::CALC_BASE) +
                   card_var(selected, VarId::EXTRA_DAMAGE) * drawCount;
            break;
        case CardId::GOLD_AXE:
            base = card_var(selected, VarId::CALC_BASE) +
                   card_var(selected, VarId::EXTRA_DAMAGE) * cardsFinishedThisCombat;
            break;
        default:
            break;
    }
    // Native decimal arithmetic: exact rationals, never binary floating point.
    Exact result = Exact::of_double(enchant_card_damage(selected, base)) +
                   Exact::of(player.strength + relics_damage_additive(*this, selected));
    // Vigor was consumed by Thrash's completed AttackCommand. A later hook may
    // have granted new Vigor, which ModifyDamage observes without consuming it.
    result = result + Exact::of(player_power(PowerId::VIGOR));
    if (player.weak > 0) result = result * Exact::of(3, 4);
    if (player_power(PowerId::SHRINK) != 0) result = result * Exact::of(7, 10);
    if (player_power(PowerId::DOUBLE_DAMAGE) > 0) result = result * Exact::of(2);
    // This engine defers Gigantification's decrement to AfterCardPlayed. Native
    // AfterAttack has already consumed one stack at this point in Thrash.
    if (player_power(PowerId::GIGANTIFICATION) > 1) result = result * Exact::of(3);
    // PenNib's AttackToDouble is Thrash, not selected. Conversely, at counter 9
    // a card still in Hand receives the native "next attack" preview modifier.
    if (relic_aux(*this, RelicId::PEN_NIB) == 9) result = result * Exact::of(2);
    return std::max(0.0, result.to_double());
}

void BattleContext::record_goopy_growth(std::uint16_t uid) {
    if (std::find(originalDeckUids, originalDeckUids + originalDeckCount, uid) ==
        originalDeckUids + originalDeckCount) return;
    int i = 0;
    while (i < goopyCount && goopyUids[i] != uid) ++i;
    if (i == goopyCount) {
        if (goopyCount == MAX_PILE) throw std::overflow_error("Goopy growth history exceeds storage");
        goopyUids[goopyCount++] = uid;
    }
    if (goopyGrowth[i] < 32767) ++goopyGrowth[i];
}

double BattleContext::enchant_card_damage(const Card &card, double base) const {
    switch (card.enchantment) {
        case EnchantmentId::VIGOROUS:
            return card.enchantmentDisabled ? base : base + card.enchantmentAmount;
        case EnchantmentId::SHARP: return base + card.enchantmentAmount;
        case EnchantmentId::MOMENTUM: return base + card.momentumExtraDamage;
        case EnchantmentId::CORRUPTED: return base * 1.5;
        // TezcatarasEmber.EnchantDamageAdditive (+3, fixed) and
        // Instinct.EnchantDamageMultiplicative (x2), powered attacks only.
        case EnchantmentId::TEZCATARAS_EMBER: return base + 3;
        case EnchantmentId::INSTINCT: return base * 2.0;
        default: return base;
    }
}

int BattleContext::calc_player_damage(double base, int monsterIdx, bool powered,
                                      const Card *card) const {
    if (!powered) return base > 0 ? static_cast<int>(std::floor(base)) : 0;
    // Native Hook.ModifyDamage works in System.Decimal: exact rationals here, so
    // e.g. 15 * 3 * 1.4 is 63, not 62.99999999999999 floored to 62.
    // VigorPower applies once per AttackCommand, not per hit; callers that
    // start a command fold it into `base` (see attack_* below).
    Exact dmg = Exact::of_double(base) + Exact::of(player.strength);
    // Hook.ModifyDamageAdditive runs before the multiplicative phases
    // (Strike Dummy +3 must be scaled by Weak, not added after it).
    dmg = dmg + Exact::of_double(silent_damage_additive(*this, card, powered));  // Accuracy, Phantom Blades
    if (card != nullptr) {
        dmg = dmg + Exact::of(defect_damage_additive(*this, *card, activePlay.active ? activePlay.energySpent : 0));
        dmg = dmg + Exact::of(relics_damage_additive(*this, *card));
        // The card's enchantment was applied to `base` by the caller.
    }
    if (player_power(PowerId::GIGANTIFICATION) > 0) dmg = dmg * Exact::of(3);
    if (card != nullptr && player_power(PowerId::DOUBLE_DAMAGE) > 0) dmg = dmg * Exact::of(2);
    if (player.weak > 0) dmg = dmg * Exact::of(3, 4);
    if (player_power(PowerId::SHRINK) != 0) dmg = dmg * Exact::of(7, 10);
    if (monsterIdx >= 0 && monsterIdx < monsterCount) {
        const Monster &m = monsters[monsterIdx];
        if (m.power[static_cast<int>(PowerId::COVERED)] > 0) return 0;
        if (m.power[static_cast<int>(PowerId::SOAR)] > 0) dmg = dmg * Exact::of(1, 2);
        if (m.power[static_cast<int>(PowerId::FLUTTER)] > 0) dmg = dmg * Exact::of(1, 2);
        if (m.vulnerable > 0) {
            // CrueltyPower.ModifyVulnerableMultiplier adds to the multiplier.
            Exact vuln = relic_has(*this, RelicId::PAPER_PHROG) ? Exact::of(7, 4) : Exact::of(3, 2);
            vuln = vuln + Exact::of(player_power(PowerId::CRUELTY), 100);
            dmg = dmg * vuln;
        }
        // SlowPower.ModifyDamageMultiplicative: +10% per card played this turn.
        if (m.power[static_cast<int>(PowerId::SLOW)] > 0 && m.slowCardsThisTurn > 0) {
            dmg = dmg * Exact::of(10 + m.slowCardsThisTurn, 10);
        }
        if (card != nullptr) dmg = dmg * Exact::of_double(regent_damage_multiplier(*this, *card, monsterIdx));
        dmg = dmg * Exact::of_double(silent_damage_multiplier(*this, monsterIdx, powered));  // Tracking
    }
    // Lethality, Hang, Debilitate (doubles the Vulnerable bonus).
    dmg = dmg * Exact::of_double(necrobinder_damage_multiplier(*this, card, monsterIdx, powered));
    if (card != nullptr) dmg = dmg * Exact::of(relics_damage_multiplier(*this, *card));
    if (dmg < Exact::of(0)) return 0;
    return dmg.truncate();
}

int BattleContext::calc_monster_damage(const Monster &m, int base) const {
    // TaintedPower.ModifyDamageAdditive: powered attacks on the player deal Amount more.
    // Exact decimal arithmetic like native Hook.ModifyDamage (was single-precision float).
    Exact dmg = Exact::of(base + m.strength + m.power[static_cast<int>(PowerId::VIGOR)] +
                          std::max(0, player_power(PowerId::TAINTED)));
    if (m.power[static_cast<int>(PowerId::SHRINK)] > 0) dmg = dmg * Exact::of(7, 10);
    if (m.weak > 0) dmg = dmg * Exact::of(3, 4);
    if (player.vulnerable > 0) dmg = dmg * Exact::of(3, 2);
    if (player_power(PowerId::SURROUNDED) > 0 &&
        ((player.surroundedFacingRight && m.power[static_cast<int>(PowerId::BACK_ATTACK_LEFT)] > 0) ||
         (!player.surroundedFacingRight && m.power[static_cast<int>(PowerId::BACK_ATTACK_RIGHT)] > 0))) {
        dmg = dmg * Exact::of(3, 2);
    }
    // ColossusPower checks the *dealer's* Vulnerable, not the player's.
    if (player_power(PowerId::COLOSSUS) > 0 && m.vulnerable > 0) dmg = dmg * Exact::of(1, 2);
    // Debilitate (Weak becomes 50%) and Undying Sigil.
    dmg = dmg * Exact::of_double(necrobinder_monster_damage_multiplier(*this, static_cast<int>(&m - monsters)));
    if (dmg < Exact::of(0)) return 0;
    return dmg.truncate();
}



// VigorPower.BeforeAttack: fold the whole stack into one AttackCommand and
// consume it when that command ends.
static int take_vigor(BattleContext &bc, int base, bool powered) {
    if (powered && bc.player_power(PowerId::VIGOR) > 0) {
        const int v = bc.player_power(PowerId::VIGOR);
        bc.add_player_power(PowerId::VIGOR, -v);
        return base + v;
    }
    return base;
}

void BattleContext::trigger_skittish(int target, bool unblocked) {
    if (target < 0 || target >= monsterCount) return;
    Monster &m = monsters[target];
    const int amount = m.power[static_cast<int>(PowerId::SKITTISH)];
    if (unblocked && m.alive && !m.reviving && m.hp > 0 &&
        !m.skittishTriggeredThisTurn && amount > 0) {
        m.skittishTriggeredThisTurn = true;
        m.block += amount;
    }
}

void BattleContext::attack_monster(int target, int base, int hits, bool powered) {
    base = take_vigor(*this, base, powered);
    for (int i = 0; i < hits; ++i) {
        if (outcome != Outcome::UNDECIDED) return;
        if (target < 0 || target >= monsterCount || !monsters[target].alive) return;
        damage_monster(target, calc_player_damage(base, target, powered), true, powered);
    }
}

void BattleContext::attack_random_monster(int base, int hits, bool powered) {
    base = take_vigor(*this, base, powered);
    for (int i = 0; i < hits; ++i) {
        if (outcome != Outcome::UNDECIDED) return;
        const int idx = random_alive_monster();
        if (idx < 0) return;
        damage_monster(idx, calc_player_damage(base, idx, powered), true, powered);
    }
}

void BattleContext::attack_all(int base, int hits, bool powered) {
    base = take_vigor(*this, base, powered);
    for (int h = 0; h < hits && outcome == Outcome::UNDECIDED; ++h) {
        // Each hit's targets are fixed first: enemies summoned by a death in this hit wait for the next.
        int targets[MAX_MONSTERS];
        const int n = living_enemies(targets);
        for (int k = 0; k < n && outcome == Outcome::UNDECIDED; ++k) {
            const int i = targets[k];
            if (monsters[i].alive) damage_monster(i, calc_player_damage(base, i, powered), true, powered, false, true);
        }
        resolve_deferred_deaths(targets, n);
    }
}

// CurlUpPower remembers the first powered card that hits its owner (including
// fully blocked hits), then gains block only after that whole card finishes.
// LouseProgenitor has no other aux[0] rule; retain the source UID as uint16 bits.
// Non-card attacks deliberately never call this helper.
static void remember_curl_up_card(Monster &m, const Card &card) {
    if (m.id != MonsterId::LOUSE_PROGENITOR || !m.alive || m.reviving ||
        m.power[static_cast<int>(PowerId::CURL_UP)] <= 0 ||
        m.power[static_cast<int>(PowerId::COVERED)] > 0 || card.uid == 0) return;
    if (m.aux[0] == 0)
        m.aux[0] = static_cast<std::int16_t>(card.uid);
}

void BattleContext::attack_all_from_card(Card &card, double base, int hits) {
    bool unblocked[MAX_MONSTERS]{};
    bool firstHitSeen[MAX_MONSTERS]{};
    double b = enchant_card_damage(card, base);
    if (player_power(PowerId::VIGOR) > 0) {
        b += player_power(PowerId::VIGOR);
        add_player_power(PowerId::VIGOR, -player_power(PowerId::VIGOR));
    }
    for (int h = 0; h < hits; ++h) {
        if (outcome != Outcome::UNDECIDED) return;
        int targets[MAX_MONSTERS];
        const int n = living_enemies(targets);
        for (int k = 0; k < n; ++k) {
            const int i = targets[k];
            if (!monsters[i].alive) continue;
            const DamageDealt result = damage_monster(i, calc_player_damage(b, i, true, &card), true, true, false, true);
            remember_curl_up_card(monsters[i], card);
            if (!firstHitSeen[i]) unblocked[i] = result.unblocked > 0;
            firstHitSeen[i] = true;
        }
        resolve_deferred_deaths(targets, n);
    }
    for (int i = 0; i < monsterCount; ++i) trigger_skittish(i, unblocked[i]);
}

void BattleContext::attack_random_from_card(Card &card, double base, int hits) {
    bool unblocked[MAX_MONSTERS]{};
    bool firstHitSeen[MAX_MONSTERS]{};
    double damage = enchant_card_damage(card, base);
    if (player_power(PowerId::VIGOR) > 0) {
        damage += player_power(PowerId::VIGOR);
        add_player_power(PowerId::VIGOR, -player_power(PowerId::VIGOR));
    }
    for (int h = 0; h < hits && outcome == Outcome::UNDECIDED; ++h) {
        const int target = random_alive_monster();
        if (target < 0) break;
        const auto result = damage_monster(target,
            calc_player_damage(damage, target, true, &card), true, true);
        remember_curl_up_card(monsters[target], card);
        if (!firstHitSeen[target]) unblocked[target] = result.unblocked > 0;
            firstHitSeen[target] = true;
    }
    // Native Skittish reacts after the command, examining the FIRST result
    // for each receiver even if a later hit breaks its remaining block.
    for (int i = 0; i < monsterCount; ++i) trigger_skittish(i, unblocked[i]);
}

bool BattleContext::attack_from_card(Card &card, int target, double base, int hits, bool all) {
    bool unblocked[MAX_MONSTERS]{};
    bool firstHitSeen[MAX_MONSTERS]{};
    bool killed = false;
    double b = enchant_card_damage(card, base);
    if (player_power(PowerId::VIGOR) > 0) {
        b += player_power(PowerId::VIGOR);
        add_player_power(PowerId::VIGOR, -player_power(PowerId::VIGOR));
    }
    for (int h = 0; h < hits; ++h) {
        if (outcome != Outcome::UNDECIDED) return killed;
        if (all) {
            int targets[MAX_MONSTERS];
            const int n = living_enemies(targets);
            for (int k = 0; k < n; ++k) {
                const int i = targets[k];
                if (!monsters[i].alive || outcome != Outcome::UNDECIDED) continue;
                const DamageDealt result = damage_monster(i, calc_player_damage(b, i, true, &card), true, true, false, true);
                remember_curl_up_card(monsters[i], card);
                if (!firstHitSeen[i]) unblocked[i] = result.unblocked > 0;
            firstHitSeen[i] = true;
                killed |= result.wasKilled;
            }
            resolve_deferred_deaths(targets, n);
        } else {
            if (target < 0 || target >= monsterCount || !monsters[target].alive) return killed;
            const DamageDealt result = damage_monster(target, calc_player_damage(b, target, true, &card), true, true);
            remember_curl_up_card(monsters[target], card);
            if (!firstHitSeen[target]) unblocked[target] = result.unblocked > 0;
            firstHitSeen[target] = true;
            killed |= result.wasKilled;
        }
    }
    for (int i = 0; i < monsterCount; ++i) trigger_skittish(i, unblocked[i]);
    return killed;
}

int BattleContext::gain_block_raw(int amount, bool powered) {
    (void) powered;
    int result = amount < 0 ? 0 : amount;
    player.block += result;
    return result;
}

void BattleContext::gain_block(int amount, bool fromCard, bool powered) {
    const int value = modified_block(amount, fromCard, powered, true);
    if (value < 0) return;
    const int before = player.block;
    gain_block_raw(value, false);
    const int gained = player.block - before;
    if (fromCard) gainedBlockFromCardThisTurn = true;
    // CreatureCmd.GainBlock records History.BlockGained only when the amount is > 0.
    if (fromCard && gained > 0) { ++blockGainEntriesThisTurn; ++blockGainEntriesThisPlay; }
    if (gained > 0) trigger_block_hooks(gained);
}

int BattleContext::modified_block(int amount, bool fromCard, bool powered, bool commit) {
    // Native Hook.ModifyBlock applies card enchantments before Dexterity/Frail,
    // including calculated block (e.g. Fisticuffs and Stack).
    if (fromCard && activePlay.active && activePlay.card.enchantment == EnchantmentId::NIMBLE)
        amount += activePlay.card.enchantmentAmount;
    // Goopy.EnchantBlockAdditive: Amount - 1 (Amount starts at 1, +1 per play).
    if (fromCard && activePlay.active && activePlay.card.enchantment == EnchantmentId::GOOPY)
        amount += activePlay.card.enchantmentAmount - 1;
    // FastenPower.ModifyBlockAdditive: powered block from any Defend-tagged card.
    if (fromCard && powered && activePlay.active && card_is_defend(activePlay.card))
        amount += player_power(PowerId::FASTEN);
    if (amount <= 0) return -1;
    if (fromCard && powered && player_power(PowerId::NO_BLOCK) > 0) return -1;
    // Hook.ModifyBlockAdditive (Dexterity) runs before the multiplicative
    // modifiers (Vambrace, UnmovablePower, Frail).
    float value = static_cast<float>(amount);
    if (powered) value += player.dexterity;
    int additive = static_cast<int>(value);
    if (powered) additive = relics_modify_block_gain(*this, additive, fromCard, commit);
    value = static_cast<float>(additive);
    // UnmovablePower.ModifyBlockMultiplicative: x2 while fewer than Amount BlockGainedEntry
    // rows from *other* card plays exist this turn (entries, not plays: a card that
    // gains block twice adds two).
    if (fromCard && player_power(PowerId::UNMOVABLE) > 0 &&
        blockGainEntriesThisTurn - blockGainEntriesThisPlay < player_power(PowerId::UNMOVABLE)) value *= 2.0f;
    if (powered && player.frail > 0) value *= 0.75f;
    // ShadowmeldPower.ModifyBlockMultiplicative has no ValueProp gate.
    value *= static_cast<float>(silent_block_multiplier(*this));
    return static_cast<int>(std::floor(value));
}

void BattleContext::trigger_block_hooks(int amount) {
    if (player_power(PowerId::JUGGERNAUT) > 0 && amount > 0) {
        const int target = random_alive_monster();
        if (target >= 0) {
            damage_monster(target, player_power(PowerId::JUGGERNAUT));
        }
    }
    // GrapplePower.AfterBlockGained: the applier gaining block deals the
    // Grapple amount to its owner as Unpowered damage.
    if (amount > 0 && outcome == Outcome::UNDECIDED) {
        for (int i = 0; i < monsterCount; ++i) {
            const int grapple = monsters[i].power[static_cast<int>(PowerId::GRAPPLE)];
            if (monsters[i].alive && grapple > 0) {
                const int count = monsters[i].grappleCount;
                if (count == 0) {
                    damage_monster(i, grapple, true, false);
                } else {
                    for (int j = 0; j < count && monsters[i].alive &&
                                    outcome == Outcome::UNDECIDED; ++j) {
                        damage_monster(i, monsters[i].grappleAmounts[j], true, false);
                    }
                }
                if (outcome != Outcome::UNDECIDED) break;
            }
        }
    }
}

void relics_current_hp_changed(BattleContext &bc) {
    if (!relic_has(bc, RelicId::RED_SKULL)) return;
    const bool low = bc.player.hp * 2 <= bc.player.maxHp;
    const bool active = relic_aux(bc, RelicId::RED_SKULL) > 0;
    if (low == active) return;
    bc.add_player_power(PowerId::STRENGTH, low ? 3 : -3);
    relic_aux_set(bc, RelicId::RED_SKULL, low ? 1 : 0);
}

void BattleContext::heal_hp(int amount) {
    if (amount <= 0) return;
    player.hp = std::min(player.maxHp, player.hp + amount);
    relics_current_hp_changed(*this);
}

void BattleContext::lose_max_hp(int amount, bool fromCard) {
    (void) fromCard; // Native's Move flag does not alter these supported hooks.
    if (amount <= 0) return;
    const int newMaxHp = player.maxHp - amount;
    // CreatureCmd.LoseMaxHp first damages down to the UNCLAMPED new maximum.
    // Damage/revival runs using the old max HP; SetMaxHp then clamps to >= 1.
    // Native passes cardSource=null, so Rupture is immediate even in a play.
    if (player.hp > newMaxHp) damage_player(player.hp - newMaxHp, true, false, false);
    player.maxHp = std::max(1, newMaxHp);
    player.hp = std::min(player.hp, player.maxHp);
}



void BattleContext::lose_hp(int amount, bool fromCard) {
    (void) fromCard;
    if (amount <= 0 || outcome != Outcome::UNDECIDED) return;
    if (player_power(PowerId::INTANGIBLE) > 0 && amount > 1) amount = 1;
    amount = relics_modify_hp_loss(*this, amount);
    if (amount <= 0) return;
    player.hp -= amount;
    relics_current_hp_changed(*this);
    hpLostThisTurn += amount;
    hpLostThisCombat += amount;
    player.tookUnblockedDamageThisTurn = true;
    if (player.hp <= 0) {
        player.hp = 0;
        if (try_fairy_revive()) return;
        if (relics_try_revive(*this)) return;
        outcome = Outcome::PLAYER_LOSS;
        clear_player_powers_after_death();
        return;
    }
    // Rupture and Inferno trigger on AfterDamageReceived, not direct HP loss.
}

void BattleContext::monster_attack_player(int monsterIdx, int base) {
    if (outcome != Outcome::UNDECIDED) return;
    Monster &m = monsters[monsterIdx];
    if (!m.alive) return;
    int dmg = calc_monster_damage(m, base);
    if (m.power[static_cast<int>(PowerId::VIGOR)] > 0) {
        m.power[static_cast<int>(PowerId::VIGOR)] = 0;
    }
    // ThornsPower.BeforeDamageReceived fires for a powered attack even when the
    // player blocks all of it.  Both reflects are Unpowered (blockable, no
    // strength/vulnerable scaling).
    if (player_power(PowerId::THORNS) > 0) {
        damage_monster(monsterIdx, player_power(PowerId::THORNS));
        if (outcome != Outcome::UNDECIDED) return;
    }
    const int blockBefore = player.block;
    const int unblocked = damage_player(dmg, false, true);
    // DamageResult.WasFullyBlocked: not Unblockable, block was involved (blocked damage or
    // block left), and no HP lost -- a 0-damage hit into block counts too.
    const bool fullyBlocked =
        (blockBefore > 0 || player.block > 0) && unblocked == 0;
    regent_after_player_attacked(*this, monsterIdx, std::max(0, blockBefore - player.block));
    if (outcome != Outcome::UNDECIDED) return;
    if (outcome == Outcome::UNDECIDED && fullyBlocked &&
        m.power[static_cast<int>(PowerId::IMBALANCED)] > 0) {
        if (m.id == MonsterId::BOWLBUG_ROCK) m.offBalance = true;
        else m.stunned = true;
    }
    if (outcome != Outcome::UNDECIDED) return;
    // PaperCutsPower.AfterDamageGiven: each unblocked powered hit from this
    // owner also removes Amount Max HP.
    if (unblocked > 0 && m.power[static_cast<int>(PowerId::PAPER_CUTS)] > 0) {
        lose_max_hp(m.power[static_cast<int>(PowerId::PAPER_CUTS)], false);
        if (outcome != Outcome::UNDECIDED) return;
    }
    // PainfulStabsPower.AfterAttack: one Wound per unblocked hit of a powered
    // attack, multiplied by the power amount.
    if (unblocked > 0 && m.power[static_cast<int>(PowerId::PAINFUL_STABS)] > 0) {
        const int wounds = m.power[static_cast<int>(PowerId::PAINFUL_STABS)];
        for (int i = 0; i < wounds && discardCount < MAX_PILE; ++i) {
            move_to_discard(make_card(CardId::WOUND, false, require_card_uid()));
        }
    }
    if (player_power(PowerId::FLAME_BARRIER) > 0 && m.alive) {
        damage_monster(monsterIdx, player_power(PowerId::FLAME_BARRIER));
    }
}

void BattleContext::apply_vulnerable(int idx, int amount, bool fromCard) {
    if (idx >= 0 && idx < monsterCount && monsters[idx].alive) {
        if (monsters[idx].power[static_cast<int>(PowerId::ARTIFACT)] > 0) {
            --monsters[idx].power[static_cast<int>(PowerId::ARTIFACT)];
            return;
        }
        if(fromCard) amount = relics_debuff_amount(*this,PowerId::VULNERABLE,amount,true);
        monsters[idx].vulnerable += amount;
        if (player_power(PowerId::VICIOUS) > 0) draw_cards(player_power(PowerId::VICIOUS));
    }
}

void BattleContext::apply_weak(int idx, int amount, bool fromCard) {
    if (idx >= 0 && idx < monsterCount && monsters[idx].alive) {
        if (monsters[idx].power[static_cast<int>(PowerId::ARTIFACT)] > 0) {
            --monsters[idx].power[static_cast<int>(PowerId::ARTIFACT)];
            return;
        }
        if(fromCard) amount = relics_debuff_amount(*this,PowerId::WEAK,amount,true);
        monsters[idx].weak += amount;
    }
}

void BattleContext::apply_strength_loss(int idx, int amount, bool fromCard) {
    if (amount <= 0 || idx < 0 || idx >= monsterCount || !monsters[idx].alive) return;
    if (monsters[idx].power[static_cast<int>(PowerId::ARTIFACT)] > 0) {
        --monsters[idx].power[static_cast<int>(PowerId::ARTIFACT)];
        return;
    }
    if(fromCard) amount = relics_debuff_amount(*this,PowerId::MANGLE_POW,amount,true);
    // The temporary wrapper and its internally applied Strength share the card
    // source. Lamp prevents a second doubling only if this wrapper triggered it.
    const int strengthLoss = fromCard ? -relics_debuff_amount(*this,PowerId::STRENGTH,-amount,true) : amount;
    monsters[idx].strength -= strengthLoss;
    monsters[idx].tempStrengthLoss += amount;
}

void BattleContext::add_temp_strength(int amount) {
    // TemporaryStrengthPower.BeforeApplied applies StrengthPower (silent is a
    // display flag only), so Ruined Helmet doubles this gain like any other.
    add_player_power(PowerId::STRENGTH, amount);
    player.tempStrength += amount;
}

void BattleContext::add_temp_dexterity(int amount) {
    player.dexterity += amount;
    player.tempDexterity += amount;
}

// ---------------------------------------------------------------- card pools

Card BattleContext::random_card_of_type(CardType type, bool include_colorless) {
    CardId pool[static_cast<int>(CardId::COUNT)];
    int n = 0;
    for (int i = 1; i < static_cast<int>(CardId::COUNT); ++i) {
        const CardDef &d = CARD_DEFS[i];
        if (!card_native_available(static_cast<CardId>(i)) || !card_epoch_unlocked(revealedEpochs, static_cast<CardId>(i))) continue;
        if (d.type != type) continue;
        if (d.rarity != Rarity::COMMON && d.rarity != Rarity::UNCOMMON &&
            d.rarity != Rarity::RARE) {
            continue;
        }
        if (d.flags & (CF_UNPLAYABLE | CF_MULTIPLAYER_ONLY |
                       CF_CANNOT_GENERATE_IN_COMBAT)) {
            continue;
        }
        if (d.pool == CardPool::IRONCLAD) {
            // Always available.
        } else if (d.pool == CardPool::COLORLESS && include_colorless) {
            // Caller explicitly requested the combined pool.
        } else {
            continue;
        }
        pool[n++] = static_cast<CardId>(i);
    }
    if (n == 0) return make_card(CardId::STRIKE_IRONCLAD, false, require_card_uid());
    return make_card(pool[cardGenerationRng.next_int(0, n - 1)], false, require_card_uid());
}

int BattleContext::combat_card_options(CardPool pool, CardId *out, int type) const {
    int n = 0;
    for (int i = 1; i < static_cast<int>(CardId::COUNT); ++i) {
        const auto id = static_cast<CardId>(i);
        const CardDef &d = CARD_DEFS[i];
        if (d.pool != pool || !card_native_available(id) || !card_epoch_unlocked(revealedEpochs, id)) continue;
        if (type >= 0 && static_cast<int>(d.type) != type) continue;
        if (d.rarity == Rarity::BASIC || d.rarity == Rarity::ANCIENT || d.rarity == Rarity::EVENT) continue;
        if (d.flags & (CF_MULTIPLAYER_ONLY | CF_CANNOT_GENERATE_IN_COMBAT)) continue;
        out[n++] = id;
    }
    std::stable_sort(out, out + n, [](CardId a, CardId b) {
        return card_def(a).nativePoolOrder < card_def(b).nativePoolOrder;
    });
    return n;
}

int BattleContext::distinct_for_combat(CardId *options, int n, int count, Card *out) {
    cardGenerationRng.shuffle(options, n);
    const int made = std::min(n, count);
    for (int k = 0; k < made; ++k) out[k] = make_card(options[k], false, require_card_uid());
    return made;
}

Card BattleContext::next_for_combat(const CardId *options, int n) {
    if (n <= 0) return Card{};
    return make_card(options[cardGenerationRng.next_int_range(0, n)], false, require_card_uid());
}

void BattleContext::upgrade_card(Card &c) { card_apply_upgrade(c); }

// CardFactory.CreateRandomCardForTransform(isInCombat: true) on CombatCardSelection (Entropy).
void BattleContext::transform_card(Card &c) {
    const CardDef &original = card_def(c.id);
    const bool colorless = original.type == CardType::QUEST || original.rarity == Rarity::EVENT ||
                           original.rarity == Rarity::ANCIENT || original.rarity == Rarity::TOKEN;
    const CardPool poolKind = colorless ? CardPool::COLORLESS : original.pool;
    const bool anyRarity = original.rarity == Rarity::STATUS || original.rarity == Rarity::CURSE;
    CardId pool[static_cast<int>(CardId::COUNT)];
    int n = 0;
    for (int i = 1; i < static_cast<int>(CardId::COUNT); ++i) {
        const auto id = static_cast<CardId>(i);
        const CardDef &d = CARD_DEFS[i];
        if (d.pool != poolKind || id == c.id || !card_native_available(id) ||
            !card_epoch_unlocked(revealedEpochs, id)) continue;
        if (!anyRarity && d.rarity != Rarity::COMMON && d.rarity != Rarity::UNCOMMON && d.rarity != Rarity::RARE) continue;
        if (d.flags & (CF_MULTIPLAYER_ONLY | CF_CANNOT_GENERATE_IN_COMBAT)) continue;
        pool[n++] = id;
    }
    if (n == 0) return;
    std::stable_sort(pool, pool + n, [](CardId a, CardId b) {
        return card_def(a).nativePoolOrder < card_def(b).nativePoolOrder;
    });
    // The replacement is a new combat entity; callers fire the generated hooks once placed.
    c = make_card(pool[cardSelectionRng.next_int_range(0, n)], false, require_card_uid());
    afflict_entering_card(c);
}

// ---------------------------------------------------------------- choices

void BattleContext::start_choice(ChoiceOp op, ChoicePile pile, int count, bool optional,
                                 const Card &source, bool sourceExhaust, int payload,
                                 int candidateLimit) {
    pending = PendingChoice();
    pending.op = op;
    pending.pile = pile;
    pending.remaining = count;
    pending.optional = optional;
    pending.sourceCard = source;
    pending.hasSource = true;
    pending.sourceExhaust = sourceExhaust;
    pending.payload = payload;
    if (pile == ChoicePile::HAND) {
        for (int i = 0; i < handCount && pending.count < MAX_PILE; ++i) {
            if (op == ChoiceOp::UPGRADE && !card_upgradable(hand[i])) continue;  // FromHandForUpgrade
            if (op == ChoiceOp::DUPLICATE && !card_is_attack(hand[i]) &&
                !card_is_power(hand[i])) continue;
            // Touch of Insanity: CostsEnergyOrStars with or without global cost modifiers.
            if (op == ChoiceOp::MAKE_FREE && card_cost(hand[i]) <= 0 && energy_cost_in_combat(hand[i]) <= 0 &&
                regent_star_cost(*this, hand[i]) <= 0) continue;
            pending.cards[pending.count++] = hand[i];
        }
    } else if (pile == ChoicePile::DISCARD) {
        for (int i = 0; i < discardCount && pending.count < MAX_PILE; ++i) {
            pending.cards[pending.count++] = discard[i];
        }
    } else if (pile == ChoicePile::DRAW) {
        // CardSelectCmd.FromCombatPile offers the whole pile and uses no RNG.
        // List candidates in a canonical order so the hidden draw order is not
        // revealed through choice indices.
        int indices[MAX_PILE];
        for (int i = 0; i < drawCount; ++i) indices[i] = i;
        std::sort(indices, indices + drawCount, [&](int a, int b) {
            const int byId = std::strcmp(card_key(draw[a].id), card_key(draw[b].id));
            if (byId != 0) return byId < 0;
            if (draw[a].upgraded != draw[b].upgraded) return draw[a].upgraded < draw[b].upgraded;
            return draw[a].uid < draw[b].uid;
        });
        const int limit = std::min(candidateLimit, std::min(drawCount, MAX_PILE));
        for (int i = 0; i < limit; ++i) pending.cards[pending.count++] = draw[indices[i]];
    }
    if (pending.count == 0) pending = PendingChoice();
}

void BattleContext::start_draw_choice(const Card &source, bool sourceExhaust, int type, int rarity,
                                      int candidateLimit) {
    pending = PendingChoice();
    int indices[MAX_PILE];
    int n = 0;
    for (int i = 0; i < drawCount; ++i) {
        const CardDef &d = card_def(draw[i].id);
        if (type >= 0 && static_cast<int>(card_type(draw[i])) != type) continue;  // current type
        if (rarity >= 0 && static_cast<int>(d.rarity) != rarity) continue;
        indices[n++] = i;
    }
    if (candidateLimit >= 0) {          // Seeker Strike: StableShuffle of the pile, top first
        std::reverse(indices, indices + n);
        native_sort_card_indices(draw, indices, n);
    } else {
        std::stable_sort(indices, indices + n, [&](int a, int b) { return native_card_less(draw[a], draw[b]); });
    }
    // Seeker Strike samples from a stable-shuffled copy of the whole pile.
    // Full-grid choices such as Wish and Secret Weapon use no random draw.
    if (candidateLimit >= 0) cardSelectionRng.shuffle(indices, n);
    const int limit = candidateLimit < 0 ? n : std::min(candidateLimit, n);
    for (int i = 0; i < limit && pending.count < MAX_PILE; ++i) {
        pending.cards[pending.count++] = draw[indices[i]];
    }
    if (pending.count == 0) return;
    pending.op = ChoiceOp::DRAW_TO_HAND;
    pending.pile = ChoicePile::DRAW;
    pending.remaining = 1;
    pending.optional = false;
    pending.sourceCard = source;
    pending.hasSource = true;
    pending.sourceExhaust = sourceExhaust;
}

void BattleContext::start_offer(ChoiceOp op, const Card *cards, int count,
                                const Card &source, bool sourceExhaust, bool free) {
    pending = PendingChoice();
    pending.op = op;
    pending.pile = ChoicePile::OFFER;
    pending.optional = false;
    pending.remaining = 1;
    pending.sourceCard = source;
    pending.hasSource = true;
    pending.sourceExhaust = sourceExhaust;
    pending.payload = free ? 1 : 0;
    for (int i = 0; i < count && i < MAX_PILE; ++i) pending.cards[pending.count++] = cards[i];
    if (pending.count == 0) pending = PendingChoice();
}

// Close the open selection with whatever has been chosen so far (a player
// confirming zero or fewer than the maximum cards).
void BattleContext::finish_pending() {
    if (pending.op == ChoiceOp::NONE) return;
    pending.remaining = 0;
    maybe_finish_pending();
}

void BattleContext::maybe_finish_pending() {
    if (pending.op == ChoiceOp::NONE) return;
    if (pending.remaining > 0 && pending.count > 0) return;
    const ChoiceOp op = pending.op;
    const int payload = pending.payload;
    const Card src = pending.sourceCard;
    const bool hadSource = pending.hasSource;
    const bool sourceExhaust = pending.sourceExhaust;
    pending = PendingChoice();
    // A card play owns its source entity until every play iteration finished
    // (OnPlayWrapper moves it once, at the end).  Only standalone effects
    // (potions and the like) move a source card here.
    if (!activePlay.active && hadSource) {
        if (sourceExhaust) move_to_exhaust(src);
        else move_to_discard(src);
    }
    // Batched character selectors apply their result when the selection closes.
    silent_finish_choice(*this, op);
    regent_finish_choice(*this, op);
    if (op == ChoiceOp::DISCARD_ANY) draw_cards(payload);
    if (op == ChoiceOp::GAMBLING_CHIP) {
        Card cards[MAX_HAND];const int count=silent.turnStartSelectedCount;
        std::copy(silent.turnStartSelected,silent.turnStartSelected+count,cards);
        silent.turnStartSelectedCount=0;discard_cards(cards,count,count);
    }
    if (src.id == CardId::BURNING_PACT) draw_cards(card_var(src, VarId::CARDS));
    if (src.id == CardId::BRAND) add_player_power(PowerId::STRENGTH, card_var(src, VarId::STRENGTH));
    if (op == ChoiceOp::EXHAUST && toastyMittensPending) {
        toastyMittensPending = false;
        add_player_power(PowerId::STRENGTH, 1);  // ToastyMittens: after the exhaust
    }
    if (src.id == CardId::SEEKER_STRIKE) { /* chosen card already added */ }
    // Resume a draw interrupted by the Stratagem selection.  During turn setup
    // the hand draw is resumed by the turn flow instead (fromHandDraw).
    if (pendingDrawRemainder > 0 && pending.op == ChoiceOp::NONE &&
        (turnFlow.stage != TURN_FLOW_HAND_DRAW || activePlay.active)) {
        const int n = pendingDrawRemainder;
        pendingDrawRemainder = 0;
        draw_cards(n);
    }
    check_outcome();
    // A draw choice inside an already confirmed exhaust must finish before the
    // remaining exhausts and the source card's post-selection effects resume.
    if(pending.op==ChoiceOp::NONE && confirmedExhaustCount) {
        resume_confirmed_exhaust_choices();
        if(pending.op!=ChoiceOp::NONE)return;
        if(confirmedExhaustCount && confirmedExhaustChoices[confirmedExhaustCount-1].ownerDepth==
           (activePlay.active?suspendedPlayCount:-1) && !autoPlayQueueCount)return;
    }
    // Resume the suspended play frame (remaining replays + AfterCardPlayed).
    if (activePlay.active || autoPlayQueueCount) run_active_play();
    if (turnFlow.stage != TURN_FLOW_IDLE) resume_turn_flow();
    else {
        relic_persistent_finish_turn_start(*this);
        relics_check_empty_hand(*this);   // a potion's choice has just finished
    }
}

void BattleContext::auto_resolve_pending() {
    int guard = 0;
    while (pending.op != ChoiceOp::NONE && pending.count > 0 && pending.remaining > 0 &&
           guard++ < 64) {
        resolve_choice(pending.cards[0].uid);
    }
    if (pending.op != ChoiceOp::NONE) {
        pending.remaining = 0;
        maybe_finish_pending();
        if (pending.op != ChoiceOp::NONE) pending = PendingChoice();
    }
}

void BattleContext::confirm_exhaust_choice(const int *uids, int count) {
    if(pending.op!=ChoiceOp::EXHAUST || pending.pile!=ChoicePile::HAND || count<0 || count>MAX_HAND)
        throw std::logic_error("Invalid confirmed exhaust selection");
    if(confirmedExhaustCount>=MAX_PLAY_DEPTH)throw std::overflow_error("Nested exhaust selection depth exhausted");
    auto &frame=confirmedExhaustChoices[confirmedExhaustCount++];
    frame=ConfirmedExhaustChoice{};
    frame.sourceCard=pending.sourceCard;frame.hasSource=pending.hasSource;
    frame.sourceExhaust=pending.sourceExhaust;frame.payload=pending.payload;
    frame.ownerDepth=activePlay.active?suspendedPlayCount:-1;
    frame.count=count;std::copy(uids,uids+count,frame.uids);
    pending=PendingChoice{};
    resume_confirmed_exhaust_choices();
    if(pending.op==ChoiceOp::NONE && (activePlay.active || autoPlayQueueCount || confirmedExhaustCount))run_active_play();
}

void BattleContext::resume_confirmed_exhaust_choices() {
    if(runningConfirmedExhaust || !confirmedExhaustCount || pending.op!=ChoiceOp::NONE)return;
    auto &frame=confirmedExhaustChoices[confirmedExhaustCount-1];
    if(frame.ownerDepth!=(activePlay.active?suspendedPlayCount:-1))return;
    struct Guard {bool &flag;Guard(bool &v):flag(v){flag=true;}~Guard(){flag=false;}} guard(runningConfirmedExhaust);
    while(frame.index<frame.count) {
        const int uid=frame.uids[frame.index++];
        for(int i=0;i<handCount;++i)if(hand[i].uid==uid) {
            const Card card=hand[i];remove_at(hand,handCount,i);move_to_exhaust(card);break;
        }
        if(pending.op!=ChoiceOp::NONE || autoPlayQueueCount || outcome!=Outcome::UNDECIDED)return;
    }
    const auto completed=frame;
    confirmedExhaustChoices[--confirmedExhaustCount]=ConfirmedExhaustChoice{};
    pending=PendingChoice{};pending.op=ChoiceOp::EXHAUST;pending.pile=ChoicePile::HAND;
    pending.remaining=0;pending.sourceCard=completed.sourceCard;pending.hasSource=completed.hasSource;
    pending.sourceExhaust=completed.sourceExhaust;pending.payload=completed.payload;
    maybe_finish_pending();
}

void BattleContext::resolve_choice(std::uint16_t uid) {
    if (pending.op == ChoiceOp::NONE) return;
    const ChoiceOp op = pending.op;
    const ChoicePile pile = pending.pile;
    // Keep the direct source-test API's one-card exhaustion safe as well.
    // Real hand batches enter through CONFIRM or the native forced shortcut.
    if(op==ChoiceOp::EXHAUST && pile==ChoicePile::HAND && pending.remaining<=1) {
        bool offered=false;for(int i=0;i<pending.count;++i)offered|=pending.cards[i].uid==uid;
        if(offered){const int selected=uid;confirm_exhaust_choice(&selected,1);}return;
    }
    if (op == ChoiceOp::KNOWLEDGE_CURSE) {
        // IChoosable.OnChosen: the chosen curse card applies its power to the player.
        // Disintegration carries this stage's damage (6 / 7 / 8) in bonusDamage.
        for (int i = 0; i < pending.count; ++i) {
            if (pending.cards[i].uid != uid) continue;
            const Card chosen = pending.cards[i];
            pending = PendingChoice();
            switch (chosen.id) {
                case CardId::DISINTEGRATION: add_player_power(PowerId::DISINTEGRATION, static_cast<int>(chosen.bonusDamage)); break;
                case CardId::MIND_ROT: add_player_power(PowerId::MIND_ROT, card_var(chosen, VarId::MIND_ROT_POWER)); break;
                case CardId::SLOTH_STATUS: add_player_power(PowerId::SLOTH, card_var(chosen, VarId::SLOTH_POWER)); break;
                case CardId::WASTE_AWAY: add_player_power(PowerId::WASTE_AWAY, card_var(chosen, VarId::WASTE_AWAY_POWER)); break;
                default: break;
            }
            // Resume the suspended enemy turn, then the usual end of turn.
            if (monster_turn_continue()) after_monster_turn();
            return;
        }
        return;
    }
    // Regent and Necrobinder selectors act on the entity where it lies; the
    // chosen card must not be detached from its pile.
    if (op == ChoiceOp::REGENT_TRANSFORM || op == ChoiceOp::REGENT_CLONE ||
        op == ChoiceOp::REGENT_AUTO_SKILL) {
        regent_resolve_choice(*this, uid);
        return;
    }
    if (op == ChoiceOp::NECRO_SCULPT_ETHEREAL || op == ChoiceOp::NECRO_SNAP_RETAIN ||
        op == ChoiceOp::NECRO_SEANCE || op == ChoiceOp::NECRO_TRANSFIGURE) {
        for (int i = 0; i < pending.count; ++i) {
            if (pending.cards[i].uid != uid) continue;
            const Card chosen = pending.cards[i];
            remove_at(pending.cards, pending.count, i);
            --pending.remaining;
            necrobinder_resolve_choice(*this, chosen);
            maybe_finish_pending();
            return;
        }
        return;
    }
    Card chosen{};
    bool found = false;
    int originalHandIndex = -1;
    if (pile == ChoicePile::HAND) {
        for (int i = 0; i < handCount; ++i) if (hand[i].uid == uid) {
            chosen = hand[i];
            originalHandIndex = i;
            remove_at(hand, handCount, i);
            found = true;
            break;
        }
    } else if (pile == ChoicePile::DISCARD) {
        for (int i = 0; i < discardCount; ++i) if (discard[i].uid == uid) {
            chosen = discard[i];
            remove_at(discard, discardCount, i);
            found = true;
            break;
        }
    } else if (pile == ChoicePile::DRAW) {
        for (int i = 0; i < drawCount; ++i) if (draw[i].uid == uid) {
            chosen = draw[i];
            remove_draw_at(i);
            found = true;
            break;
        }
    } else if (pile == ChoicePile::OFFER) {
        for (int i = 0; i < pending.count; ++i) if (pending.cards[i].uid == uid) {
            chosen = pending.cards[i];
            found = true;
            break;
        }
    }
    if (!found) {
        // Stale candidate (the pile changed since the choice was offered): drop it
        // so the choice cannot deadlock the combat.
        for (int i = 0; i < pending.count; ++i) {
            if (pending.cards[i].uid == uid) {
                remove_at(pending.cards, pending.count, i);
                break;
            }
        }
        --pending.remaining;
        maybe_finish_pending();
        return;
    }

    auto restore_hand_position = [&] {
        if (originalHandIndex < 0) { add_card_to_hand(chosen); return; }
        for (int i = handCount; i > originalHandIndex; --i) hand[i] = hand[i - 1];
        hand[originalHandIndex] = chosen;
        ++handCount;
    };

    switch (op) {
        case ChoiceOp::UPGRADE:
            // CardCmd.Upgrade changes the entity in place, including its slot.
            upgrade_card(chosen);
            restore_hand_position();
            break;
        case ChoiceOp::EXHAUST:
            move_to_exhaust(chosen);
            break;
        case ChoiceOp::RETURN_DISCARD_TOP:
            add_card_to_draw_top(chosen);
            break;
        case ChoiceOp::PUT_HAND_TOP:
            add_card_to_draw_top(chosen);
            break;
        case ChoiceOp::DRAW_TO_HAND:
            add_card_to_hand(chosen);
            break;
        case ChoiceOp::DISCARD_TO_HAND:
            // LiquidMemories: EnergyCost.SetThisTurnOrUntilPlayed(0).
            if (pending.payload) card_modify_cost(chosen, 0, true, 2 | 4 | 8);
            add_card_to_hand(chosen);
            break;
        case ChoiceOp::OFFER_TO_HAND:
            if (pending.payload) card_modify_cost(chosen, 0, true, 2 | 4 | 8);  // SetToFreeThisTurn
            add_card_to_hand(chosen);
            notify_card_generated(chosen);  // AddGeneratedCardToCombat
            break;
        case ChoiceOp::GIVE_REPLAY:
            chosen.replay = static_cast<std::uint8_t>(pending.payload);
            add_card_to_draw_top(chosen);
            break;
        case ChoiceOp::TRANSFORM:
            transform_card(chosen);
            restore_hand_position();   // CardCmd.Transform keeps the pile slot
            notify_card_transformed(chosen);
            break;
        case ChoiceOp::MAKE_FREE:
            chosen.freeCombat = true;
            card_modify_cost(chosen, 0, true, 8);  // SetToFreeThisCombat (energy and stars)
            restore_hand_position();
            break;
        case ChoiceOp::DUPLICATE:
            // The selected card stays in its original position; generated
            // copies are separate entities with fresh combat UIDs.
            for (int i = handCount; i > originalHandIndex; --i) hand[i] = hand[i - 1];
            hand[originalHandIndex] = chosen;
            ++handCount;
            for (int i = 0; i < pending.payload; ++i) {
                Card copy = chosen;
                copy.uid = require_card_uid();
                add_card_to_hand(copy);
                notify_card_generated(copy);
            }
            break;
        case ChoiceOp::GAMBLING_CHIP:
            if(silent.turnStartSelectedCount>=MAX_HAND)throw std::logic_error("Gambling discard batch overflow");
            silent.turnStartSelected[silent.turnStartSelectedCount++]=chosen;
            break;
        case ChoiceOp::DISCARD_ANY:
            move_to_discard(chosen);
            ++pending.payload;
            break;
        default:
            // Silent selectors receive the detached card (and its hand slot).
            if (!silent_resolve_choice(*this, chosen, originalHandIndex))
                throw std::logic_error("Unhandled combat choice operation");
            break;
    }
    --pending.remaining;
    // remove chosen candidate from the pending list
    for (int i = 0; i < pending.count; ++i) {
        if (pending.cards[i].uid == uid) {
            remove_at(pending.cards, pending.count, i);
            break;
        }
    }
    maybe_finish_pending();
}

// ---------------------------------------------------------------- playing

std::vector<Action> BattleContext::legal_actions() const {
    std::vector<Action> actions;
    if (outcome != Outcome::UNDECIDED) return actions;
    if (pending.op != ChoiceOp::NONE) {
        for (int i = 0; i < pending.count; ++i) {
            Action a;
            a.type = ActionType::CHOOSE;
            a.uid = pending.cards[i].uid;
            actions.push_back(a);
        }
        const bool handSelection = pending.pile == ChoicePile::HAND;
        if (handSelection ? (pending.optional || pending.selectedCount >= pending.remaining)
                          : pending.optional) {
            Action c;
            c.type = ActionType::CONFIRM;
            actions.push_back(c);
        }
    }
    if (pending.op == ChoiceOp::NONE) {
    Action end;
    end.type = ActionType::END_TURN;
    actions.push_back(end);
    for (int i = 0; i < handCount; ++i) {
        const Card &c = hand[i];
        if (!hand_card_playable_now(i)) continue;
        if (card_target_now(c) == TargetType::ENEMY) {
            for (int m = 0; m < monsterCount; ++m) {
                // A dead creature (hp 0, waiting to revive or reattach) is not targetable.
                if (!monsters[m].alive || monsters[m].reviving) continue;
                Action a;
                a.type = ActionType::PLAY_CARD;
                a.hand = static_cast<std::uint8_t>(i);
                a.target = static_cast<std::uint8_t>(m);
                actions.push_back(a);
            }
        } else {
            Action a;
            a.type = ActionType::PLAY_CARD;
            a.hand = static_cast<std::uint8_t>(i);
            a.target = 0;
            actions.push_back(a);
        }
    }
    }
    for (int i = 0; i < potionSlots; ++i) {
        if (potions[i] && !potion_action_queued(i) && player.hp > 0) {
            Action discard;
            discard.type = ActionType::DISCARD_POTION;
            discard.hand = static_cast<std::uint8_t>(i);
            actions.push_back(discard);
        }
        if (!can_use_potion(i)) continue;
        const PotionDef &d = potion_def(static_cast<PotionId>(potions[i]));
        if (d.target == PotionTarget::ANY_ENEMY) {
            for (int m = 0; m < monsterCount; ++m) {
                // A dead creature (hp 0, waiting to revive or reattach) is not targetable.
                if (!monsters[m].alive || monsters[m].reviving) continue;
                Action a;
                a.type = ActionType::USE_POTION;
                a.hand = static_cast<std::uint8_t>(i);
                a.target = static_cast<std::uint8_t>(m);
                actions.push_back(a);
            }
        } else {
            Action a;
            a.type = ActionType::USE_POTION;
            a.hand = static_cast<std::uint8_t>(i);
            actions.push_back(a);
        }
    }
    return actions;
}

bool BattleContext::step(const Action &action) {
    struct ClearReservations {
        BattleContext &battle;
        ~ClearReservations() { battle.clear_card_uid_reservations(); }
    } clearReservations{*this};
    const bool ok = step_action(action);
    // Selectors opened outside the play loop (turn flow, potions, relics) use
    // the same CardSelectCmd shortcut as those inside it.
    if (ok) {
        settle_forced_choices();
        drain_potion_actions();
    }
    return ok;
}

bool BattleContext::step_action(const Action &action) {
    if (outcome != Outcome::UNDECIDED) return false;
    if (action.type == ActionType::USE_POTION || action.type == ActionType::DISCARD_POTION) {
        if (action.hand >= potionSlots || !potions[action.hand] || player.hp <= 0 ||
            potion_action_queued(action.hand)) return false;
        if (action.type == ActionType::USE_POTION) {
            if (!can_use_potion(action.hand)) return false;
            const PotionDef &d = potion_def(static_cast<PotionId>(potions[action.hand]));
            if (d.target == PotionTarget::ANY_ENEMY &&
                (action.target >= monsterCount || !monsters[action.target].alive ||
                 monsters[action.target].reviving)) return false;
        }
        if (pending.op != ChoiceOp::NONE) {
            if (queuedPotionActionCount >= MAX_POTIONS) return false;
            queuedPotionActions[queuedPotionActionCount++] = action;
        } else if (action.type == ActionType::DISCARD_POTION) {
            potion_remove_at(potions, potionSlots, potionCount, action.hand);
            relics_potion_discarded(*this);
        } else use_potion(action.hand, action.target);
        return true;
    }
    if (pending.op != ChoiceOp::NONE) {
        if (action.type == ActionType::CHOOSE) {
            const bool exists = [&] {
                for (int i = 0; i < pending.count; ++i) if (pending.cards[i].uid == action.uid) return true;
                return false;
            }();
            if (!exists) return false;
            if (pending.pile == ChoicePile::HAND) {
                // NPlayerHand.SimpleSelect / UpgradeSelect: clicks only change
                // the selected set. At capacity a new pick replaces the last.
                for (int i = 0; i < pending.selectedCount; ++i) {
                    if (pending.selectedUids[i] != action.uid) continue;
                    for (int j = i + 1; j < pending.selectedCount; ++j)
                        pending.selectedUids[j - 1] = pending.selectedUids[j];
                    pending.selectedUids[--pending.selectedCount] = 0;
                    return true;
                }
                const int maxSelect = std::min(MAX_HAND, std::min(pending.remaining, pending.count));
                if (maxSelect <= 0) return false;
                if (pending.selectedCount >= maxSelect) --pending.selectedCount;
                pending.selectedUids[pending.selectedCount++] = action.uid;
                return true;
            }
            resolve_choice(action.uid);
            regent_take_end_turn_request(*this);
            return true;
        }
        if (action.type == ActionType::CONFIRM) {
            if (pending.pile == ChoicePile::HAND) {
                if (!pending.optional && pending.selectedCount < pending.remaining) return false;
                const int count = pending.selectedCount;
                int uids[MAX_HAND]{};
                std::copy(pending.selectedUids, pending.selectedUids + count, uids);
                std::fill(std::begin(pending.selectedUids), std::end(pending.selectedUids), 0);
                pending.selectedCount = 0;
                pending.remaining = count;
                if(pending.op==ChoiceOp::EXHAUST)confirm_exhaust_choice(uids,count);
                else {
                    for (int i = 0; i < count; ++i) resolve_choice(static_cast<std::uint16_t>(uids[i]));
                    if (!count) maybe_finish_pending();
                }
            } else {
                if (!pending.optional) return false;
                pending.remaining = 0;
                maybe_finish_pending();
            }
            regent_take_end_turn_request(*this);
            return true;
        }
        return false;
    }
    if (action.type == ActionType::END_TURN) {
        end_player_turn();
        return true;
    }
    if (action.type == ActionType::PLAY_CARD) {
        if (action.hand >= handCount) return false;
        if (normality_blocks(*this)) return false;
        const Card &c = hand[action.hand];
        if (!card_is_playable(c) || !character_playable(*this, c)) return false;
        if (enthralled_blocks(*this, c)) return false;
        if (c.id == CardId::CLASH) {
            for (int i = 0; i < handCount; ++i) {
                if (!card_is_attack(hand[i])) return false;
            }
        }
        if (turn_affliction(c) == 1 && cardsPlayedThisTurn > 0) return false;
        if (turn_affliction(c) == 3) return false;
        if (hook_blocks_play(c)) return false;
        if (card_target_now(c) == TargetType::ENEMY) {
            if (action.target >= monsterCount || !monsters[action.target].alive) return false;
        }
        const bool played = play_card(action.hand, action.target);
        // Void Form's PlayerCmd.EndTurn takes effect once the play has drained.
        if (played) regent_take_end_turn_request(*this);
        return played;
    }
    return false;
}

// EnergyCost.GetWithModifiers(All): local modifiers (card_cost) followed by
// Hook.ModifyEnergyCostInCombat. X-cost cards are not modified (-1 kept apart
// from Corruption, which play_card spends as all energy anyway).
int BattleContext::energy_cost_in_combat(const Card &card) const {
    auto &self = const_cast<BattleContext &>(*this);
    int cost = card_cost(card);
    const bool xCostCard = cost < 0;
    if (!xCostCard && card_is_power(card) && cost > 0 && player_power(PowerId::CURIOUS) > 0)
        cost = std::max(0, cost - player_power(PowerId::CURIOUS));
    // SpikedGauntlets.TryModifyEnergyCostInCombat: every Power costs 1 more (0-cost too).
    if (!xCostCard && relic_has(self, RelicId::SPIKED_GAUNTLETS) && card_is_power(card)) ++cost;
    // TangledPower.TryModifyEnergyCostInCombat: Entangled cards cost Amount more
    // (X costs are resolved before modifiers).
    if (!xCostCard && turn_affliction(card) == 2) cost += player_power(PowerId::TANGLED);
    if (!xCostCard) cost = necrobinder_resolved_cost(self, card, cost);
    // CorruptionPower / FreeAttackPower.TryModifyEnergyCostInCombatLate run after every ordinary
    // modifier (Tangled, Spiked Gauntlets). X costs still spend all energy (GetAmountToSpend).
    if (!xCostCard && ((player_power(PowerId::CORRUPTION) > 0 && card_is_skill(card)) ||
                       (player_power(PowerId::FREE_ATTACK) > 0 && card_is_attack(card)) ||
                       (player_power(PowerId::FREE_SKILL) > 0 && card_is_skill(card)) ||
                       (player_power(PowerId::FREE_POWER) > 0 && card_is_power(card)))) cost = 0;
    // BrilliantScarf.TryModifyEnergyCostInCombatLate: the 5th manual play is free after
    // every ordinary modifier (Spiked Gauntlets, Tangled, ...). X costs spend all energy.
    if (!xCostCard && relic_has(self, RelicId::BRILLIANT_SCARF) && manualCardsPlayedThisTurn == 4) cost = 0;
    // GetAmountToSpend special-cases CostsX before any modifier.
    if (!xCostCard && cost > 0 && regent_void_form_free(self, card)) cost = 0;
    return xCostCard && cost != 0 ? -1 : cost;
}

bool BattleContext::hand_card_playable_now(int handIdx) const {
    if (handIdx < 0 || handIdx >= handCount) return false;
    auto &self = const_cast<BattleContext &>(*this);
    if (normality_blocks(self)) return false;
    const Card &c = hand[handIdx];
    if (!card_is_playable(c) || !character_playable(self, c)) return false;
    if (enthralled_blocks(self, c)) return false;
    if (c.id == CardId::CLASH) {
        for (int j = 0; j < handCount; ++j) if (!card_is_attack(hand[j])) return false;
    }
    // RingingPower / SmoggyPower.ShouldPlay act on the afflicted cards only.
    if (turn_affliction(c) == 1 && cardsPlayedThisTurn > 0) return false;
    if (turn_affliction(c) == 3) return false;
    if (self.hook_blocks_play(c)) return false;
    if (relic_has(self, RelicId::VELVET_CHOKER) && cardsPlayedThisTurn >= 6) return false;
    // Same resolved cost as the play itself (one source of truth for every modifier).
    if (energy_cost_in_combat(c) > player.energy) return false;
    // PlayerCombatState.HasEnoughResourcesFor: StarCostTooHigh.
    if (regent_star_cost(self, c) > regent.stars) return false;
    if (self.card_target_now(c) == TargetType::ENEMY) {
        for (int m = 0; m < monsterCount; ++m)
            if (monsters[m].alive && !monsters[m].reviving) return true;  // a dead/reviving creature is not targetable
        return false;
    }
    return true;
}

// WhisperingEarring.AfterAutoPrePlayPhaseEnteredLate: on turn 1, up to 13 times, the first
// hand card that CanPlay() pays its resources and auto-plays (AnyEnemy -> the first hittable
// enemy); every selection meanwhile goes through VakuuCardSelector (first maxSelect options).
void BattleContext::whispering_earring_auto_play() {
    if (turn != 1 || !relic_has(*this, RelicId::WHISPERING_EARRING)) return;
    vakuuSelecting = true;
    for (int played = 0; played < 13 && outcome == Outcome::UNDECIDED; ++played) {
        if (pending.op != ChoiceOp::NONE || activePlay.active || autoPlayQueueCount) break;
        int idx = -1;
        for (int i = 0; i < handCount && idx < 0; ++i) if (hand_card_playable_now(i)) idx = i;
        if (idx < 0) break;
        const Card card = hand[idx];
        const bool xCostCard = card_cost(card) < 0;
        const int cost = energy_cost_in_combat(card);
        const int spend = xCostCard ? player.energy : std::max(0, cost);
        int target = -1;
        if (card_target_now(card) == TargetType::ENEMY) {
            int order[MAX_MONSTERS];
            const int total = enemy_order(order);
            for (int k = 0; k < total && target < 0; ++k)
                if (monsters[order[k]].alive && !monsters[order[k]].reviving) target = order[k];
        }
        remove_at(hand, handCount, idx);
        player.energy -= spend;  // CardModel.SpendResources
        regent_spend_energy(*this, spend);
        regent_spend_stars(*this, std::max(0, regent_star_cost(*this, card)));
        if (outcome != Outcome::UNDECIDED) break;
        if (autoPlayQueueCount >= MAX_PILE) throw std::overflow_error("Automatic play queue capacity exhausted");
        auto &task = autoPlayQueue[autoPlayQueueCount++];
        task = AutoPlayRequest{};
        task.card = card; task.ownerDepth = -1; task.target = target;
        task.xOverride = xCostCard ? spend + (relic_has(*this, RelicId::CHEMICAL_X) ? 2 : 0) : -1;
        if (!runningPlayLoop && !runningConfirmedExhaust && !resolvingCard) run_active_play();
        settle_forced_choices();
    }
    vakuuSelecting = false;
}

bool BattleContext::play_card(int handIdx, int target) {
    if (handIdx < 0 || handIdx >= handCount) return false;
    if (normality_blocks(*this)) return false;
    Card card = hand[handIdx];
    if (!character_playable(*this, card)) return false;
    if (enthralled_blocks(*this, card)) return false;
    if (card.id == CardId::CLASH) {
        for (int i = 0; i < handCount; ++i) {
            if (!card_is_attack(hand[i])) return false;
        }
    }
    const bool xCostCard = card_cost(card) < 0;
    const int cost = energy_cost_in_combat(card);
    const int starCost = regent_star_cost(*this, card);
    if (starCost > regent.stars) return false;
    if (turn_affliction(card) == 1 && cardsPlayedThisTurn > 0) return false;
    if (turn_affliction(card) == 3) return false;
    if (hook_blocks_play(card)) return false;
    if (relic_has(*this, RelicId::VELVET_CHOKER) && cardsPlayedThisTurn >= 6) return false;
    int x = xCostCard ? player.energy : 0;
    if (xCostCard && relic_has(*this, RelicId::CHEMICAL_X)) x += 2;
    const int spend = xCostCard ? player.energy : cost;
    if (spend > player.energy) return false;

    player.energy -= spend;
    xCost = x;
    remove_at(hand, handCount, handIdx);
    returnToHand = false;
    // CardModel.SpendResources: energy first (AfterEnergySpent), then stars
    // (AfterStarsSpent), all before the play's BeforeCardPlayed hooks.
    regent_spend_energy(*this, spend);
    const int starsSpent = std::max(0, starCost);
    regent_spend_stars(*this, starsSpent);
    if (outcome != Outcome::UNDECIDED) return true;
    begin_play(card, target, false, false, spend, starsSpent);
    return true;
}

void BattleContext::begin_play(const Card &cardIn, int target, bool autoPlay, bool forceExhaust,
                               int energySpent, int starsSpent) {
    // SurroundedPower.BeforeCardPlayed turns only toward CardPlay.Target, which is null for
    // RandomEnemy cards (their targets are rolled inside OnPlay).
    if (card_target_now(cardIn) == TargetType::ENEMY) {
        face_surrounded_target(target);
    }
    activePlay = ActivePlay();
    activePlay.active = true;
    activePlay.card = cardIn;
    activePlay.target = target;
    activePlay.autoPlay = autoPlay;
    activePlay.forceExhaust = forceExhaust;
    activePlay.dupe = nextPlayIsDupe;
    nextPlayIsDupe = false;
    activePlay.energySpent = energySpent;
    activePlay.starsSpent = starsSpent;
    // CardModel.ResolveStarXValue reads LastStarsSpent.
    activePlay.starX = starsSpent;
    Card &card = activePlay.card;
    // NostalgiaPower decides the result pile once, before any play iteration
    // (CardModel.OnPlayWrapper).  Only cards that would land in the discard
    // pile are redirected; Exhaust/Power results are never overridden.
    // GetResultLocationForCardPlay: Particle Wall lands in hand and Shining Strike on top of the
    // draw pile instead of the discard pile, so the Discard-only modifiers below skip them.
    const bool toDiscard = !activePlay.dupe && !card_is_power(card) && !forceExhaust && !card_exhausts(*this, card);
    const bool discardResult = toDiscard && card.id != CardId::PARTICLE_WALL && card.id != CardId::SHINING_STRIKE;
    if (toDiscard && card.id == CardId::SHINING_STRIKE) activePlay.resultsToDraw = true;
    // GetResultLocationForCardPlay / ModifyCardPlayResultLocation (Corruption) run once,
    // before OnPlay: a card that loses Exhaust during the play (Razor Tooth upgrading
    // Discovery, Secret Weapon, ...) is still exhausted, and one that gains it is not.
    if (!activePlay.dupe && !card_is_power(card) && card_exhausts(*this, card)) activePlay.forceExhaust = true;
    if (player_power(PowerId::NOSTALGIA) > 0 && (card_is_attack(card) || card_is_skill(card)) && discardResult &&
        attackSkillPlaysThisTurn < player_power(PowerId::NOSTALGIA)) {
        activePlay.resultsToDraw = true;
    }
    // ReboundPower: the next card whose result pile is Discard goes on top of the draw pile
    // instead, one stack per card. Decided before OnPlay, so a Rebound cannot catch itself.
    if (!activePlay.resultsToDraw && player_power(PowerId::REBOUND) > 0 && discardResult) {
        activePlay.resultsToDraw = true;
        add_player_power(PowerId::REBOUND, -1);
    }
    activePlay.playCount = generate_play_count(card);
    run_active_play();
}

int BattleContext::generate_play_count(const Card &card) {
    // CardModel.GeneratePlayCount also runs for DrumOfBattle's exhaust effect.
    int plays = 1 + card.replay + card.bonusReplay;
    if (card.enchantment == EnchantmentId::SPIRAL ||
        (card.enchantment == EnchantmentId::GLAM && !card.enchantmentDisabled)) ++plays;
    if (card_is_attack(card) && player_power(PowerId::ONE_TWO_PUNCH) > 0) {
        plays += 1;
        add_player_power(PowerId::ONE_TWO_PUNCH, -1);
    }
    if (player_power(PowerId::DUPLICATION) > 0) {
        plays += 1;
        add_player_power(PowerId::DUPLICATION, -1);
    }
    if (relic_has(*this, RelicId::THROWING_AXE) && relic_aux(*this, RelicId::THROWING_AXE) == 0) {
        plays += 1;
        relic_aux_set(*this, RelicId::THROWING_AXE, 1);
    }
    // Hook.ModifyCardPlayCount: Burst, Echo Form, Signal Boost.
    plays += silent_extra_play_count(*this, card);
    plays = defect_modify_play_count(*this, card, plays);
    return plays > 0 ? plays : 1;
}

namespace {
// CardSelectCmd (FromHand / FromCombatPile / FromSimpleGrid ...): when the
// selection is mandatory and there are no more candidates than MinSelect, the
// native game takes every candidate without asking. Choose-a-card screens
// (OFFER) have no such shortcut. Returns true if the choice was taken.
bool auto_select_forced_choice(BattleContext &b) {
    const PendingChoice &p = b.pending;
    // VakuuCardSelector.GetSelectedCards: options.Take(maxSelect), optional or not.
    const bool vakuu = b.vakuuSelecting && p.op != ChoiceOp::NONE && !p.selectedCount && p.count > 0;
    if (!vakuu && (p.op == ChoiceOp::NONE || p.optional || p.selectedCount || p.pile == ChoicePile::OFFER ||
        p.count <= 0 || p.count > p.remaining)) return false;
    std::uint16_t uids[MAX_PILE];
    int n = 0;
    auto offered = [&](std::uint16_t uid) {
        for (int k = 0; k < p.count; ++k) if (p.cards[k].uid == uid) return true;
        return false;
    };
    // Native returns the pile's own order; the draw pile lists top first.
    if (p.pile == ChoicePile::DRAW) {
        for (int i = b.drawCount - 1; i >= 0 && n < MAX_PILE; --i)
            if (offered(b.draw[i].uid)) uids[n++] = b.draw[i].uid;
    }
    if (n != p.count) {
        n = 0;
        for (int k = 0; k < p.count; ++k) uids[n++] = p.cards[k].uid;
    }
    if (vakuu) n = std::min(n, std::max(0, static_cast<int>(p.remaining)));
    if (vakuu && n == 0) return false;
    const ChoiceOp op = p.op;
    if(op==ChoiceOp::EXHAUST && p.pile==ChoicePile::HAND) {
        int selected[MAX_HAND];for(int i=0;i<n;++i)selected[i]=uids[i];
        b.confirm_exhaust_choice(selected,n);return true;
    }
    for (int i = 0; i < n; ++i) {
        // Stop if this selection closed or a different one opened meanwhile.
        if (b.pending.op != op || !offered(uids[i])) break;
        b.resolve_choice(uids[i]);
    }
    return true;
}
}  // namespace

void BattleContext::settle_forced_choices() {
    for (int guard = 0; guard < 4 * MAX_PILE; ++guard) {
        if (outcome != Outcome::UNDECIDED || pending.op == ChoiceOp::NONE) return;
        if (!auto_select_forced_choice(*this)) return;
        regent_take_end_turn_request(*this);
    }
}

void BattleContext::run_active_play() {
    if(runningPlayLoop)return;
    struct LoopGuard { bool &flag; LoopGuard(bool &f):flag(f){flag=true;} ~LoopGuard(){flag=false;} } guard(runningPlayLoop);
    while (activePlay.active || suspendedPlayCount || autoPlayQueueCount || confirmedExhaustCount) {
        // A selector inside OnPlay suspends the frame until it is resolved.
        if (pending.op != ChoiceOp::NONE) {
            if (auto_select_forced_choice(*this)) continue;
            return;
        }
        if(!activePlay.active)restore_suspended_play();
        if(outcome!=Outcome::UNDECIDED)autoPlayQueueCount=0;
        if(pendingDrawRemainder>0) {
            const int count=pendingDrawRemainder;pendingDrawRemainder=0;draw_cards(count);
            if(pending.op!=ChoiceOp::NONE)continue;
        }
        if(start_queued_auto_play())continue;
        if(confirmedExhaustCount && confirmedExhaustChoices[confirmedExhaustCount-1].ownerDepth==
           (activePlay.active?suspendedPlayCount:-1)) {
            resume_confirmed_exhaust_choices();
            if(pending.op!=ChoiceOp::NONE || autoPlayQueueCount)continue;
            if(confirmedExhaustCount && confirmedExhaustChoices[confirmedExhaustCount-1].ownerDepth==
               (activePlay.active?suspendedPlayCount:-1))return;
        }
        if(!activePlay.active)break;
        if (activePlay.awaitingAfter) {
            if(!silent_resume_effect(*this) || !necrobinder_resume_effect(*this) ||
               !defect_resume_effect(*this,activePlay) || !regent_resume_effect(*this)) {
                if(pending.op!=ChoiceOp::NONE)continue;
                continue;
            }
            if(autoPlayQueueCount && start_queued_auto_play())continue;
            Card &card = activePlay.card;
            if (activePlay.swiftAwaitingDraw) {
                activePlay.swiftAwaitingDraw = false;
                card.enchantmentDisabled = true;
            } else if (!card.enchantmentDisabled) {
                if (card.enchantment == EnchantmentId::SOWN) {
                    player.energy += card.enchantmentAmount;
                    card.enchantmentDisabled = true;
                } else if (card.enchantment == EnchantmentId::SWIFT) {
                    activePlay.swiftAwaitingDraw = true;
                    draw_cards(card.enchantmentAmount);
                    if (pending.op != ChoiceOp::NONE) continue;
                    activePlay.swiftAwaitingDraw = false;
                    activePlay.card.enchantmentDisabled = true;
                } else if (card.enchantment == EnchantmentId::VIGOROUS ||
                           card.enchantment == EnchantmentId::GLAM) {
                    card.enchantmentDisabled = true;
                }
            }
            if(card.enchantment == EnchantmentId::ADROIT) gain_block(card.enchantmentAmount,true,true);
            if(card.enchantment == EnchantmentId::MOMENTUM) card.momentumExtraDamage += card.enchantmentAmount;
            // Goopy.AfterCardPlayed: Amount++ on this card and on its DeckVersion.
            if(card.enchantment == EnchantmentId::GOOPY) {
                if(card.enchantmentAmount < 32767) ++card.enchantmentAmount;
                record_goopy_growth(card.uid);
            }
            // Corrupted.OnPlay (every play, after the card's own effect): 2
            // unblockable, unpowered damage to the owner.
            if (card.enchantment == EnchantmentId::CORRUPTED) damage_player(2, true);
            activePlay.awaitingAfter = false;
            after_card_played(activePlay.card);
            continue;
        }
        if (activePlay.nextPlay >= activePlay.playCount ||
            outcome != Outcome::UNDECIDED) {
            finish_active_play();
            relics_check_empty_hand(*this);
            continue;
        }
        Card &card = activePlay.card;
        const int target = activePlay.target;
        ++activePlay.nextPlay;
        // CardPlayStartedEntry (Echo Form, One For All bookkeeping).
        defect_play_started(*this, card, activePlay.energySpent, activePlay.nextPlay == 1);
        // Each play iteration is one CardPlay: history counters and
        // Before/AfterCardPlayed hooks run per iteration (CardModel.cs loop).
        ++cardsPlayedThisTurn;
        if (player_power(PowerId::SLOTH) > 0) ++slothCardsPlayedThisTurn;
        ++cardsPlayedThisCombat;
        // ChainsOfBindingPower.BeforeCardPlayed: a non-dupe Bound card was played.
        if (card.bound && !activePlay.dupe && player_power(PowerId::CHAINS_OF_BINDING) > 0) boundCardPlayed = true;
        if (card_is_attack(card)) {
            // Stomp listens to BeforeCardPlayed from every combat pile.
            Card *piles[] = {hand, draw, discard, exhaust, playPile, returnNextTurn};
            const int counts[] = {handCount, drawCount, discardCount, exhaustCount,
                                  playCount, returnNextTurnCount};
            for (int p = 0; p < 6; ++p) {
                for (int i = 0; i < counts[p]; ++i) {
                    Card &stomp = piles[p][i];
                    // Stomp.BeforeCardPlayed: EnergyCost.AddThisTurn(-1).
                    if (stomp.id == CardId::STOMP && stomp.costForTurn >= 0)
                        card_modify_cost(stomp, -1, false, 2);
                }
            }
            ++attacksPlayedThisTurn;
            ++attacksPlayedThisCombat;
            // FreeAttackPower.BeforeCardPlayed: every play iteration of an Attack, auto-plays too.
            if (player_power(PowerId::FREE_ATTACK) > 0) add_player_power(PowerId::FREE_ATTACK, -1);
            // JugglingPower.BeforeCardPlayed: on the third Attack this turn, clones go to hand
            // before the card resolves.
            if (attacksPlayedThisTurn == 3) {
                for (int n = 0; n < player_power(PowerId::JUGGLING); ++n) {
                    Card copy = card;
                    copy.uid = require_card_uid();
                    add_card_to_hand(copy);
                    notify_card_generated(copy);
                }
            }
        }
        if (card_is_skill(card)) {
            ++skillsPlayedThisTurn;
            ++skillsPlayedThisCombat;
            // FreeSkillPower.BeforeCardPlayed: every play iteration of a Skill.
            if (player_power(PowerId::FREE_SKILL) > 0) add_player_power(PowerId::FREE_SKILL, -1);
        }
        if (card_is_attack(card) || card_is_skill(card)) {
            ++attackSkillPlaysThisTurn;
            if (playedThisTurnCount < MAX_PILE) playedThisTurn[playedThisTurnCount++] = card.uid;
        }
        blockGainEntriesThisPlay = 0;
        silent_before_card_played(*this,card);
        necrobinder_before_card_played(*this,card);
        defect_before_card_played(*this,activePlay);
        regent_before_card_played(*this);
        relics_card_about_to_play(*this, card);
        resolvingCard = true;
        play_card_effect(card, target);
        resolvingCard = false;
        activePlay.awaitingAfter = true;
        if (pending.op != ChoiceOp::NONE) continue;  // resume after the choice
    }
}

void BattleContext::finish_active_play() {
    const Card card = activePlay.card;
    const bool exhaustIt = activePlay.forceExhaust;
    const bool toDraw = activePlay.resultsToDraw;
    const int energySpent = activePlay.energySpent;
    const bool dupe = activePlay.dupe;
    activePlay = ActivePlay();
    if (outcome != Outcome::UNDECIDED) {
        // The battle ended while the card was resolving; still move the one
        // source entity exactly once.  A card already queued for next turn
        // (Bolas) must not also appear in the discard pile.
        relics_play_interrupted(*this);
        if (returnToHand) {
            returnToHand = false;
            return;
        }
        move_to_discard(card);
        return;
    }
    if (card_is_power(card)) {
        // Power cards are removed from combat (PileType.None).
        return;
    }
    if (returnToHand) {
        returnToHand = false;
        return;  // already queued in returnNextTurn
    }
    Card played = card;
    // Razor Tooth upgrades in Hook.AfterCardPlayed, once per play iteration (relics_card_played).
    // EnergyCost.AfterCardPlayedCleanup happens once, after all plays.
    card_restore_cost(played);
    card_clear_cost_modifiers(played,4);
    // FeralPower.ModifyCardPlayResultLocation: a 0-energy attack returns to
    // the hand, overriding Exhaust as well.
    if (defect_returns_to_hand(*this, played, energySpent, dupe)) {
        add_card_to_hand(played);
        return;
    }
    // NostalgiaPower's result-pile modification (decided at play start).
    if (toDraw) {
        add_card_to_draw_top(played);
        return;
    }
    if (!dupe && played.id == CardId::PARTICLE_WALL && !exhaustIt) {
        add_card_to_hand(played);
        return;
    }
    // The result pile was fixed before the play (begin_play).
    if (exhaustIt) move_to_exhaust(played);
    else move_to_discard(played);
    check_outcome();
}

void BattleContext::after_card_played(const Card &card) {
    if(!activePlay.autoPlay)++manualCardsPlayedThisTurn;
    ++cardsFinishedThisCombat;
    if (outcome != Outcome::UNDECIDED) {
        for (int i = 0; i < monsterCount; ++i)
            if (monsters[i].id == MonsterId::LOUSE_PROGENITOR &&
                static_cast<std::uint16_t>(monsters[i].aux[0]) == card.uid)
                monsters[i].aux[0] = 0;
        return;
    }
    // RupturePower.AfterCardPlayed: strength accrued during this card's OnPlay
    // is granted now, per play iteration.
    if (pendingRupture != 0) {
        add_player_power(PowerId::STRENGTH, pendingRupture);
        pendingRupture = 0;
    }
    // GalvanicPower.AfterCardPlayed: the owner takes the Galvanic amount after playing
    // the afflicted Power card. ValueProp.Unpowered | Move, no Unblockable: block
    // absorbs it; no card source, so Rupture triggers at once.
    if (card.galvanized > 0) {
        damage_player(card.galvanized, false, false, false);
        if (outcome != Outcome::UNDECIDED) return;
    }
    {
        Card hooked = card;
        silent_after_card_played(*this, hooked);
        necrobinder_after_card_played(*this, hooked);
        defect_after_card_played(*this, activePlay);
        regent_after_card_played(*this);
        if (outcome != Outcome::UNDECIDED) return;
    }
    if (card_is_attack(card)) {
        if (player_power(PowerId::RAGE) > 0)
            gain_block(player_power(PowerId::RAGE), false, false);
        if (player_power(PowerId::CALAMITY) > 0) {
            // CalamityPower: GetForCombat(character Attacks, Amount); the cards are not free.
            CardId options[static_cast<int>(CardId::COUNT)];
            const int optionCount = combat_card_options(characterPool, options, static_cast<int>(CardType::ATTACK));
            for (int n = 0; n < player_power(PowerId::CALAMITY) && optionCount > 0; ++n) {
                const Card generated = next_for_combat(options, optionCount);
                add_card_to_hand(generated);
                notify_card_generated(generated);
            }
        }
    }
    if (card_is_skill(card) && player_power(PowerId::SMOGGY) > 0) skillsLocked = true;
    if (player_power(PowerId::TENDER) > 0) {
        ++tenderCardsPlayedThisTurn;
        add_player_power(PowerId::STRENGTH, -1);
        add_player_power(PowerId::DEXTERITY, -1);
    }
    for (int i = 0; i < panacheCount && outcome == Outcome::UNDECIDED; ++i) {
        if (!panachePrimed[i]) {
            panachePrimed[i] = true;
            continue;
        }
        if (--panacheLeft[i] <= 0) {
            attack_all(panacheDamage[i], 1, false);
            panacheLeft[i] = 5;
        }
    }
    // Hook.AfterCardPlayed listener order: the player's powers (above), the player's relics, then
    // enemy powers (below). v29; relics used to run before the player's powers.
    if (outcome == Outcome::UNDECIDED) relics_card_played(*this, card);
    // VitalSparkPower.AfterCardPlayed: a Tainted card applies TaintedPower(Amount).
    if (card.tainted > 0) {
        for (int i = 0; i < monsterCount; ++i) {
            const int spark = monsters[i].power[static_cast<int>(PowerId::VITAL_SPARK)];
            if (monsters[i].alive && spark > 0) { add_player_power(PowerId::TAINTED, spark); break; }
        }
    }
    // CurlUpPower.AfterCardPlayed: one block gain after all hits of the source
    // card. A nested unrelated card must not settle its parent's pending curl.
    for (int i = 0; i < monsterCount; ++i) {
        Monster &m = monsters[i];
        if (m.id == MonsterId::LOUSE_PROGENITOR && m.aux[0] != 0 &&
            static_cast<std::uint16_t>(m.aux[0]) == card.uid) {
            m.aux[0] = 0;
            if (m.alive && !m.reviving && m.power[static_cast<int>(PowerId::CURL_UP)] > 0) {
                m.block += m.power[static_cast<int>(PowerId::CURL_UP)];
                m.power[static_cast<int>(PowerId::CURL_UP)] = 0;
            }
        }
    }
    // SlowPower.AfterCardPlayed counts every card the player plays this turn.
    for (int i = 0; i < monsterCount; ++i) {
        if (monsters[i].alive && monsters[i].power[static_cast<int>(PowerId::SLOW)] > 0) {
            ++monsters[i].slowCardsThisTurn;
        }
    }
    // EnragePower.AfterCardPlayed: a Skill played by the player grants Strength.
    if (card_is_skill(card)) {
        for (int i = 0; i < monsterCount; ++i) {
            if (monsters[i].alive && monsters[i].power[static_cast<int>(PowerId::ENRAGE)] > 0) {
                add_monster_power(i, PowerId::STRENGTH,
                                  monsters[i].power[static_cast<int>(PowerId::ENRAGE)]);
            }
        }
    }
    // GigantificationPower.AfterAttack: one stack expires after the AttackCommand.
    if (card_is_attack(card) && player_power(PowerId::GIGANTIFICATION) > 0) {
        add_player_power(PowerId::GIGANTIFICATION, -1);
    }
    if (card_is_attack(card) || card_is_skill(card)) {
        playedAttackOrSkillThisTurn = true;
    }
    // Native WitheringPresence belongs to Aeonglass and targets the player.
    // Its Amount stays 6; the separate, visible CardsLeft counts down per card.
    if (outcome == Outcome::UNDECIDED) {
        for (int i = 0; i < monsterCount; ++i) {
            Monster &owner = monsters[i];
            if (owner.alive && owner.id == MonsterId::AEONGLASS &&
                owner.power[static_cast<int>(PowerId::WITHERING_PRESENCE)] > 0) {
                if (--owner.aux[2] <= 0) {
                    add_withers(*this, 1, true);
                    owner.aux[2] = 6;
                }
            }
        }
    }
    check_outcome();
}

void BattleContext::auto_play_random(const Card &card, bool exhaustIt) {
    auto_play_cards(&card,1,-1,exhaustIt);
}

void BattleContext::auto_play_dupe(const Card &card) {
    nextPlayIsDupe = true;
    auto_play_random(card, false);
    nextPlayIsDupe = false;
}

void BattleContext::auto_play_from_draw(int count, bool forceExhaust) {
    if (outcome != Outcome::UNDECIDED) return;
    Card picks[MAX_PILE];
    int n = 0;
    for (int i = 0; i < count && n < MAX_PILE; ++i) {
        if (drawCount == 0) shuffle_discard_into_draw();
        if (drawCount == 0) break;
        picks[n++] = take_draw_top();
    }
    for (int i = 0; i < n && outcome == Outcome::UNDECIDED; ++i) {
        auto_play_random(picks[i], forceExhaust);
    }
}

void BattleContext::play_card_effect(Card &card, int target) {
    if (ironclad_effect(*this, card, target)) return;
    if (colorless_effect(*this, card, target)) return;
    if (status_effect(*this, card, target)) return;
    if (silent_effect(*this, card, target)) return;
    if (defect_effect(*this, card, target)) return;
    if (necrobinder_effect(*this, card, target)) return;
    if (regent_effect(*this, card, target)) return;
    // generic fallback for plain damage/block cards
    if (card_is_attack(card)) {
        if (card_target(card) == TargetType::ALL_ENEMIES) attack_from_card(card, target, card_damage(card), 1, true);
        else if (card_target(card) == TargetType::RANDOM_ENEMY) {
            const int target = random_alive_monster();
            if (target >= 0) attack_from_card(card, target, card_damage(card));
        }
        else attack_from_card(card, target, card_damage(card));
    } else if (card_block(card) > 0) {
        gain_block(card_block(card), true);
    }
}

TargetType BattleContext::card_target_now(const Card &c) const {
    if (c.id == CardId::SHIV && player_power(PowerId::FAN_OF_KNIVES) > 0) return TargetType::ALL_ENEMIES;
    if (c.id == CardId::SOVEREIGN_BLADE && player_power(PowerId::SEEKING_EDGE) > 0) return TargetType::ALL_ENEMIES;
    return card_target(c);
}

bool BattleContext::card_will_exhaust(const Card &c) const {
    return card_exhausts(*this, c);
}

}  // namespace sts2
