"""Shared execution defaults. Admission and per-process safety bounds are distinct."""
import os

# Count active processes, not requests. Bursts wait for an available worker.
WORKERS = min(16, max(4, os.cpu_count() or 4))
AGENT_THREADS = 16
AGENT_DEPTH = 4
MESSAGE_CHARS = 256 * 1024
ACK_CHARS = 2048
# A JSON wrapper may escape both a goal and private background as \uXXXX.
GOAL_CHARS = 16 * MESSAGE_CHARS
EVENT_BYTES = 32 * 1024 * 1024  # one JSONL record, never the sum of events
REPLY_BYTES = 4 * 1024 * 1024
BRIDGE_WAIT = 7 * 24 * 60 * 60  # maximum reply window supported by dots-bridge 0.6
