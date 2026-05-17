import math
import multiprocessing
import os
import random
import secrets
import statistics
import sys
import threading
import time
from multiprocessing import Pool, Value

# ── Constants ─────────────────────────────────────────────────────────────────

PAD_TYPES = {
     1: 'blank',    2: 'blank',    3: 'blank',    4: 'blank',    5: 'blank',
     6: 'thruster', 7: 'blank',    8: 'rift',      9: 'blank',   10: 'blank',
    11: 'blank',   12: 'thruster', 13: 'blank',   14: 'blank',   15: 'blank',
    16: 'rift',    17: 'blank',   18: 'blocker',  19: 'blank',   20: 'blank',
    21: 'blank',   22: 'thruster', 23: 'blank',   24: 'blank',   25: 'rift',
    26: 'blank',   27: 'blank',   28: 'blocker',  29: 'blank',   30: 'blank',
    31: 'blank',   32: 'blocker',
}

RACER_NAMES = ['Cartethyia', 'Phoebe', 'Augusta', 'Mornye', 'Calcharo', 'Denia',
               'Phrolova', 'Aemeath', 'Hiyuki']

MAX_TURNS           = 100
DEFAULT_SIMULATIONS = 1_000_000
MAX_SIMULATIONS     = 10_000_000

WIN_PROGRESS = 33

# How often each worker updates the shared progress counter (races between updates).
PROGRESS_REPORT_EVERY = 500

# ── Shared progress counter (set by Pool initializer) ─────────────────────────
_PROGRESS_COUNTER: Value = None  # type: ignore


def _init_worker(counter):
    """Pool initializer: inject shared counter as a module-level global."""
    global _PROGRESS_COUNTER
    _PROGRESS_COUNTER = counter


# ── Core simulation ───────────────────────────────────────────────────────────

