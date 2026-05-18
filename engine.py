"""
engine.py — Race engine, batch worker, and orchestration for CubieDerbySimulator.

Public API:
    run_simulations(selected_names, track, n_simulations, n_workers, use_abbowser)
        → (win_counts, all_turns, total_teleports)

Internal:
    RaceEngine   — physics + one-race simulation
    _run_batch   — module-level worker for multiprocessing.Pool
"""

from __future__ import annotations

import multiprocessing
import os
import random
import secrets
import sys
import threading
import time
from multiprocessing import Pool, Value

from tracks import Track
from racers import RacerState, RaceSnapshot, RACER_REGISTRY

# ── Simulation constants ──────────────────────────────────────────────────────

MAX_TURNS             = 100
DEFAULT_SIMULATIONS   = 1_000_000
MAX_SIMULATIONS       = 10_000_000
PROGRESS_REPORT_EVERY = 500

# ── Shared progress counter (injected by Pool initializer) ────────────────────

_PROGRESS_COUNTER: Value = None   # type: ignore


def _init_worker(counter) -> None:
    global _PROGRESS_COUNTER
    _PROGRESS_COUNTER = counter


# ── Race engine ───────────────────────────────────────────────────────────────

class RaceEngine:
    """
    Executes a single race.

    Parameters
    ----------
    track        : Track dataclass describing pad layout and win condition.
    racer_states : list of freshly-initialised RacerState objects.
    use_abbowser : if False, Abbowser never activates (all teleport counts = 0).
    """

    def __init__(self, track: Track, racer_states: list[RacerState],
                 use_abbowser: bool) -> None:
        self.track        = track
        self.use_abbowser = use_abbowser

        # Build name-keyed dict for O(1) lookups
        self.racer_states: dict[str, RacerState] = {rs.name: rs for rs in racer_states}
        self.selected_names: tuple = tuple(rs.name for rs in racer_states)

        # Stacks: pad → [bottom … top]
        self.stacks: dict[int, list[str]] = {i: [] for i in range(1, track.length + 1)}

        # Abbowser state
        self.abb_pad    = 2
        self.abb_active = False

        # Race outcome
        self.winner: str | None = None
        self.abbowser_teleported = False

    # ── Physics helpers ───────────────────────────────────────────────────────

    def _progress(self, name: str) -> int:
        rs = self.racer_states[name]
        return (rs.pad - 1) + (self.track.length if rs.looped else 0)

    def _last_place(self, name: str) -> bool:
        worst_key  = None
        worst_name = None
        for n in self.selected_names:
            rs  = self.racer_states[n]
            p   = self._progress(n)
            stack = self.stacks.get(rs.pad, [])
            sp  = stack.index(n) if n in stack else 0
            key = (p, sp)
            if worst_name is None or key < worst_key:
                worst_key  = key
                worst_name = n
        return worst_name == name

    def _check_win(self, name: str) -> bool:
        return self._progress(name) >= self.track.win_progress

    def _clockwise_plus1(self, p: int) -> int:
        return (p % self.track.length) + 1

    def _clockwise_minus1(self, p: int) -> int:
        return ((p - 2) % self.track.length) + 1

    def _remove_from(self, entity: str, from_pad: int) -> None:
        try:
            self.stacks[from_pad].remove(entity)
        except ValueError:
            pass

    def _place_on(self, entity: str, to_pad: int) -> None:
        """Racers → top; Abbowser → bottom."""
        if entity == 'Abbowser':
            self.stacks[to_pad].insert(0, entity)
        else:
            self.stacks[to_pad].append(entity)

    def _move_group(self, entity: str, carried: list[str],
                    from_pad: int, to_pad: int, clockwise: bool) -> None:
        """Move entity + carried entities physically (no pad effects)."""
        self._remove_from(entity, from_pad)
        for ce in carried:
            self._remove_from(ce, from_pad)

        self._place_on(entity, to_pad)
        if entity == 'Abbowser':
            self.abb_pad = to_pad
        else:
            rs = self.racer_states[entity]
            rs.pad = to_pad
            if clockwise and from_pad == self.track.length and to_pad == 1 and not rs.looped:
                rs.looped = True

        for ce in carried:
            self._place_on(ce, to_pad)
            if ce != 'Abbowser':
                crs = self.racer_states[ce]
                crs.pad = to_pad
                if clockwise and entity != 'Abbowser':
                    if from_pad == self.track.length and to_pad == 1 and not crs.looped:
                        crs.looped = True

    def _apply_pad_effect(self, entity: str, cur_pad: int,
                          carried: list[str]) -> tuple[int, bool]:
        """
        Apply the effect of landing on cur_pad.
        Returns (final_pad, win_found).
        """
        pt = self.track.pad_types.get(cur_pad, 'blank')

        if pt == 'blank':
            return cur_pad, False

        elif pt == 'thruster':
            new_pad = self._clockwise_plus1(cur_pad)
            self._move_group(entity, carried, cur_pad, new_pad, clockwise=True)
            if entity != 'Abbowser' and self._check_win(entity):
                self.winner = entity
                return new_pad, True
            for ce in carried:
                if ce != 'Abbowser' and self._check_win(ce):
                    self.winner = ce
                    return new_pad, True
            return self._apply_pad_effect(entity, new_pad, carried)

        elif pt == 'blocker':
            new_pad = self._clockwise_minus1(cur_pad)
            self._move_group(entity, carried, cur_pad, new_pad, clockwise=True)
            if entity != 'Abbowser' and self._check_win(entity):
                self.winner = entity
                return new_pad, True
            for ce in carried:
                if ce != 'Abbowser' and self._check_win(ce):
                    self.winner = ce
                    return new_pad, True
            return self._apply_pad_effect(entity, new_pad, carried)

        elif pt == 'rift':
            random.shuffle(self.stacks[cur_pad])
            if 'Abbowser' in self.stacks[cur_pad]:
                self.stacks[cur_pad].remove('Abbowser')
                self.stacks[cur_pad].insert(0, 'Abbowser')
            return cur_pad, False

        return cur_pad, False

    def move_entity(self, entity: str, total_moves: int) -> bool:
        """
        Move entity by total_moves steps, apply pad effect.
        Returns True if a winner was found.
        """
        cur_pad = self.abb_pad if entity == 'Abbowser' else self.racer_states[entity].pad
        stack   = self.stacks[cur_pad]
        is_bottom = len(stack) > 0 and stack[0] == entity
        carried   = list(stack[1:]) if (is_bottom and len(stack) > 1) else []

        if entity == 'Abbowser':
            new_pad   = ((cur_pad - 1 - total_moves) % self.track.length) + 1
            clockwise = False
        else:
            raw       = cur_pad - 1 + total_moves
            new_pad   = (raw % self.track.length) + 1
            clockwise = True
            rs        = self.racer_states[entity]
            if raw >= self.track.length and not rs.looped:
                rs.looped = True

        self._remove_from(entity, cur_pad)
        for ce in carried:
            self._remove_from(ce, cur_pad)

        self._place_on(entity, new_pad)
        if entity == 'Abbowser':
            self.abb_pad = new_pad
        else:
            self.racer_states[entity].pad = new_pad

        for ce in carried:
            self._place_on(ce, new_pad)
            if ce != 'Abbowser':
                crs = self.racer_states[ce]
                crs.pad = new_pad
                if clockwise and (cur_pad - 1 + total_moves) >= self.track.length and not crs.looped:
                    crs.looped = True

        # Win check after movement, before pad effect
        if entity != 'Abbowser' and self._check_win(entity):
            self.winner = entity
            return True
        for ce in carried:
            if ce != 'Abbowser' and self._check_win(ce):
                self.winner = ce
                return True

        _, win_found = self._apply_pad_effect(entity, new_pad, carried)
        return win_found

    # ── Main race loop ────────────────────────────────────────────────────────

    def run_race(self) -> tuple:
        """
        Simulate one full race.
        Returns (winner_name_or_None, turn_count, abbowser_teleported_bool).
        """
        # Initial stack: all racers on pad 1 in random order
        init_order = list(self.selected_names)
        random.shuffle(init_order)
        self.stacks[1] = init_order[:]

        for turn in range(1, MAX_TURNS + 1):

            # ── Step 1: Abbowser activation ───────────────────────────────────
            if self.use_abbowser and turn == 3:
                self.abb_active = True
                self.stacks[self.abb_pad].insert(0, 'Abbowser')

            # ── Step 2: Build move order ──────────────────────────────────────
            order = list(self.selected_names)
            if self.abb_active:
                order.append('Abbowser')

            # Augusta: consume aug_move_last to force her last this round
            aug_in_race  = 'Augusta' in self.selected_names
            aug_state    = self.racer_states.get('Augusta')
            if aug_in_race and aug_state and aug_state.aug_move_last:
                order.remove('Augusta')
                random.shuffle(order)
                order.append('Augusta')
                aug_state.aug_move_last = False
            else:
                random.shuffle(order)

            # ── Step 3: Execute each entity's action ─────────────────────────
            for entity in order:
                if self.winner:
                    break

                state = self.racer_states.get(entity)  # None for Abbowser
                reg   = RACER_REGISTRY.get(entity, {})

                # Snapshot pre-move positions for path-crossing checks
                hiyuki_state = self.racer_states.get('Hiyuki')
                hiyuki_pre   = hiyuki_state.pad if hiyuki_state else None
                abb_pre      = self.abb_pad

                snapshot = RaceSnapshot(
                    racer_states   = self.racer_states,
                    stacks         = self.stacks,
                    abb_pad        = self.abb_pad,
                    abb_active     = self.abb_active,
                    selected_names = self.selected_names,
                    hiyuki_pre     = hiyuki_pre,
                    abb_pre        = abb_pre,
                )

                # 3a. Pre-turn hook (Augusta skip, etc.)
                if state and reg.get('pre_turn'):
                    should_skip = reg['pre_turn'](state, 0, snapshot)
                    if should_skip:
                        continue

                # 3b. Roll dice
                if entity == 'Abbowser':
                    dice_roll = random.randint(1, 6)
                elif reg.get('dice_override'):
                    dice_roll = reg['dice_override'](state)
                else:
                    dice_roll = random.randint(1, 3)

                raw_roll = dice_roll
                modifier = 0

                # 3c. Compute modifier
                if state and reg.get('compute_modifier'):
                    modifier = reg['compute_modifier'](state, raw_roll, snapshot)

                # Mornye turn-counter increment (happens after her roll is consumed)
                if entity == 'Mornye' and state:
                    state.mornye_tc += 1

                total_moves = raw_roll + modifier

                # 3d. Move entity and apply pad effect
                if self.move_entity(entity, total_moves):
                    break

                # Abbowser teleport check — after ANY entity's move
                if self.abb_active and not self.winner:
                    if self.abb_pad < min(self._progress(n) + 1 for n in self.selected_names):
                        # All racers have passed Abbowser; reset to pad 2
                        self._remove_from('Abbowser', self.abb_pad)
                        self.abb_pad = 2
                        self.stacks[2].insert(0, 'Abbowser')
                        self.abbowser_teleported = True

                # 3e. Post-action hooks (all racers that have one)
                for rname in self.selected_names:
                    if self.winner:
                        break
                    rstate = self.racer_states[rname]
                    rreg   = RACER_REGISTRY.get(rname, {})
                    # Only call the post_action of the entity that just acted,
                    # EXCEPT for Aemeath and Hiyuki which check after every action.
                    # We run all post_actions after every action for simplicity and
                    # correctness — no-op hooks return immediately.
                    if rreg.get('post_action'):
                        # Rebuild snapshot with post-move abb_pad / positions
                        post_snap = RaceSnapshot(
                            racer_states   = self.racer_states,
                            stacks         = self.stacks,
                            abb_pad        = self.abb_pad,
                            abb_active     = self.abb_active,
                            selected_names = self.selected_names,
                            hiyuki_pre     = hiyuki_pre,
                            abb_pre        = abb_pre,
                        )
                        # For Cartethyia, only run post_action on her own turn
                        if rname == 'Cartethyia' and entity != 'Cartethyia':
                            continue
                        rreg['post_action'](rstate, post_snap, self)

            if self.winner:
                return self.winner, turn, self.abbowser_teleported

        return None, MAX_TURNS, self.abbowser_teleported


