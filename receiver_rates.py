"""Receiver rates for the ping's node_stats (#853, 18 Dec 2026).

pilnk.io shows "Station stats" for each node; node-stats-lib.php reads
node_stats.msgs_min and node_stats.pos_min (messages and decoded positions
per minute). Both come from the decoder's stats.json 'last1min' block:

  dump1090-fa  messages, cpr.global_ok + cpr.local_ok
  readsb       messages, position_count_total (preferred when present)

Only 'last1min' is used: 'total' covers the decoder's whole uptime and is not
a rate. A window shorter than 60 s (just after a decoder restart) is scaled
to per minute; one shorter than MIN_WINDOW_S reports nothing. Anything
missing or malformed gives None, never an error.
"""
import json
import math

MIN_WINDOW_S = 10.0
_NONE = {'msgs_min': None, 'pos_min': None}


def _count(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = float(v)
    if not math.isfinite(v) or v < 0:
        return None
    return v


def rates_from_stats(sj):
    if not isinstance(sj, dict):
        return dict(_NONE)
    blk = sj.get('last1min')
    if not isinstance(blk, dict):
        return dict(_NONE)

    scale = 1.0
    start, end = _count(blk.get('start')), _count(blk.get('end'))
    if start is not None and end is not None and end > start:
        span = end - start
        if span < MIN_WINDOW_S:
            return dict(_NONE)
        if span < 60.0:
            scale = 60.0 / span

    msgs = _count(blk.get('messages'))

    pos = _count(blk.get('position_count_total'))
    if pos is None:
        cpr = blk.get('cpr')
        if isinstance(cpr, dict):
            g, l = _count(cpr.get('global_ok')), _count(cpr.get('local_ok'))
            if g is not None or l is not None:
                pos = (g or 0.0) + (l or 0.0)

    def rate(v):
        return None if v is None else round(v * scale, 1)

    return {'msgs_min': rate(msgs), 'pos_min': rate(pos)}


def read_rates(path):
    try:
        with open(path) as f:
            return rates_from_stats(json.load(f))
    except Exception:
        return dict(_NONE)
