"""#826: aircraft the receiver hears but has no position for.

The dashboard lists only aircraft with a lat/lon, so a very close aircraft that
overloads the receiver (its position messages fail) simply vanishes. The
'Heard, no position' line under the Traffic list names them instead.
static/heard-nopos.js holds the rules; these tests run it under node."""
import json, os, re, shutil, subprocess, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JS = os.path.join(ROOT, 'static', 'heard-nopos.js')
NODE = shutil.which('node')


def call(fn, *args):
    if not NODE:
        raise unittest.SkipTest('node not installed')
    src = "const H=require(%s);process.stdout.write(JSON.stringify(H.%s(...%s)))" % (
        json.dumps(JS), fn, json.dumps(list(args)))
    p = subprocess.run([NODE, '-e', src], capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr[-500:]
    return json.loads(p.stdout)


def ac(hex_, **kw):
    a = {'hex': hex_, 'seen': 1.0}
    a.update(kw)
    return a


class Rules(unittest.TestCase):
    def test_only_aircraft_without_position(self):
        out = call('list', [ac('c81234', flight='ANZ123 ', lat=-36.9, lon=174.8),
                            ac('c85678', flight='JST45 ')])
        self.assertEqual([o['label'] for o in out], ['JST45'])

    def test_label_falls_back_to_reg_then_hex(self):
        out = call('list', [ac('c80001', r='ZK-ABC', rssi=-5), ac('c80002', rssi=-6)])
        self.assertEqual([o['label'] for o in out], ['ZK-ABC', 'C80002'])

    def test_stale_aircraft_left_out(self):
        # dump1090 keeps an aircraft for minutes after its last message
        out = call('list', [ac('c80001', seen=31), ac('c80002', seen=30)])
        self.assertEqual([o['label'] for o in out], ['C80002'])

    def test_missing_seen_left_out(self):
        a = ac('c80001'); del a['seen']
        self.assertEqual(call('list', [a]), [])

    def test_strongest_first_then_freshest(self):
        out = call('list', [ac('c80001', rssi=-20, seen=0.5), ac('c80002', rssi=-1.5, seen=9),
                            ac('c80003', seen=2), ac('c80004', seen=0.2)])
        self.assertEqual([o['label'] for o in out], ['C80002', 'C80001', 'C80004', 'C80003'])

    def test_strong_flag_at_minus_3_dbfs(self):
        out = call('list', [ac('c80001', rssi=-2.9), ac('c80002', rssi=-3.0), ac('c80003', rssi=-3.1)])
        self.assertEqual({o['label']: o['strong'] for o in out}, {'C80001': True, 'C80002': True, 'C80003': False})

    def test_altitude_carried_ground_and_bad_values_dropped(self):
        out = call('list', [ac('c80001', alt_baro=2400), ac('c80002', alt_baro='ground'), ac('c80003', alt_baro='x')])
        self.assertEqual({o['label']: o['alt'] for o in out}, {'C80001': 2400, 'C80002': 'ground', 'C80003': None})

    def test_zero_position_counts_as_none_like_the_list(self):
        # the Traffic list drops a.lat==0 / a.lon==0 (falsy); this line must pick them up, not lose them
        out = call('list', [ac('c80001', lat=0, lon=174.8), ac('c80002', lat=-36.9, lon=None)])
        self.assertEqual(sorted(o['label'] for o in out), ['C80001', 'C80002'])

    def test_no_hex_and_junk_ignored(self):
        self.assertEqual(call('list', [None, 5, 'x', {'seen': 1}, ac('')]), [])
        self.assertEqual(call('list', None), [])

    def test_label_is_text_only(self):
        out = call('list', [ac('c80001', flight='<b>x</b>')])
        self.assertEqual(out[0]['label'], 'C80001')   # junk callsign falls back to hex

    def test_summary_text(self):
        items = call('list', [ac('c80001', flight='ANZ1', rssi=-1, alt_baro=1200), ac('c80002', flight='JST2', rssi=-9)])
        self.assertEqual(call('summary', items, 8), 'ANZ1 1,200 ft (strong) · JST2')

    def test_summary_caps_and_counts_the_rest(self):
        items = call('list', [ac('c8%04d' % i, flight='F%d' % i, rssi=-10 - i) for i in range(1, 6)])
        self.assertEqual(call('summary', items, 3), 'F1 · F2 · F3 +2 more')

    def test_summary_empty(self):
        self.assertEqual(call('summary', [], 8), '')


class Wiring(unittest.TestCase):
    def setUp(self):
        self.html = open(os.path.join(ROOT, 'templates', 'index.html')).read()

    def test_script_loaded(self):
        self.assertRegex(self.html, r'<script src="/static/heard-nopos\.js\?v=[^"]+"></script>')

    def test_box_sits_above_the_traffic_list(self):
        i, j = self.html.find('id="heardNoPos"'), self.html.find('<div id="flightList">')
        self.assertTrue(0 < i < j, (i, j))

    def test_update_flights_paints_it_from_the_full_payload(self):
        body = self.html[self.html.find('function updateFlights(){'):]
        body = body[:body.find('\nfunction ')]
        m = re.search(r'^[ \t]*hnpPaint\(data\.aircraft\);', body, re.M)
        self.assertTrue(m, 'hnpPaint(data.aircraft) is not called')
        # painted before the early return for an empty list, so it still shows when nothing has a position
        self.assertLess(m.start(), body.find("No aircraft found"))

    def paint(self, stub_items, summary):
        """Run the page's own hnpPaint() (and watchEsc) against a fake box under node."""
        if not NODE:
            raise unittest.SkipTest('node not installed')
        fn = self.html[self.html.find('function hnpPaint('):]
        fn = fn[:fn.find('\n}\n') + 3]
        esc = re.search(r'function watchEsc\(s\)\{[^\n]*\n', self.html).group(0)
        src = ("const box={style:{display:'none'},innerHTML:'old'};"
               "global.document={getElementById:id=>id==='heardNoPos'?box:null};"
               "global.window=global;"
               "window.HeardNoPos={list:()=>%s,summary:()=>%s};" % (json.dumps(stub_items), json.dumps(summary))
               + esc + fn + "hnpPaint([]);process.stdout.write(JSON.stringify(box));")
        p = subprocess.run([NODE, '-e', src], capture_output=True, text=True, timeout=30)
        assert p.returncode == 0, p.stderr[-500:]
        return json.loads(p.stdout)

    def test_paint_shows_count_and_escapes(self):
        box = self.paint([{'label': 'A'}, {'label': 'B'}], 'A <i>x</i> \u00b7 B')
        self.assertEqual(box['style']['display'], 'block')
        self.assertIn('HEARD, NO POSITION \u00b7 2', box['innerHTML'])
        self.assertIn('A &lt;i&gt;x&lt;/i&gt;', box['innerHTML'])
        self.assertNotIn('<i>', box['innerHTML'])

    def test_paint_hides_and_clears_when_empty(self):
        box = self.paint([], '')
        self.assertEqual(box, {'style': {'display': 'none'}, 'innerHTML': ''})


if __name__ == '__main__':
    unittest.main()
