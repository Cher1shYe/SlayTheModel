#!/usr/bin/env bash
# DEVLOG 77 first check on the training machine: correctness first, then speed. About 10-15 minutes.
# Run from the repository root with the training environment active:
#     bash train/scripts/check_devlog77.sh
# Everything goes to check-devlog77.txt; send that file back. Nothing here starts training or
# writes checkpoints (--bench never creates its --run directory).
set -u
OUT=check-devlog77.txt
: > "$OUT"
step() { echo; echo "===== $* =====" | tee -a "$OUT"; }
run() { echo "\$ $*" >> "$OUT"; "$@" 2>&1 | tee -a "$OUT"; echo "[exit ${PIPESTATUS[0]}]" | tee -a "$OUT"; }

step "1. versions (expect FEATURE_VERSION 15)"
run python -c "from spire_rl.sim import sim; from spire_rl import public_obs as p; print(sim.ENGINE_RULESET_ID, p.FEATURE_VERSION)"
run nvidia-smi --query-gpu=name,memory.total,memory.used --format=csv

step "2. new equivalence tests (must all pass before anything else)"
run python -m pytest -q -p no:cacheprovider train/tests/test_collate_packed.py train/tests/test_overlap.py \
    train/tests/test_reachable_map.py train/tests/test_effect_encoding.py train/tests/test_grpo.py train/tests/test_outcome.py -s

step "3. full Python test suite"
run python -m pytest -q -p no:cacheprovider train/tests

step "4a. speed, NEW path (sampling||update in parallel, overlap on, packed collate), micro sweep 128/256/384"
run python -m spire_rl.ppo --run runs/bench --size medium --machine 5090 --bench --bench-micro 128,256,384

step "4b. speed, OLD path for comparison (--no-async --no-overlap --collate unpack, micro 128)"
run python -m spire_rl.ppo --run runs/bench --size medium --machine 5090 --bench --no-async --no-overlap --collate unpack \
    --micro 128 --micro-tokens 16000

step "done"
echo "Send $OUT back. If step 2 failed, do not start training." | tee -a "$OUT"
