"""Revenium plugin for Hermes Agent.

Hermes imports this directory as a plugin package and calls register(ctx).
The same directory is also the Revenium skill, so the plugin runs the
skill's own scripts rather than a second copy of them.
"""
from __future__ import annotations

from pathlib import Path

from .revenium_hermes.plugin import ReveniumPlugin


def register(ctx) -> None:
    ReveniumPlugin(ctx, Path(__file__).resolve().parent, __name__).register()
