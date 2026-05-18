"""
racers.py — Racer state and skill definitions for CubieDerbySimulator.

Each racer's skill is implemented as a set of hook callables stored in
RACER_REGISTRY.  The three hook slots are:

    pre_turn(state, raw_roll, snapshot)  -> bool
        Called before dice roll processing.  Returns True if the racer's
        turn should be SKIPPED entirely (Augusta skip mechanic).
        Receives raw_roll=0 (unused) when called.

    compute_modifier(state, raw_roll, snapshot)  -> int
        Called after the dice roll, before the move.  Returns the integer
        modifier to add to raw_roll.  May also update state in-place for
        bookkeeping that must happen here (e.g. denia_prev_roll).

    post_action(state, snapshot, engine_ref)  -> None
        Called after move + pad effect resolve for ANY entity (not just the
        racer itself).  Used for:
          - Cartethyia post-action activation check
          - Aemeath teleport trigger
          - Hiyuki encounter detection
        engine_ref is the live RaceEngine instance; skills may call
        engine_ref._place_on / engine_ref._remove_from for repositioning
        (Aemeath teleport).  Skills MUST NOT call move_entity on other
        racers.

A None value for a hook means "no-op for this racer".

RaceSnapshot is a lightweight read-only view of the race state passed into
hooks so skills can read shared state without having a reference to the
full mutable engine.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine import RaceEngine


# ── Per-racer mutable state ───────────────────────────────────────────────────

@dataclass
class RacerState:
    """All per-racer mutable state for one race."""
    name:  str
    pad:   int  = 1
    looped: bool = False

    # Cartethyia
    cart_bonus_active: bool = False
    cart_skill_used:   bool = False

    # Augusta
    aug_move_last: bool = False

    # Mornye — turn counter (1-indexed, incremented when she actually moves)
    mornye_tc: int = 1

    # Denia — previous raw roll, None on first turn
    denia_prev_roll: int | None = None

    # Aemeath — has the one-time teleport already fired?
    aemeath_teleported: bool = False

    # Hiyuki — cumulative per-encounter bonus
    hiyuki_bonus: int = 0


# ── Read-only race snapshot passed to skill hooks ─────────────────────────────

@dataclass(frozen=True)
class RaceSnapshot:
    """
    Immutable snapshot of the parts of race state that skills need to read.
    Constructed cheaply each time it is needed; does NOT copy the dicts —
    skills should treat them as read-only by convention.
    """
    racer_states:   dict   # name → RacerState
    stacks:         dict   # pad → list[str]
    abb_pad:        int
    abb_active:     bool
    selected_names: tuple
    # Pre-move positions for path-crossing checks (set before each entity's turn)
    hiyuki_pre:     int | None
    abb_pre:        int


# ── Individual skill hooks ────────────────────────────────────────────────────

# ── Cartethyia ────────────────────────────────────────────────────────────────

def _cartethyia_modifier(state: RacerState, raw_roll: int,
                         snapshot: RaceSnapshot) -> int:
    return 2 if state.cart_bonus_active else 0


def _cartethyia_post(state: RacerState, snapshot: RaceSnapshot,
                     engine: RaceEngine) -> None:
    """After Cartethyia's own action: check last-place activation."""
    if state.name not in snapshot.selected_names:
        return
    if not state.cart_skill_used and engine._last_place('Cartethyia'):
        if random.random() < 0.6:
            state.cart_bonus_active = True
            state.cart_skill_used   = True


# ── Phoebe ────────────────────────────────────────────────────────────────────

def _phoebe_modifier(state: RacerState, raw_roll: int,
                     snapshot: RaceSnapshot) -> int:
    return 1 if random.random() < 0.5 else 0


# ── Augusta ───────────────────────────────────────────────────────────────────

def _augusta_pre_turn(state: RacerState, raw_roll: int,
                      snapshot: RaceSnapshot) -> bool:
    """
    Returns True (skip this turn) if Augusta is at the top of a 2+ stack.
    Also sets aug_move_last so the engine queues her last next round.
    """
    aug_pad   = state.pad
    aug_stack = snapshot.stacks.get(aug_pad, [])
    if len(aug_stack) >= 2 and aug_stack[-1] == 'Augusta':
        state.aug_move_last = True
        return True          # skip
    return False


# ── Mornye ────────────────────────────────────────────────────────────────────
# Mornye has no modifier hook — her dice roll is overridden in the engine.
# The mornye_tc increment also happens in the engine after she moves.

# ── Calcharo ──────────────────────────────────────────────────────────────────

def _calcharo_modifier(state: RacerState, raw_roll: int,
                       snapshot: RaceSnapshot) -> int:
    # engine._last_place is injected via a closure trick; we need the engine
    # reference. But compute_modifier only gets (state, raw_roll, snapshot).
    # Solution: snapshot carries enough info for last_place computation.
    return _snapshot_last_place('Calcharo', snapshot)


def _snapshot_last_place(name: str, snapshot: RaceSnapshot) -> int:
    """
    Returns +3 if 'name' is in last place according to the snapshot,
    else 0.  Mirrors engine._last_place logic using snapshot data.
    """
    def progress(n: str) -> int:
        rs = snapshot.racer_states[n]
        return (rs.pad - 1) + (32 if rs.looped else 0)

    worst_key  = None
    worst_name = None
    for n in snapshot.selected_names:
        rs = snapshot.racer_states[n]
        p  = progress(n)
        stack = snapshot.stacks.get(rs.pad, [])
        sp = stack.index(n) if n in stack else 0
        key = (p, sp)
        if worst_name is None or key < worst_key:
            worst_key  = key
            worst_name = n
    return 3 if worst_name == name else 0


