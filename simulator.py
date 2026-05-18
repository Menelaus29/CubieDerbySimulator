"""
simulator.py — Backward-compatible entry point.

All logic has been split into focused modules:
    tracks.py   — Track definitions
    racers.py   — Racer skills and state
    engine.py   — Race engine and orchestration
    cli.py      — CLI prompts and display

Running `python simulator.py` continues to work exactly as before.
"""
from cli import main

if __name__ == '__main__':
    main()