# ── Batch worker (module-level for Pool pickling) ─────────────────────────────

def _run_batch(args) -> tuple:
    selected_names, track, n_sims, seed, use_abbowser = args
    random.seed(seed)

    win_counts     = {n: 0 for n in selected_names}
    turn_list      = []
    teleport_count = 0
    unreported     = 0

    for _ in range(n_sims):
        # Fresh RacerState objects for each race
        racer_states = [RacerState(name=n) for n in selected_names]
        engine       = RaceEngine(track, racer_states, use_abbowser)
        winner, turns, teleported = engine.run_race()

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

def run_simulations(selected_names: list[str], track: Track,
                    n_simulations: int, n_workers: int,
                    use_abbowser: bool) -> tuple:
    """
    Run n_simulations races in parallel.
    Returns (win_counts, all_turns, total_teleports).
    """
    batch_size = n_simulations // n_workers
    remainder  = n_simulations % n_workers
    base_seed  = secrets.randbits(64)

    batches = []
    for i in range(n_workers):
        size = batch_size + (1 if i < remainder else 0)
        if size > 0:
            batches.append((
                selected_names,
                track,
                size,
                base_seed ^ (i * 0xDEAD_BEEF_CAFE_BABE),
                use_abbowser,
            ))

    counter    = multiprocessing.Value('i', 0)
    done_event = threading.Event()

    def poll_progress() -> None:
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
            sys.stdout.write(
                f'\r[{bar}] {pct:5.1%} ({v:,}/{n_simulations:,}){eta_str}   '
            )
            sys.stdout.flush()
            time.sleep(0.1)

    t = threading.Thread(target=poll_progress, daemon=True)
    t.start()

    win_counts      = {n: 0 for n in selected_names}
    all_turns: list = []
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