def simulate_race(selected_names):
    """
    Simulate a single race.
    Returns (winner_name_or_None, turn_count, abbowser_teleported_bool).
    """
    # ── State initialisation ──────────────────────────────────────────────────

    pad    = {n: 1     for n in selected_names}
    looped = {n: False for n in selected_names}

    # Skill state
    cart_bonus_active = False
    cart_skill_used   = False

    # Augusta: aug_move_last=True means Augusta must move absolutely last in the
    # next round she participates in.  It is SET when Augusta's skill triggers
    # (she is at the top of a 2+ stack at her own turn) and CONSUMED at
    # order-build time.  Re-queuing is automatic: if she skips again while the
    # flag is already True, setting it True again is a no-op.
    aug_move_last = False

    mornye_tc       = 1      # incremented each turn Mornye actually moves
    denia_prev_roll = None

    # Aemeath: one-time mid-course teleport when she lands on pad 16.
    aemeath_teleported = False

    # Hiyuki: cumulative +1 movement per Abbowser encounter.
    # Encounter detection is geometric (path-crossing). Each distinct
    # encounter (including post-reset ones) stacks another +1.
    hiyuki_bonus = 0

    # Abbowser — tracked logically at pad 2 but NOT inserted into stacks until
    # turn 3, so racers ignore it in turns 1-2.
    abb_pad             = 2
    abb_active          = False
    abb_has_met_racers  = False   # gate for the separation check
    abbowser_teleported = False

    # Stacks: pad → list[entity], index 0 = bottom, −1 = top
    stacks = {i: [] for i in range(1, 33)}

    init_order = list(selected_names)
    random.shuffle(init_order)
    stacks[1] = init_order[:]

    winner = None

    # ── Helpers ───────────────────────────────────────────────────────────────

    def progress(name):
        return (pad[name] - 1) + (32 if looped[name] else 0)

    def last_place(name):
        """True if *name* has the lowest rank among all selected racers."""
        worst_key  = None
        worst_name = None
        for n in selected_names:
            p  = progress(n)
            sp = stacks[pad[n]].index(n) if n in stacks[pad[n]] else 0
            key = (p, sp)
            if worst_name is None or key < worst_key:
                worst_key  = key
                worst_name = n
        return worst_name == name

    def check_win(name):
        """True if racer has reached or overshot the finish line."""
        return progress(name) >= WIN_PROGRESS

    def clockwise_plus1(p):
        return (p % 32) + 1

    def clockwise_minus1(p):
        return ((p - 2) % 32) + 1

    def remove_from(entity, from_pad):
        try:
            stacks[from_pad].remove(entity)
        except ValueError:
            pass

    def place_on(entity, to_pad):
        """Racers go to top; Abbowser always goes to bottom."""
        if entity == 'Abbowser':
            stacks[to_pad].insert(0, entity)
        else:
            stacks[to_pad].append(entity)

    # ── Pad effect ────────────────────────────────────────────────────────────

    def apply_pad_effect(entity, cur_pad, carried):
        """
        Apply pad effect for entity and carried ones landing on cur_pad.
        Returns (final_pad, win_found).
        """
        nonlocal winner, abb_pad

        pt = PAD_TYPES[cur_pad]

        if pt == 'blank':
            return cur_pad, False

        elif pt == 'thruster':
            new_pad = clockwise_plus1(cur_pad)
            _move_group(entity, carried, cur_pad, new_pad, clockwise=True)
            if entity != 'Abbowser' and check_win(entity):
                winner = entity
                return new_pad, True
            for ce in carried:
                if ce != 'Abbowser' and check_win(ce):
                    winner = ce
                    return new_pad, True
            return apply_pad_effect(entity, new_pad, carried)

        elif pt == 'blocker':
            new_pad = clockwise_minus1(cur_pad)
            _move_group(entity, carried, cur_pad, new_pad, clockwise=True)
            if entity != 'Abbowser' and check_win(entity):
                winner = entity
                return new_pad, True
            for ce in carried:
                if ce != 'Abbowser' and check_win(ce):
                    winner = ce
                    return new_pad, True
            return apply_pad_effect(entity, new_pad, carried)

        elif pt == 'rift':
            random.shuffle(stacks[cur_pad])
            if 'Abbowser' in stacks[cur_pad]:
                stacks[cur_pad].remove('Abbowser')
                stacks[cur_pad].insert(0, 'Abbowser')
            return cur_pad, False

        return cur_pad, False

    # ── Physical group move (no pad effects) ──────────────────────────────────

    def _move_group(entity, carried, from_pad, to_pad, clockwise):
        """
        Physically move entity and carried ones from from_pad to to_pad.
        Updates pad/looped dicts.  Does NOT apply pad effects.
        Loop detection: clockwise crossing of the 32→1 boundary only.
        """
        nonlocal abb_pad

        remove_from(entity, from_pad)
        for ce in carried:
            remove_from(ce, from_pad)

        place_on(entity, to_pad)
        if entity == 'Abbowser':
            abb_pad = to_pad
        else:
            pad[entity] = to_pad
            if clockwise and from_pad == 32 and to_pad == 1 and not looped[entity]:
                looped[entity] = True

        for ce in carried:
            place_on(ce, to_pad)
            if ce != 'Abbowser':
                pad[ce] = to_pad
                if clockwise and entity != 'Abbowser':
                    if from_pad == 32 and to_pad == 1 and not looped[ce]:
                        looped[ce] = True

    # ── Entity movement ───────────────────────────────────────────────────────

    def move_entity(entity, total_moves):
        """Move entity by total_moves steps. Returns True if a winner was found."""
        nonlocal winner, abb_pad

        cur_pad   = abb_pad if entity == 'Abbowser' else pad[entity]
        stack     = stacks[cur_pad]
        is_bottom = len(stack) > 0 and stack[0] == entity
        carried   = list(stack[1:]) if (is_bottom and len(stack) > 1) else []

        if entity == 'Abbowser':
            new_pad   = ((cur_pad - 1 - total_moves) % 32) + 1
            clockwise = False
        else:
            raw       = cur_pad - 1 + total_moves
            new_pad   = (raw % 32) + 1
            clockwise = True
            if raw >= 32 and not looped[entity]:
                looped[entity] = True

        remove_from(entity, cur_pad)
        for ce in carried:
            remove_from(ce, cur_pad)

        place_on(entity, new_pad)
        if entity == 'Abbowser':
            abb_pad = new_pad
        else:
            pad[entity] = new_pad

        for ce in carried:
            place_on(ce, new_pad)
            if ce != 'Abbowser':
                pad[ce] = new_pad
                if clockwise and (cur_pad - 1 + total_moves) >= 32 and not looped[ce]:
                    looped[ce] = True

        # Win check after movement, before pad effect
        if entity != 'Abbowser' and check_win(entity):
            winner = entity
            return True
        for ce in carried:
            if ce != 'Abbowser' and check_win(ce):
                winner = ce
                return True

        _, win_found = apply_pad_effect(entity, new_pad, carried)
        return win_found

    # ── Main race loop ────────────────────────────────────────────────────────

    for turn in range(1, MAX_TURNS + 1):

        aug_in_race = 'Augusta' in selected_names

        # ── Step 1: Abbowser activation ───────────────────────────────────────
        if turn == 3:
            abb_active = True
            stacks[abb_pad].insert(0, 'Abbowser')   # abb_pad == 2

        # ── Step 2: Build move order ──────────────────────────────────────────
        order = list(selected_names)
        if abb_active:
            order.append('Abbowser')

        # FIX (Augusta): aug_move_last only controls turn ORDER here.
        # The actual skip/trigger logic lives inside the entity loop below.
        if aug_in_race and aug_move_last:
            order.remove('Augusta')
            random.shuffle(order)
            order.append('Augusta')
            aug_move_last = False        # flag consumed; may be re-set in loop
        else:
            random.shuffle(order)

        # ── Step 3: Execute each entity's action ─────────────────────────────

        for entity in order:
            if winner:
                break

            # Augusta: skill check happens AT her's OWN TURN, not at
            # global round start.  By this point other racers in this round may
            # already have moved, so the stack state reflects the current moment.
            if entity == 'Augusta' and aug_in_race:
                aug_pad_now   = pad['Augusta']
                aug_stack_now = stacks[aug_pad_now]
                if len(aug_stack_now) >= 2 and aug_stack_now[-1] == 'Augusta':
                    # Skill fires: skip this turn, force Augusta last next round.
                    # If aug_move_last is already True (she was already forced last
                    # this round and skips again) setting True again is harmless —
                    # re-queue is automatic.
                    aug_move_last = True
                    continue              # skip Augusta's movement entirely

            # 3a. Roll dice
            if entity == 'Abbowser':
                dice_roll = random.randint(1, 6)
            elif entity == 'Mornye':
                dice_roll = [3, 2, 1][(mornye_tc - 1) % 3]
            else:
                dice_roll = random.randint(1, 3)

            raw_roll = dice_roll
            modifier = 0

            # 3b. Skill modifiers (between roll and move)
            if entity == 'Cartethyia':
                if cart_bonus_active:
                    modifier += 2

            elif entity == 'Phoebe':
                if random.random() < 0.5:
                    modifier += 1

            elif entity == 'Calcharo':
                if last_place('Calcharo'):
                    modifier += 3

            elif entity == 'Denia':
                prev = denia_prev_roll
                if prev is not None and raw_roll == prev:
                    modifier += 2

            elif entity == 'Phrolova':
                # Skill: +3 if Phrolova is at the BOTTOM of a stack at
                # the start of HER OWN turn (checked here, before moving).
                phr_pad   = pad['Phrolova']
                phr_stack = stacks[phr_pad]
                if len(phr_stack) >= 2 and phr_stack[0] == 'Phrolova':
                    modifier += 3

            elif entity == 'Hiyuki':
                modifier += hiyuki_bonus

            total_moves = dice_roll + modifier

            if entity == 'Denia':
                denia_prev_roll = raw_roll
            elif entity == 'Mornye':
                mornye_tc += 1

            # Snapshot positions BEFORE the move for path-crossing checks.
            _hiyuki_pre = pad.get('Hiyuki') if 'Hiyuki' in selected_names else None
            _abb_pre    = abb_pad

            # 3c & 3d. Move and apply pad effect
            if move_entity(entity, total_moves):
                break

            # 3e. Post-action skill checks

            # Cartethyia: last-place activation check.
            if entity == 'Cartethyia' and not winner:
                if not cart_skill_used and last_place('Cartethyia'):
                    if random.random() < 0.6:
                        cart_bonus_active = True
                        cart_skill_used   = True

            # Aemeath: one-time teleport triggered the FIRST TIME her pad
            # reaches or passes pad 16 (on the first lap) after ANY action
            # — her own move, being carried by another racer, etc.
            if ('Aemeath' in selected_names and not aemeath_teleported
                    and not winner):
                aem_p = pad.get('Aemeath')
                if aem_p is not None and aem_p >= 16 and not looped.get('Aemeath', False):
                    others = [n for n in selected_names if n != 'Aemeath']
                    if others:
                        def _track_dist(target):
                            a, b = pad['Aemeath'], pad[target]
                            return min((b - a) % 32, (a - b) % 32)
                        closest = min(others, key=_track_dist)
                        target_pad = pad[closest]
                        remove_from('Aemeath', pad['Aemeath'])
                        place_on('Aemeath', target_pad)
                        pad['Aemeath'] = target_pad
                        aemeath_teleported = True
                        if check_win('Aemeath'):
                            winner = 'Aemeath'

            # Hiyuki: path-crossing encounter check.
            # An encounter occurs when Hiyuki's clockwise arc or Abbowser's
            # counter-clockwise arc passes through the other's position.
            # Formula: arc from S by N steps (CW) covers pad P iff 0 < (P - S) % 32 <= N
            # For Abbowser's CCW arc from S by N steps covering pad P: 0 < (S - P) % 32 <= N
            if 'Hiyuki' in selected_names and abb_active and not winner:
                hiyuki_p    = pad.get('Hiyuki')
                encountered = False
                if _hiyuki_pre is not None and hiyuki_p != _hiyuki_pre:
                    # Hiyuki moved (own turn or carried CW by another racer)
                    cw_steps = (hiyuki_p - _hiyuki_pre) % 32
                    if cw_steps > 0 and 0 < (_abb_pre - _hiyuki_pre) % 32 <= cw_steps:
                        encountered = True
                if abb_pad != _abb_pre:
                    # Abbowser moved CCW
                    ccw_steps = (_abb_pre - abb_pad) % 32
                    if ccw_steps > 0 and 0 < (_abb_pre - _hiyuki_pre) % 32 <= ccw_steps:
                        encountered = True
                if not encountered and hiyuki_p == abb_pad:
                    # Fallback: same pad after move (e.g. both arrived via pad effects)
                    encountered = True
                if encountered:
                    hiyuki_bonus += 1   # stacks +1 per encounter

        if winner:
            return winner, turn, abbowser_teleported

        # ── Step 4: Post-round checks ─────────────────────────────────────────

        if abb_active:
            if not abb_has_met_racers:
                if any(pad[n] == abb_pad for n in selected_names):
                    abb_has_met_racers = True

            if abb_has_met_racers:
                racer_on_abb = any(pad[n] == abb_pad for n in selected_names)
                if not racer_on_abb:
                    # CCW arc from Abbowser to each racer = (abb_pad - racer_pad) % 32.
                    # > 16 means the racer is more than half the track ahead (CW),
                    # so Abbowser cannot catch them going CCW.
                    separated = all(
                        (abb_pad - pad[n]) % 32 > 16
                        for n in selected_names
                    )
                    if separated:
                        remove_from('Abbowser', abb_pad)
                        abb_pad = 2
                        stacks[2].insert(0, 'Abbowser')
                        abbowser_teleported = True
                        abb_has_met_racers  = False

    return None, MAX_TURNS, abbowser_teleported


