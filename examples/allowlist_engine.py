# SPDX-FileCopyrightText: 2026 CCD Enterprise & Development LLC
# SPDX-License-Identifier: Apache-2.0
"""Runs the teaching engine. NOT for production.

The code to read is src/syrebrum_core/example_engine.py. It is part of the
package, so `python -m syrebrum_core.example_engine` does the same thing
without a copy of this repository.
"""
from syrebrum_core.example_engine import main

if __name__ == "__main__":
    raise SystemExit(main())