# ── Denia ─────────────────────────────────────────────────────────────────────

def _denia_modifier(state: RacerState, raw_roll: int,
                    snapshot: RaceSnapshot) -> int:
    mod = 0
    if state.denia_prev_roll is not None and raw_roll == state.denia_prev_roll:
        mod = 2
    # Record this roll for next turn (happens regardless of match)
    state.denia_prev_roll = raw_roll
    return mod


# ── Phrolova ──────────────────────────────────────────────────────────────────

def _phrolova_modifier(state: RacerState, raw_roll: int,
                       snapshot: RaceSnapshot) -> int:
    phr_stack = snapshot.stacks.get(state.pad, [])
    if len(phr_stack) >= 2 and phr_stack[0] == 'Phrolova':
        return 3
    return 0


# ── Aemeath ───────────────────────────────────────────────────────────────────

def _aemeath_post(state: RacerState, snapshot: RaceSnapshot,
                  engine: RaceEngine) -> None:
    """
    Fires after ANY action resolves.  The first time Aemeath reaches pad ≥ 16
    on the first lap, teleport her on top of the closest racer.
    """
    if state.aemeath_teleported or engine.winner:
        return
    aem_p = state.pad
    if aem_p >= 16 and not state.looped:
        others = [n for n in snapshot.selected_names if n != 'Aemeath']
        if not others:
            return

        def _track_dist(target: str) -> int:
            b = snapshot.racer_states[target].pad
            return min((b - aem_p) % 32, (aem_p - b) % 32)

        closest    = min(others, key=_track_dist)
        target_pad = snapshot.racer_states[closest].pad

        engine._remove_from('Aemeath', aem_p)
        engine._place_on('Aemeath', target_pad)
        state.pad              = target_pad
        state.aemeath_teleported = True

        if engine._check_win('Aemeath'):
            engine.winner = 'Aemeath'


# ── Hiyuki ────────────────────────────────────────────────────────────────────

def _hiyuki_modifier(state: RacerState, raw_roll: int,
                     snapshot: RaceSnapshot) -> int:
    return state.hiyuki_bonus


def _hiyuki_post(state: RacerState, snapshot: RaceSnapshot,
                 engine: RaceEngine) -> None:
    """Path-crossing encounter check — called after every entity's action."""
    if not snapshot.abb_active or engine.winner:
        return
    hiyuki_p    = state.pad
    hiyuki_pre  = snapshot.hiyuki_pre
    abb_pre     = snapshot.abb_pre
    abb_pad     = engine.abb_pad
    encountered = False

    if hiyuki_pre is not None and hiyuki_p != hiyuki_pre:
        # Hiyuki moved CW
        cw_steps = (hiyuki_p - hiyuki_pre) % 32
        if cw_steps > 0 and 0 < (abb_pre - hiyuki_pre) % 32 <= cw_steps:
            encountered = True

    if abb_pad != abb_pre:
        # Abbowser moved CCW
        ccw_steps = (abb_pre - abb_pad) % 32
        if ccw_steps > 0 and 0 < (abb_pre - hiyuki_pre) % 32 <= ccw_steps:
            encountered = True

    if not encountered and hiyuki_p == abb_pad:
        # Fallback: same pad after move
        encountered = True

    if encountered:
        state.hiyuki_bonus += 1


# ── Racer registry ────────────────────────────────────────────────────────────

RACER_REGISTRY: dict[str, dict] = {
    "Cartethyia": {
        "pre_turn":        None,
        "compute_modifier": _cartethyia_modifier,
        "post_action":     _cartethyia_post,
        "dice_override":   None,
    },
    "Phoebe": {
        "pre_turn":        None,
        "compute_modifier": _phoebe_modifier,
        "post_action":     None,
        "dice_override":   None,
    },
    "Augusta": {
        "pre_turn":        _augusta_pre_turn,
        "compute_modifier": None,
        "post_action":     None,
        "dice_override":   None,
    },
    "Mornye": {
        "pre_turn":        None,
        "compute_modifier": None,
        "post_action":     None,
        # dice_override: callable(state) -> int  (replaces random roll)
        "dice_override":   lambda state: [3, 2, 1][(state.mornye_tc - 1) % 3],
    },
    "Calcharo": {
        "pre_turn":        None,
        "compute_modifier": _calcharo_modifier,
        "post_action":     None,
        "dice_override":   None,
    },
    "Denia": {
        "pre_turn":        None,
        "compute_modifier": _denia_modifier,
        "post_action":     None,
        "dice_override":   None,
    },
    "Phrolova": {
        "pre_turn":        None,
        "compute_modifier": _phrolova_modifier,
        "post_action":     None,
        "dice_override":   None,
    },
    "Aemeath": {
        "pre_turn":        None,
        "compute_modifier": None,
        "post_action":     _aemeath_post,
        "dice_override":   None,
    },
    "Hiyuki": {
        "pre_turn":        None,
        "compute_modifier": _hiyuki_modifier,
        "post_action":     _hiyuki_post,
        "dice_override":   None,
    },
}

RACER_NAMES: list[str] = list(RACER_REGISTRY.keys())
