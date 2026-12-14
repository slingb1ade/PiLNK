"""Arrivals / Departures board: scheduled routes from adsb.im, checked against what this node hears.

AJ, 24 Nov 2026: the board was only as full as the datalink stick made it. Every node now gets the board,
filled in with adsb.im's routeset answers (Dirk Hohndel's OK, 24 Nov), but only for flights that look like
they are arriving at or leaving this node's airport, only while someone has the board open, and only when
the answer passes our own checks. Wrong info is worse than no info (AJ, 23 Nov, JG forum thread 97).

Pure helpers; app.py does the asking (its existing 30 s adsb.im slot) and serves /api/board.
Spec: pilnk-tasks/board-routes-spec.md. Nothing here talks to the network or to pilnk.io.
"""
import math
import re

AIRLINE_RE = re.compile(r'^[A-Z]{3}[0-9][0-9A-Z]{0,3}$')    # ANZ120, QFA143, AAL34 - not ZKMCF or N123AB

CAND_NM = 80.0            # only aircraft this close to the airport are asked about (trial value)
CAND_MAX_FT = 15000       # ... and only on the ground or below this (cruising overflights are not ours)
SEEN_S = 60               # a position older than this is not used
NEAR_NM = 5.0             # "at the airport" for landed / on the ground
VRATE_FPM = 300           # descending / climbing
TURN_DEG = 90             # inbound / outbound: track within this of the bearing to / from the airport
VISIT_GAP_S = 30 * 60     # unheard this long and the next sighting is a new visit
ROW_UNHEARD_S = 10 * 60   # a row leaves the board this long after the aircraft was last heard
ROW_MAX_AGE_S = 45 * 60   # ... and this long after it landed or departed (same as the datalink board)
ETA_MIN_KT = 50           # no estimate from a ground speed slower than this
ETA_FRESH_S = 60          # ...or from a position heard longer ago than this
BOARD_MAX = 30            # rows per list
EARTH_NM = 3440.065