# ── Batch worker (module-level for Pool pickling) ─────────────────────────────

def _run_batch(args):
    selected_names, n_sims, seed = args
    random.seed(seed)

    win_counts     = {n: 0 for n in selected_names}
    turn_list      = []
    teleport_count = 0
    unreported     = 0

    for _ in range(n_sims):
        winner, turns, teleported = simulate_race(selected_names)
        if winner:
            win_counts[winner] += 1
        turn_list.append(turns)
        if teleported:
            teleport_count += 1

        unreported += 1
        if unreported >= PROGRESS_REPORT_EVERY:
            if _PROGRESS_COUNTER is not None:
                with _PROGRESS_COUNTER.get_lock():
                    _PROGRESS_COUNTER.value += unreported
            unreported = 0

    if unreported and _PROGRESS_COUNTER is not None:
        with _PROGRESS_COUNTER.get_lock():
            _PROGRESS_COUNTER.value += unreported

    return win_counts, turn_list, teleport_count


# ── Orchestration ─────────────────────────────────────────────────────────────

def run_simulations(selected_names, n_simulations, n_workers):
    batch_size = n_simulations // n_workers
    remainder  = n_simulations % n_workers

    base_seed = secrets.randbits(64)
    batches = []
    for i in range(n_workers):
        size = batch_size + (1 if i < remainder else 0)
        if size > 0:
            batches.append((selected_names, size, base_seed ^ (i * 0xDEAD_BEEF_CAFE_BABE)))

    counter    = multiprocessing.Value('i', 0)
    done_event = threading.Event()

    def poll_progress():
        start = time.time()
        while not done_event.is_set():
            v       = counter.value
            pct     = v / n_simulations
            elapsed = time.time() - start
            if v > 0 and pct < 1.0:
                eta     = elapsed / pct * (1.0 - pct)
                eta_str = f"  ETA {eta:.0f}s"
            else:
                eta_str = ""
            filled = int(40 * pct)
            bar    = '=' * filled + ('>' if filled < 40 else '') + ' ' * max(0, 39 - filled)
            sys.stdout.write(f'\r[{bar}] {pct:5.1%} ({v:,}/{n_simulations:,}){eta_str}   ')
            sys.stdout.flush()
            time.sleep(0.1)

    t = threading.Thread(target=poll_progress, daemon=True)
    t.start()

    win_counts      = {n: 0 for n in selected_names}
    all_turns       = []
    total_teleports = 0

    with Pool(processes=n_workers, initializer=_init_worker, initargs=(counter,)) as pool:
        results = pool.map(_run_batch, batches)

    for wc, turns, tel in results:
        for n in selected_names:
            win_counts[n] += wc[n]
        all_turns.extend(turns)
        total_teleports += tel

    with counter.get_lock():
        counter.value = n_simulations
    time.sleep(0.15)
    done_event.set()
    t.join()

    bar = '=' * 40
    sys.stdout.write(f'\r[{bar}] 100.0% ({n_simulations:,}/{n_simulations:,})   \n')
    sys.stdout.flush()

    return win_counts, all_turns, total_teleports


