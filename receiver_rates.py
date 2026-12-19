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

#826 (18 Dec 2026) adds two fields so the fleet's overload picture can be
surveyed from the ping (close aircraft dropping off the dashboard):

  gain_db     last1min.local.gain_db, else the top-level gain_db (a setting,
              so a short window does not hide it)
  strong_min  last1min.local.strong_signals (messages above -3 dBFS), scaled
              per minute like the message count

read_receiver() reads stats.json once and returns all four fields.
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


def _num(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    v = float(v)
    return v if math.isfinite(v) else None


def _last1min(sj):
    """(block, scale) for last1min; scale None when the window is too short."""
    if not isinstance(sj, dict):
        return None, None
    blk = sj.get('last1min')
    if not isinstance(blk, dict):
        return None, None
    start, end = _count(blk.get('start')), _count(blk.get('end'))
    if start is not None and end is not None and end > start:
        span = end - start
        if span < MIN_WINDOW_S:
            return blk, None
        if span < 60.0:
            return blk, 60.0 / span
    return blk, 1.0


def rf_from_stats(sj):
    blk, scale = _last1min(sj)
    if blk is None:
        return {'gain_db': None, 'strong_min': None}
    local = blk.get('local')
    local = local if isinstance(local, dict) else {}
    gain = _num(local.get('gain_db'))
    if gain is None:
        gain = _num(sj.get('gain_db'))
    strong = _count(local.get('strong_signals'))
    return {'gain_db': None if gain is None else round(gain, 1),
            'strong_min': None if (strong is None or scale is None) else round(strong * scale, 1)}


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


def read_receiver(path):
    try:
        with open(path) as f:
            sj = json.load(f)
    except Exception:
        return dict(_NONE, gain_db=None, strong_min=None)
    out = rates_from_stats(sj)
    out.update(rf_from_stats(sj))
    return out


def read_rates(path):
    try:
        with open(path) as f:
            return rates_from_stats(json.load(f))
    except Exception:
        return dict(_NONE)
