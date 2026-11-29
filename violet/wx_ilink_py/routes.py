"""Backward-compatible wrapper around the channel-agnostic ``web.app.create_app``."""

from __future__ import annotations

from web.app import create_app

__all__ = ["create_app"]