# ── Results display ───────────────────────────────────────────────────────────

def display_results(win_counts, all_turns, total_teleports, n_simulations, selected_names):
    n = n_simulations
    print(f"\n=== SIMULATION RESULTS ({n:,} races) ===\n")
    print(f"{'RACER':<16} {'WINS':>10}   {'WIN RATE':>8}   {'95% CI'}")
    print('-' * 62)

    ranked = sorted(selected_names, key=lambda x: win_counts[x], reverse=True)
    for name in ranked:
        wins = win_counts[name]
        p    = wins / n if n > 0 else 0
        marg = 1.96 * math.sqrt(p * (1 - p) / n) if n > 0 else 0
        lo   = max(0.0, p - marg)
        hi   = min(1.0, p + marg)
        print(f"{name:<16} {wins:>10,}   {p*100:>7.2f}%   [{lo*100:.2f}% – {hi*100:.2f}%]")

    best      = ranked[0]
    best_rate = win_counts[best] / n * 100 if n > 0 else 0
    print(f"\n=== RECOMMENDATION ===")
    print(f"Best bet: {best.upper()} ({best_rate:.2f}% win probability)")

    valid = [t for t in all_turns if t < MAX_TURNS]
    avg_t = statistics.mean(valid)   if valid else 0
    med_t = statistics.median(valid) if valid else 0
    max_t = max(valid)               if valid else 0
    tel_r = total_teleports / n * 100 if n > 0 else 0

    print(f"\n=== EXPECTED RACE STATISTICS ===")
    print(f"Average turns per race: {avg_t:.1f}")
    print(f"Median turns per race:  {int(med_t)}")
    print(f"Longest race observed:  {max_t} turns")
    print(f"Abbowser teleport rate: {tel_r:.1f}% of races")


