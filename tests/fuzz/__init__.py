# SPDX-License-Identifier: Apache-2.0
# SPDX-FileCopyrightText: 2026 The Linux Foundation

"""Fuzz harnesses for markdown-table-fixer.

Each ``fuzz_*.py`` module is a harness for the organisation's central
fuzz job. Its oracles are plain functions, so the unit suite replays
every seed through them without the fuzzing engine installed.
"""
