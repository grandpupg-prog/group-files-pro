#!/usr/bin/env python3
"""Command-line entry point (same engine as the GUI)."""
import asyncio

from core import amain

if __name__ == "__main__":
    asyncio.run(amain())
