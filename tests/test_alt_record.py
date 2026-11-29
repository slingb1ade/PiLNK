"""JG thread 98: the day's 'highest' record took single bad altitude frames.
Real cases from aircraft_history 25 Nov 2026:
  SWA2101 (B737)  17,750 ft descending, next snapshot 59,500 (gs 0)        -> JMK leaderboard
  ANZ675  (A320)  28,475 ft climbing, one frame 58,900, then 29,325        -> LINKLABS
  ZK-IKO  (G2CA Cabri G2) 0 ft, then 50,175 held for 3.5 min (transponder) -> EpsomHub
app.py is imported in a subprocess from a throwaway copy; the stats clock is driven by the test."""
import json, os, shutil, site, subprocess, sys, tempfile, textwrap

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PRELUDE = '''
import json, os, sys, time
import app
T = [1000.0]
app._stats_clock = lambda: T[0]
def ac(hex, alt, cs=None, gs=400, rate=0):
    return {'hex': hex, 'flight': cs or hex, 'alt_baro': alt, 'gs': gs, 'baro_rate': rate}
def feed(*frames, step=15):
    for f in frames:
        app.compute_node_stats(f); T[0] += step
def hi():
    h = app.node_stats['highest']; return None if not h else [h['cs'], h['val']]
def out(**kw):
    print('RESULT', json.dumps(kw), flush=True); os._exit(0)
'''


def run(body):
    work = tempfile.mkdtemp(prefix='app-'); home = tempfile.mkdtemp(prefix='home-')
    shutil.copy(os.path.join(ROOT, 'app.py'), work)
    json.dump({'lat': -36.9, 'lon': 174.8, 'aircraft_json_path': os.path.join(work, 'aircraft.json')}, open(os.path.join(work, 'config.json'), 'w'))
    open(os.path.join(work, 'aircraft.json'), 'w').write('{"aircraft": []}')
    dead = 'http://127.0.0.1:9'
    env = dict(os.environ, HOME=home, PYTHONUSERBASE=site.USER_BASE, PYTHONDONTWRITEBYTECODE='1', HTTPS_PROXY=dead, HTTP_PROXY=dead,
               https_proxy=dead, http_proxy=dead, NO_PROXY='127.0.0.1,localhost', no_proxy='127.0.0.1,localhost')
    p = subprocess.run([sys.executable, '-c', PRELUDE + textwrap.dedent(body)], cwd=work, env=env, capture_output=True, text=True, timeout=120)
    res = [l for l in p.stdout.splitlines() if l.startswith('RESULT ')]
    assert res, (p.stdout[-200:], p.stderr[-600:])
    return json.loads(res[0][7:])


def test_swa2101_spike_is_not_a_record():
    j = run('''
        feed([ac('ac287c', 20300, 'SWA2101')], [ac('ac287c', 17750, 'SWA2101')], [ac('ac287c', 17750, 'SWA2101')],
             [ac('ac287c', 59500, 'SWA2101', gs=0)])
        out(hi=hi())
    ''')
    assert j['hi'] == ['SWA2101', 17750], j   # the first frame has nothing to follow on from


def test_anz675_one_frame_spike_mid_climb():
    j = run('''
        feed([ac('c8221a', 28475, 'ANZ675')], [ac('c8221a', 28475, 'ANZ675')], [ac('c8221a', 58900, 'ANZ675')],
             [ac('c8221a', 29325, 'ANZ675')], [ac('c8221a', 29325, 'ANZ675')])
        out(hi=hi())
    ''')
    assert j['hi'] == ['ANZ675', 29325], j


def test_stuck_bad_altitude_never_counts_even_after_minutes():
    # ZK-IKO's transponder held 50,175 for 3.5 min; no type entry, so only the jump rule can catch it
    j = run('''
        feed(*([[ac('c82a86', 0, 'ZKIKO', gs=55)]] * 3), step=8)
        feed(*([[ac('c82a86', 50175, 'ZKIKO', gs=60)]] * 26), step=8)
        out(hi=hi())
    ''')
    assert j['hi'] is None, j


