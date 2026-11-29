"""AJ 29 Nov 2026: limit airliners to their manufacturer's ceiling. AIRFRAME_LIMITS gets the airliner types the
fleet sees (aircraft_history, 22-29 Nov), each at the certified ceiling + about 2,000 ft. Speed never rejects an
airliner (800 kt: no airliner gets near it over the ground, and the records cap fastest at 750 anyway).
Real cases: UAL55 B763 57,900 (MME1, 29 Nov); P4-KHE E290 45,000 for 6 min (THORTIELEM) but 42,775 elsewhere."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_alt_record import run

# every airliner type the fleet saw in the week, with the highest believable altitude seen for it (real, not jumps)
FLEET = {'B737': 41000, 'B738': 41000, 'A320': 39000, 'A321': 39000, 'B38M': 41000, 'A21N': 39800, 'A20N': 39800,
         'E75L': 41000, 'A319': 39075, 'B763': 43000, 'B789': 43000, 'BCS3': 41000, 'B77W': 43000, 'B739': 41000,
         'A359': 43025, 'B772': 43000, 'B752': 42000, 'CRJ9': 41000, 'B77L': 43000, 'A333': 41000, 'A332': 41000,
         'CRJ7': 41000, 'B39M': 41000, 'B744': 43000, 'E190': 41000, 'B788': 43000, 'E295': 41000, 'B712': 33025,
         'E145': 37000, 'A35K': 41275, 'A339': 41025, 'CRJ2': 37550, 'A306': 38025, 'A388': 43000, 'E170': 39000,
         'B78X': 41025, 'BCS1': 40025, 'B748': 41025, 'E195': 41000, 'MD11': 40075, 'A343': 39025, 'B753': 38000,
         'B762': 39025, 'B764': 34000, 'CRJX': 36525, 'B733': 37025, 'E135': 37000, 'E75S': 35400, 'A318': 39050,
         'A337': 35000, 'MD88': 36075, 'DC93': 35050, 'SU95': 35025, 'E290': 42775, 'B734': 30050, 'A30B': 38025,
         'A19N': 39800, 'B722': 31025, 'B37M': 34000, 'B742': 28200, 'CRJ1': 32875, 'B735': 36025, 'B736': 37025,
         'A310': 33025}


def test_every_fleet_airliner_has_a_ceiling_that_keeps_its_real_highs():
    j = run('''
        out(lim={t: app.AIRFRAME_LIMITS.get(t) for t in %r})
    ''' % sorted(FLEET))
    missing = [t for t, v in j['lim'].items() if not v]
    assert not missing, missing
    too_low = [t for t, v in j['lim'].items() if v[0] < FLEET[t]]
    assert not too_low, too_low
    too_high = [t for t, v in j['lim'].items() if v[0] > 47100]          # nothing airline-shaped certified above FL451
    assert not too_high, too_high
    slow = [t for t, v in j['lim'].items() if v[1] < 800]
    assert not slow, slow


def test_ual55_b763_at_57900_is_impossible_but_43000_is_fine():
    j = run('''
        app.AIRCRAFT_DB['A92DFC'] = {'t': 'B763'}
        out(bad=app._airframe_implausible('A92DFC', 57900, 479), ok=app._airframe_implausible('A92DFC', 43000, 479))
    ''')
    assert j['bad'] and 'B763' in j['bad'] and j['ok'] is None, j


def test_ual55_with_its_type_never_reaches_the_record_even_if_held():
    # type known: the ceiling rejects 57,900 however long it is held (the jump rule would only hold it 90 s)
    j = run('''
        app.AIRCRAFT_DB['A92DFC'] = {'t': 'B763'}
        feed(*([[ac('a92dfc', 34000, 'UAL55', gs=479)]] * 12), step=16.5)
        feed(*([[ac('a92dfc', 57900, 'UAL55', gs=479)]] * 20), step=16.5)
        out(hi=hi())
    ''')
    assert j['hi'] == ['UAL55', 34000], j


def test_e290_p4khe_45000_rejected_42775_kept():
    j = run('''
        app.AIRCRAFT_DB['4844AE'] = {'t': 'E290'}
        out(bad=app._airframe_implausible('4844AE', 45000, 465), ok=app._airframe_implausible('4844AE', 42775, 423))
    ''')
    assert j['bad'] and j['ok'] is None, j


def test_airliner_jetstream_ground_speed_is_not_rejected():
    j = run('''
        app.AIRCRAFT_DB['C82744'] = {'t': 'B789'}
        out(r=app._airframe_implausible('C82744', 41000, 760))
    ''')
    assert j['r'] is None, j


def test_md90_is_the_airliner_not_a_helicopter():
    j = run('''
        app.AIRCRAFT_DB['A12345'] = {'t': 'MD90'}
        out(r=app._airframe_implausible('A12345', 35000, 470), lim=app.AIRFRAME_LIMITS.get('MD90'))
    ''')
    assert j['r'] is None and j['lim'][0] >= 37000, j


def test_bizjets_and_unknown_types_still_fall_through():
    # G700 really flies at 51,000; no entry means only the absolute gates and the jump rule apply
    j = run('''
        app.AIRCRAFT_DB['A12C57'] = {'t': 'GA7C'}
        out(r=app._airframe_implausible('A12C57', 51000, 480), lim=app.AIRFRAME_LIMITS.get('GA7C'))
    ''')
    assert j['r'] is None and j['lim'] is None, j