def _num(v):
    """A finite float, or None."""
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def haversine_nm(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_NM * math.asin(min(1.0, math.sqrt(a)))


def bearing_deg(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dl = math.radians(lon2 - lon1)
    y = math.sin(dl) * math.cos(p2)
    x = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


def ang_diff(a, b):
    d = abs((a - b) % 360.0)
    return 360.0 - d if d > 180.0 else d


def route_fits(airports, lat, lon):
    """The page's routeFits / routeIsPlausible, same numbers: the aircraft must sit inside the ellipse
    around first and last airport. Anything that cannot be checked does not fit."""
    if not isinstance(airports, list) or len(airports) < 2:
        return False
    o, d = airports[0], airports[-1]
    if not isinstance(o, dict) or not isinstance(d, dict):
        return False
    olat, olon, dlat, dlon = _num(o.get('lat')), _num(o.get('lon')), _num(d.get('lat')), _num(d.get('lon'))
    lat, lon = _num(lat), _num(lon)
    if None in (olat, olon, dlat, dlon, lat, lon):
        return False
    leg = haversine_nm(olat, olon, dlat, dlon)
    via = haversine_nm(lat, lon, olat, olon) + haversine_nm(lat, lon, dlat, dlon)
    return via <= leg * 1.25 + 150


def ac_state(ac):
    """What the board needs from one aircraft.json entry, or None when it has no recent position."""
    if not isinstance(ac, dict):
        return None
    hexc = str(ac.get('hex') or '').strip().lower()
    lat, lon = _num(ac.get('lat')), _num(ac.get('lon'))
    if not hexc or lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    seen = _num(ac.get('seen_pos'))
    if seen is not None and seen > SEEN_S:
        return None
    alt_baro = ac.get('alt_baro')
    ground = alt_baro == 'ground'
    alt = None if ground else _num(alt_baro)
    if alt is None and not ground:
        alt = _num(ac.get('alt_geom'))
    vrate = _num(ac.get('baro_rate'))
    if vrate is None:
        vrate = _num(ac.get('geom_rate'))
    cs = ac.get('flight')
    cs = cs.strip().upper() if isinstance(cs, str) else ''
    return {'hex': hexc, 'cs': cs, 'lat': lat, 'lon': lon, 'ground': ground, 'alt': alt,
            'track': _num(ac.get('track')), 'vrate': vrate, 'gs': _num(ac.get('gs'))}


def is_candidate(st, ap_lat, ap_lon):
    """Worth asking adsb.im about for this airport's board: an airline flight, near, low or on the ground."""
    if not st or not AIRLINE_RE.match(st.get('cs') or ''):
        return False
    if haversine_nm(st['lat'], st['lon'], ap_lat, ap_lon) > CAND_NM:
        return False
    if st.get('ground'):
        return True
    alt = st.get('alt')
    return alt is not None and alt < CAND_MAX_FT


# ---- visits: what this node has seen each aircraft do since it came into range ---------------------------
MAX_VISITS = 2000         # a busy node hears a few hundred at once; this is a hard ceiling, oldest go first


class Visits(object):
    """One record per aircraft (hex) for as long as it stays in range, so the board can tell an arrival that
    landed here from a plane that was only ever seen parked at the gate, and keep a row once it has shown."""

    def __init__(self):
        import threading
        self._lock = threading.Lock()
        self._by_hex = {}

    def update(self, st, ap_lat, ap_lon, now, dl=(None, None)):
        """Fold one sighting into the aircraft's record and return the record (a live dict)."""
        with self._lock:
            rec = self._by_hex.get(st['hex'])
            if rec is None or now - rec['last'] > VISIT_GAP_S:
                rec = {'hex': st['hex'], 'cs': st.get('cs') or '', 'first': now, 'last': now, 'st': st,
                       'airborne_seen': False, 'landed_at': None, 'airborne_at': None, 'takeoff_at': None,
                       'passed': set(),
                       'dl': (None, None), 'asked': False, 'counted': False, 'shown': False}
                self._by_hex.pop(st['hex'], None)
                self._by_hex[st['hex']] = rec
                while len(self._by_hex) > MAX_VISITS:
                    oldest = min(self._by_hex.values(), key=lambda r: r['last'])
                    del self._by_hex[oldest['hex']]
            cs = st.get('cs') or ''
            prev = None if rec['last'] == now and rec['st'] is st else rec['st']
            if cs and cs != rec['cs']:
                if rec['cs']:                       # a new flight number (a turnaround): a new flight from here on
                    rec['passed'] = set()
                    rec['asked'] = rec['counted'] = rec['shown'] = False
                    rec['airborne_seen'] = False
                    rec['landed_at'] = rec['airborne_at'] = rec['takeoff_at'] = None
                rec['cs'] = cs
            near = haversine_nm(st['lat'], st['lon'], ap_lat, ap_lon) <= NEAR_NM
            if st.get('ground'):
                if rec['airborne_seen'] and near and rec['landed_at'] is None:
                    rec['landed_at'] = now          # seen to land here, not just seen on the ground
            else:
                rec['airborne_seen'] = True
                if rec['airborne_at'] is None:
                    rec['airborne_at'] = now
                if prev is not None and prev.get('ground') and rec['takeoff_at'] is None and \
                        haversine_nm(prev['lat'], prev['lon'], ap_lat, ap_lon) <= NEAR_NM:
                    rec['takeoff_at'] = now         # seen to leave the ground here
            rec['st'], rec['last'] = st, now
            rec['dl'] = tuple(dl) if dl else (None, None)
            return rec

    def prune(self, now):
        with self._lock:
            for h in [h for h, r in self._by_hex.items() if now - r['last'] > VISIT_GAP_S]:
                del self._by_hex[h]

    def records(self):
        with self._lock:
            return list(self._by_hex.values())


def direction_ok(kind, rec, ap_lat, ap_lon):
    """Is the aircraft doing what an arrival ('arr') or departure ('dep') here would do? From ADS-B only."""
    st = rec['st']
    near = haversine_nm(st['lat'], st['lon'], ap_lat, ap_lon) <= NEAR_NM
    track, vr = st.get('track'), st.get('vrate')
    if kind == 'arr':
        if st.get('ground'):
            return near and rec.get('landed_at') is not None        # seen airborne first: not a gate sitter
        to_ap = bearing_deg(st['lat'], st['lon'], ap_lat, ap_lon)
        return (track is not None and ang_diff(track, to_ap) <= TURN_DEG) or (vr is not None and vr <= -VRATE_FPM)
    if kind == 'dep':
        if st.get('ground'):
            return near and rec.get('landed_at') is None             # not a plane that just landed here
        from_ap = bearing_deg(ap_lat, ap_lon, st['lat'], st['lon'])
        return (track is not None and ang_diff(track, from_ap) <= TURN_DEG) or (vr is not None and vr >= VRATE_FPM)
    return False


def build_row(answer, rec, airport, ap_lat, ap_lon, now):
    """(kind, row) for the board from one cached routeset answer and the aircraft's visit, or None.

    Marks the visit as passed for that kind once the direction check passes (a passed flight keeps its row
    for the rest of the visit). Rows say only what ADS-B shows; the schedule gives the far airport only."""
    if not isinstance(answer, dict) or answer.get('plausible') is not True:
        return None
    aps = answer.get('airports')
    if not isinstance(aps, list) or len(aps) < 2 or not all(isinstance(a, dict) for a in aps):
        return None
    first, last = aps[0].get('icao'), aps[-1].get('icao')
    if first == airport and last == airport:
        return None                                    # a local flight: no far airport to show
    if last == airport:
        kind, far = 'arr', first
    elif first == airport:
        kind, far = 'dep', last
    else:
        return None                                    # this airport only mid-route (or not at all)
    if not isinstance(far, str) or not far:
        return None
    st = rec['st']
    if now - rec['last'] > ROW_UNHEARD_S:
        return None
    if not route_fits(aps, st['lat'], st['lon']):
        return None
    dl_o, dl_d = rec.get('dl') or (None, None)
    if kind == 'arr' and ((dl_d and dl_d != airport) or (dl_o and dl_o != far)):
        return None                                    # the aircraft's own datalink says otherwise
    if kind == 'dep' and ((dl_o and dl_o != airport) or (dl_d and dl_d != far)):
        return None
    if kind not in rec['passed']:
        if not direction_ok(kind, rec, ap_lat, ap_lon):
            return None
        rec['passed'].add(kind)
    near = haversine_nm(st['lat'], st['lon'], ap_lat, ap_lon) <= NEAR_NM
    row = {'hex': rec['hex'], 'flight': rec['cs'], 'src': 'adsb.im'}
    if kind == 'arr':
        row['from'] = far
        if not st.get('ground'):
            if rec.get('landed_at') is not None:
                return None                            # landed here and took off again: not arriving any more
            from_ap = bearing_deg(ap_lat, ap_lon, st['lat'], st['lon'])
            track, vr = st.get('track'), st.get('vrate')
            if track is not None and vr is not None and ang_diff(track, from_ap) <= TURN_DEG and vr >= VRATE_FPM:
                return None                            # climbing away from here, whatever was seen before
        if st.get('ground'):
            t = rec.get('landed_at')
            if not near or t is None or now - t > ROW_MAX_AGE_S:
                return None
            row['status'], row['time'] = 'landed', t
        else:
            row['status'] = 'enroute'
            gs = st.get('gs')
            if gs is not None and gs >= ETA_MIN_KT and now - rec['last'] <= ETA_FRESH_S:
                eta = now + haversine_nm(st['lat'], st['lon'], ap_lat, ap_lon) / gs * 3600.0
                row['time'] = row['eta'] = round(eta)
                row['eta_est'] = True
    else:
        row['to'] = far
        if st.get('ground'):
            if not near:
                return None
            row['status'] = 'on_ground'
        else:
            t = rec.get('takeoff_at')
            first = t if t is not None else rec.get('airborne_at')
            if first is None or now - first > ROW_MAX_AGE_S:
                return None
            row['status'] = 'departed'
            if t is not None:                          # a time only when the node saw it leave the ground
                row['time'] = t
    return kind, row


_DEP_RANK = {'pushed_back': 0, 'on_ground': 1, 'cleared': 1, 'scheduled': 2, 'departed': 3}


def merge_board(dl_board, sched, airport):
    """The datalink board's rows (the aircraft's own word, they win) plus the adsb.im rows, sorted and capped."""
    arr, dep, hexes, flights = [], [], set(), set()
    if isinstance(dl_board, dict):
        for key, out in (('arrivals', arr), ('departures', dep)):
            rows = dl_board.get(key)
            for r in rows if isinstance(rows, list) else []:
                if not isinstance(r, dict):
                    continue
                r = dict(r, src='datalink')
                out.append(r)
                if r.get('hex'):
                    hexes.add(str(r['hex']).lower())
                if r.get('flight'):
                    flights.add(r['flight'])
    for kind, r in sched or []:
        if str(r.get('hex') or '').lower() in hexes or (r.get('flight') and r['flight'] in flights):
            continue
        (arr if kind == 'arr' else dep).append(r)

    def t(r):
        v = r.get('time')
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    def eta(r):
        v = r.get('eta')
        return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None

    # en route soonest first (no ETA last, as the datalink board always did), then landed newest first
    arr.sort(key=lambda r: (0, eta(r) is None, eta(r) or 0) if r.get('status') == 'enroute'
             else (1, False, -(t(r) or 0)))
    dep.sort(key=lambda r: (_DEP_RANK.get(r.get('status'), 4), -(t(r) or 0)))
    return {'airport': airport, 'arrivals': arr[:BOARD_MAX], 'departures': dep[:BOARD_MAX]}


# ---- call counters for the trial (AJ: "A two week trial will tell us what it will cost us in data calls") --
STAT_KEYS = ('requests', 'planes', 'planes_board', 'planes_map', 'max_batch', 'routes', 'no_route', 'plausible',
             'reused', 'refused_403', 'refused_429', 'errors', 'board_polls', 'sched_flights')
STAT_DAYS = 30
STAT_SAVE_S = 60


class RouteStats(object):
    """Per-day (UTC) counts, kept in memory and written to a small JSON file at most once a minute.
    Local only: nothing here is sent anywhere. A bad file starts empty; a failed write never raises."""

    def __init__(self, path):
        import threading
        self.path = path
        self._lock = threading.Lock()
        self._days = self._load(path)
        self._dirty = False
        self._saved_at = None
        self._warned = False

    @staticmethod
    def _load(path):
        import json
        try:
            with open(path) as f:
                data = json.load(f)
        except Exception:
            return {}
        days = data.get('days') if isinstance(data, dict) else None
        out = {}
        if isinstance(days, dict):
            for day, counts in days.items():
                if not (isinstance(day, str) and re.match(r'^\d{4}-\d{2}-\d{2}$', day)) or not isinstance(counts, dict):
                    continue
                clean = {k: int(v) for k, v in counts.items()
                         if k in STAT_KEYS and isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0}
                out[day] = clean
        return out

    @staticmethod
    def day(now):
        import time
        return time.strftime('%Y-%m-%d', time.gmtime(now))

    def _bucket(self, now):
        import time
        return self._days.setdefault(self.day(time.time() if now is None else now), {})

    def add(self, key, n=1, now=None):
        if key not in STAT_KEYS:
            raise KeyError(key)
        with self._lock:
            b = self._bucket(now)
            b[key] = b.get(key, 0) + int(n)
            self._dirty = True

    def note_max(self, key, v, now=None):
        if key not in STAT_KEYS:
            raise KeyError(key)
        with self._lock:
            b = self._bucket(now)
            if int(v) > b.get(key, 0):
                b[key] = int(v)
                self._dirty = True

    def snapshot(self):
        with self._lock:
            return {'days': {d: dict(c) for d, c in sorted(self._days.items())}}

    def maybe_save(self, now):
        """Write the file if anything changed and the last write was a minute or more ago. True if written."""
        import json, logging, os
        with self._lock:
            if not self._dirty or (self._saved_at is not None and now - self._saved_at < STAT_SAVE_S):
                return False
            for d in sorted(self._days)[:-STAT_DAYS]:
                del self._days[d]
            data = json.dumps({'days': self._days}, sort_keys=True)
            self._saved_at = now
            tmp = self.path + '.tmp'
            try:
                with open(tmp, 'w') as f:
                    f.write(data)
                os.replace(tmp, self.path)
            except Exception as e:                 # counting must never cost the dashboard
                if not self._warned:
                    self._warned = True
                    logging.warning('[board] route stats not saved: %s', e)
                return False
            self._dirty = False
            return True