def test_cabri_g2_has_a_ceiling():
    j = run('''
        app.AIRCRAFT_DB['C82A86'] = {'t': 'G2CA'}
        out(reason=app._airframe_implausible('C82A86', 50175, 60), ok=app._airframe_implausible('C82A86', 3000, 90))
    ''')
    assert j['reason'] and 'G2CA' in j['reason'] and j['ok'] is None, j


def test_real_climb_still_sets_records():
    j = run('''
        feed(*[[ac('7c6b0e', a, 'QFA44', rate=1500)] for a in range(30000, 38001, 400)])
        out(hi=hi())
    ''')
    assert j['hi'] == ['QFA44', 38000], j


def test_first_seen_at_cruise_counts_from_its_second_frame():
    j = run('''
        feed([ac('a1b2c3', 45025, 'BVR808')])
        one = hi()
        feed([ac('a1b2c3', 45025, 'BVR808')])
        out(one=one, two=hi())
    ''')
    assert j['one'] is None and j['two'] == ['BVR808', 45025], j


def test_fast_climber_within_budget_counts():
    # 6,000 ft/min over 15 s = 1,500 ft, plus the 1,500 ft allowance
    j = run('''
        feed([ac('ae1234', 20000, 'RCH1')], [ac('ae1234', 22900, 'RCH1')])
        out(hi=hi())
    ''')
    assert j['hi'] == ['RCH1', 22900], j


def test_aircraft_lost_and_found_starts_fresh():
    j = run('''
        feed([ac('c80001', 10000, 'NZ1')])
        T[0] += 600
        feed([ac('c80001', 37000, 'NZ1')], [ac('c80001', 37000, 'NZ1')])
        out(hi=hi())
    ''')
    assert j['hi'] == ['NZ1', 37000], j


def test_tracker_forgets_aircraft_not_seen_for_5_min():
    j = run('''
        feed(*[[ac('%06x' % i, 30000)] for i in range(50)], step=1)
        n_before = len(app._alt_track)
        T[0] += 600
        feed([ac('ffffff', 30000)])
        out(before=n_before, after=len(app._alt_track))
    ''')
    assert j['before'] == 50 and j['after'] == 1, j



def test_distrusted_aircraft_is_trusted_again_after_5_min_unseen():
    # stuck on a jump -> never counts; gone 320 s (prune not yet run) -> a fresh start, counts again
    j = run('''
        feed(*([[ac('c82a86', 0, 'ZKIKO', gs=55)]] * 2), step=8)
        feed(*([[ac('c82a86', 50175, 'ZKIKO', gs=60)]] * 15), step=8)
        stuck = app._alt_track['c82a86']['ok']
        T[0] += 320; app._alt_prune_at[0] = T[0] - 1
        feed([ac('c82a86', 3000, 'ZKIKO', gs=90)], [ac('c82a86', 3100, 'ZKIKO', gs=90)])
        out(stuck=stuck, hi=hi())
    ''')
    assert j['stuck'] is False and j['hi'] == ['ZKIKO', 3100], j


def test_ual55_level_at_34000_then_57900_is_not_a_record():
    # MME1's node (piaware), 29 Nov 2026 02:36-02:40 NZDT: UAL55 (B763) level at 34,000 for 3 minutes,
    # then 57,900 for three frames (the first still at 479 kt, then gs 0). It topped Today's Records.
    j = run('''
        feed(*([[ac('a92dfc', 34000, 'UAL55', gs=479)]] * 12), step=16.5)
        feed([ac('a92dfc', 57900, 'UAL55', gs=479)], [ac('a92dfc', 57900, 'UAL55', gs=0)],
             [ac('a92dfc', 57900, 'UAL55', gs=0)], step=16.5)
        out(hi=hi())
    ''')
    assert j['hi'] == ['UAL55', 34000], j


def test_g700_smooth_climb_to_its_real_ceiling_counts():
    # ELAKE-BOWENSMILL, 29 Nov 2026 04:08 NZDT: GLF20 (Gulfstream G700, ceiling 51,000 ft) climbing smoothly.
    # A real high must still be a record: the gate rejects jumps, not big numbers.
    j = run('''
        feed(*[[ac('a12c57', a, 'GLF20', gs=480, rate=600)] for a in (50300, 50600, 50700, 50900, 51000, 51000, 51000)],
             step=17)
        out(hi=hi())
    ''')
    assert j['hi'] == ['GLF20', 51000], j
