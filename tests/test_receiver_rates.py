"""#853 node half: msgs_min / pos_min in the ping's node_stats.
pilnk.io (node-stats-lib.php) already reads node_stats.msgs_min / pos_min and
shows them in Station stats; nodes never sent them. Source: the decoder's
stats.json 'last1min' block (dump1090-fa or readsb)."""
import json, os, shutil, site, subprocess, sys, tempfile, textwrap, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def fa(messages=7450, g=300, l=120, start=1000.0, end=1060.0):
    """dump1090-fa shaped stats.json"""
    return {'last1min': {'start': start, 'end': end, 'messages': messages,
                         'cpr': {'global_ok': g, 'local_ok': l, 'global_bad': 3, 'surface': 0, 'airborne': 430},
                         'local': {'signal': -10.4, 'noise': -31.9}},
            'total': {'messages': 999999, 'cpr': {'global_ok': 88888, 'local_ok': 7777}}}


class Rates(unittest.TestCase):
    def setUp(self):
        import receiver_rates
        self.r = receiver_rates

    def test_dump1090_fa_shape(self):
        self.assertEqual(self.r.rates_from_stats(fa()), {'msgs_min': 7450.0, 'pos_min': 420.0})

    def test_readsb_position_count_wins_over_cpr(self):
        sj = fa(); sj['last1min']['position_count_total'] = 512
        self.assertEqual(self.r.rates_from_stats(sj)['pos_min'], 512.0)

    def test_short_window_is_scaled_to_per_minute(self):
        # just after a decoder restart last1min covers 30 s, not 60
        self.assertEqual(self.r.rates_from_stats(fa(messages=1000, g=40, l=10, end=1030.0)),
                         {'msgs_min': 2000.0, 'pos_min': 100.0})

    def test_tiny_window_gives_nothing(self):
        # a 2 s window would multiply noise by 30; report nothing instead
        self.assertEqual(self.r.rates_from_stats(fa(end=1002.0)), {'msgs_min': None, 'pos_min': None})

    def test_no_last1min_never_falls_back_to_total(self):
        sj = fa(); del sj['last1min']
        self.assertEqual(self.r.rates_from_stats(sj), {'msgs_min': None, 'pos_min': None})

    def test_rounded_to_one_decimal(self):
        out = self.r.rates_from_stats(fa(messages=1001, g=1, l=0, end=1059.0))
        self.assertEqual(out, {'msgs_min': 1018.0, 'pos_min': 1.0})

    def test_bad_values_are_none(self):
        for bad in (-5, True, 'lots', float('nan'), float('inf'), None, [1]):
            sj = fa(); sj['last1min']['messages'] = bad; sj['last1min']['cpr'] = {'global_ok': bad, 'local_ok': bad}
            self.assertEqual(self.r.rates_from_stats(sj), {'msgs_min': None, 'pos_min': None}, repr(bad))

    def test_one_cpr_half_missing_still_counts(self):
        sj = fa(); del sj['last1min']['cpr']['local_ok']
        self.assertEqual(self.r.rates_from_stats(sj)['pos_min'], 300.0)

    def test_not_a_dict(self):
        for bad in (None, [], 'x', 5, {'last1min': 'x'}):
            self.assertEqual(self.r.rates_from_stats(bad), {'msgs_min': None, 'pos_min': None})

    def test_read_rates_missing_and_bad_file(self):
        d = tempfile.mkdtemp()
        self.assertEqual(self.r.read_rates(os.path.join(d, 'nope.json')), {'msgs_min': None, 'pos_min': None})
        p = os.path.join(d, 'stats.json'); open(p, 'w').write('{not json')
        self.assertEqual(self.r.read_rates(p), {'msgs_min': None, 'pos_min': None})
        json.dump(fa(), open(p, 'w'))
        self.assertEqual(self.r.read_rates(p), {'msgs_min': 7450.0, 'pos_min': 420.0})


PRELUDE = '''
import json, os, sys
import app
def out(**kw):
    print('RESULT', json.dumps(kw), flush=True); os._exit(0)
'''


def run(body, stats=None):
    work = tempfile.mkdtemp(prefix='app-'); home = tempfile.mkdtemp(prefix='home-')
    shutil.copy(os.path.join(ROOT, 'app.py'), work)
    if os.path.exists(os.path.join(ROOT, 'receiver_rates.py')):
        shutil.copy(os.path.join(ROOT, 'receiver_rates.py'), work)
    json.dump({'lat': -36.9, 'lon': 174.8, 'aircraft_json_path': os.path.join(work, 'aircraft.json')}, open(os.path.join(work, 'config.json'), 'w'))
    open(os.path.join(work, 'aircraft.json'), 'w').write('{"aircraft": []}')
    if stats is not None:
        json.dump(stats, open(os.path.join(work, 'stats.json'), 'w'))
    dead = 'http://127.0.0.1:9'
    env = dict(os.environ, HOME=home, PYTHONUSERBASE=site.USER_BASE, PYTHONDONTWRITEBYTECODE='1', HTTPS_PROXY=dead, HTTP_PROXY=dead,
               https_proxy=dead, http_proxy=dead, NO_PROXY='127.0.0.1,localhost', no_proxy='127.0.0.1,localhost')
    p = subprocess.run([sys.executable, '-c', PRELUDE + textwrap.dedent(body)], cwd=work, env=env, capture_output=True, text=True, timeout=120)
    res = [l for l in p.stdout.splitlines() if l.startswith('RESULT ')]
    assert res, (p.stdout[-200:], p.stderr[-600:])
    return json.loads(res[0][7:])


class Ping(unittest.TestCase):
    def test_payload_carries_rates_from_stats_json(self):
        r = run("p = app.get_stats_payload(); out(m=p.get('msgs_min', 'ABSENT'), q=p.get('pos_min', 'ABSENT'))", stats=fa())
        self.assertEqual(r, {'m': 7450.0, 'q': 420.0})

    def test_payload_null_rates_when_no_stats_json(self):
        r = run("p = app.get_stats_payload(); out(m=p.get('msgs_min', 'ABSENT'), q=p.get('pos_min', 'ABSENT'), n=sorted(p))")
        self.assertEqual((r['m'], r['q']), (None, None))
        self.assertIn('hour_counts', r['n'])


if __name__ == '__main__':
    unittest.main()