# ── CLI entry point ───────────────────────────────────────────────────────────

def prompt_racers():
    print("=== Cubie Derby Championship Simulator ===")
    print("Available racers:")
    for i, name in enumerate(RACER_NAMES, 1):
        print(f"  {i}. {name}")
    print()
    n_total = len(RACER_NAMES)
    while True:
        raw = input("Enter 6 racer numbers (comma-separated):\n> ").strip()
        if not raw:
            # Default: first 6 racers
            return list(RACER_NAMES[:6])
        try:
            choices = [int(x.strip()) for x in raw.split(',')]
        except ValueError:
            print("  ✗ Invalid input — please enter numbers only.")
            continue
        if len(choices) != 6:
            print("  ✗ Exactly 6 racer numbers required.")
            continue
        if len(set(choices)) != 6:
            print("  ✗ Duplicates not allowed.")
            continue
        if not all(1 <= c <= n_total for c in choices):
            print(f"  ✗ Numbers must be between 1 and {n_total}.")
            continue
        return [RACER_NAMES[c - 1] for c in choices]


def prompt_int(prompt_text, default, lo, hi):
    while True:
        raw = input(prompt_text).strip()
        if not raw:
            return default
        try:
            val = int(raw)
        except ValueError:
            print("  ✗ Please enter a whole number.")
            continue
        if not (lo <= val <= hi):
            print(f"  ✗ Value must be between {lo:,} and {hi:,}.")
            continue
        return val


def main():
    selected = prompt_racers()
    print(f"\nSelected: {', '.join(selected)}")

    n_sims = prompt_int(
        f"\nEnter number of simulations [default: {DEFAULT_SIMULATIONS:,}, max: {MAX_SIMULATIONS:,}]:\n> ",
        default=DEFAULT_SIMULATIONS, lo=1, hi=MAX_SIMULATIONS,
    )

    default_workers = os.cpu_count() or 1
    n_workers = prompt_int(
        f"\nEnter number of worker processes [default: {default_workers} (all cores)]:\n> ",
        default=default_workers, lo=1, hi=256,
    )

    print(f"\nRunning {n_sims:,} simulations on {n_workers} worker(s)...")
    win_counts, all_turns, total_teleports = run_simulations(selected, n_sims, n_workers)
    display_results(win_counts, all_turns, total_teleports, n_sims, selected)


if __name__ == '__main__':
    main()