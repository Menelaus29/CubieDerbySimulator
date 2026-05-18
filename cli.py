"""
cli.py — Command-line interface for CubieDerbySimulator.

Prompts (in order):
    1. Select track
    2. Select 6 racers
    3. Include / exclude Abbowser
    4. Number of simulations
    5. Number of worker cores

Then runs the simulation and displays results.
No game logic lives here.
"""

from __future__ import annotations

import math
import os
import statistics

from tracks import TRACKS, TRACK_NAMES, DEFAULT_TRACK_NAME, Track
from racers import RACER_NAMES
from engine import (
    DEFAULT_SIMULATIONS, MAX_SIMULATIONS, MAX_TURNS,
    run_simulations,
)


# ── Prompt helpers ────────────────────────────────────────────────────────────

def _section(title: str) -> None:
    print(f"\n{'─' * 50}")
    print(f"  {title}")
    print(f"{'─' * 50}")


def prompt_track() -> Track:
    """Prompt user to select a track. Returns the chosen Track object."""
    _section("Track Selection")
    print("Available tracks:")
    for i, name in enumerate(TRACK_NAMES, 1):
        default_tag = "  ← default" if name == DEFAULT_TRACK_NAME else ""
        print(f"  {i}. {name}{default_tag}")
    print()

    while True:
        raw = input("Enter track number (or press Enter for default):\n> ").strip()
        if not raw:
            return TRACKS[DEFAULT_TRACK_NAME]
        try:
            choice = int(raw)
        except ValueError:
            print("  ✗ Please enter a number.")
            continue
        if not (1 <= choice <= len(TRACK_NAMES)):
            print(f"  ✗ Number must be between 1 and {len(TRACK_NAMES)}.")
            continue
        selected_name = TRACK_NAMES[choice - 1]
        print(f"  ✓ Track selected: {selected_name}")
        return TRACKS[selected_name]


def prompt_racers() -> list[str]:
    """Prompt user to select exactly 6 racers. Returns list of racer name strings."""
    _section("Racer Selection")
    print("Available racers:")
    for i, name in enumerate(RACER_NAMES, 1):
        print(f"  {i:>2}. {name}")
    print()

    n_total = len(RACER_NAMES)
    while True:
        raw = input("Enter 6 racer numbers (comma-separated), or press Enter for first 6:\n> ").strip()
        if not raw:
            selected = list(RACER_NAMES[:6])
            print(f"  ✓ Default selection: {', '.join(selected)}")
            return selected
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
        selected = [RACER_NAMES[c - 1] for c in choices]
        print(f"  ✓ Racers selected: {', '.join(selected)}")
        return selected


def prompt_abbowser() -> bool:
    """Prompt user to include or exclude Abbowser. Returns True to include."""
    _section("Abbowser")
    print("Abbowser is a permanent counter-clockwise obstacle that activates on turn 3.")
    print("Excluding Abbowser removes it from all races (useful for baseline comparisons).\n")
    while True:
        raw = input("Include Abbowser as an obstacle? [Y/n]:\n> ").strip().lower()
        if raw in ('', 'y', 'yes'):
            print("  ✓ Abbowser will be included.")
            return True
        elif raw in ('n', 'no'):
            print("  ✓ Abbowser excluded — pure racer skill comparison.")
            return False
        else:
            print("  ✗ Please enter Y or N.")


def prompt_int(prompt_text: str, default: int, lo: int, hi: int) -> int:
    """Generic validated integer prompt with a default value."""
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


# ── Results display ───────────────────────────────────────────────────────────

def display_results(win_counts: dict, all_turns: list, total_teleports: int,
                    n_simulations: int, selected_names: list[str],
                    track: Track, use_abbowser: bool) -> None:
    n = n_simulations
    abb_label = "with Abbowser" if use_abbowser else "without Abbowser"

    print(f"\n{'=' * 62}")
    print(f"  SIMULATION RESULTS — {track.name.upper()}  ({n:,} races, {abb_label})")
    print(f"{'=' * 62}\n")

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
    print(f"\n{'=' * 62}")
    print(f"  RECOMMENDATION")
    print(f"{'=' * 62}")
    print(f"  Best bet: {best.upper()} ({best_rate:.2f}% win probability)")

    valid = [t for t in all_turns if t < MAX_TURNS]
    avg_t = statistics.mean(valid)   if valid else 0
    med_t = statistics.median(valid) if valid else 0
    max_t = max(valid)               if valid else 0
    tel_r = total_teleports / n * 100 if n > 0 else 0

    print(f"\n{'=' * 62}")
    print(f"  EXPECTED RACE STATISTICS")
    print(f"{'=' * 62}")
    print(f"  Average turns per race : {avg_t:.1f}")
    print(f"  Median turns per race  : {int(med_t)}")
    print(f"  Longest race observed  : {max_t} turns")
    if use_abbowser:
        print(f"  Abbowser teleport rate : {tel_r:.1f}% of races")
    else:
        print(f"  Abbowser                : excluded")
    print()


# ── Entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    print("\n╔══════════════════════════════════════════════════╗")
    print("║      Cubie Derby Championship Simulator          ║")
    print("╚══════════════════════════════════════════════════╝")

    track        = prompt_track()
    selected     = prompt_racers()
    use_abbowser = prompt_abbowser()

    _section("Simulation Settings")
    n_sims = prompt_int(
        f"Enter number of simulations [default: {DEFAULT_SIMULATIONS:,}, max: {MAX_SIMULATIONS:,}]:\n> ",
        default=DEFAULT_SIMULATIONS, lo=1, hi=MAX_SIMULATIONS,
    )

    default_workers = os.cpu_count() or 1
    n_workers = prompt_int(
        f"\nEnter number of worker processes [default: {default_workers} (all cores)]:\n> ",
        default=default_workers, lo=1, hi=256,
    )

    print(f"\n  Track    : {track.name}")
    print(f"  Racers   : {', '.join(selected)}")
    print(f"  Abbowser : {'included' if use_abbowser else 'excluded'}")
    print(f"  Sims     : {n_sims:,}")
    print(f"  Workers  : {n_workers}")
    print(f"\nRunning {n_sims:,} simulations on {n_workers} worker(s)...\n")

    win_counts, all_turns, total_teleports = run_simulations(
        selected, track, n_sims, n_workers, use_abbowser
    )
    display_results(
        win_counts, all_turns, total_teleports,
        n_sims, selected, track, use_abbowser,
    )


if __name__ == '__main__':
    main()
