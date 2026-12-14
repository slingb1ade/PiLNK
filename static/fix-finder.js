/* PiLNK - Fix Finder (24 Nov 2026, AJ: "so i can start learning where the fixes that show up in
 * transcriptions are located").
 *
 *  - A small box on the 2D map: type a fix name, the map flies there and the fix lights up.
 *  - Fix names in the ATC "all calls" lines are underlined; tapping one lights it up the same way.
 *
 * Names and positions come only from what the dashboard already holds: the NZ fix file (2013 data,
 * static/fixes-nz.js), the AIRAC 2608 renames, the hand-entered fixes, the NZ VOR/NDB list and the fixes
 * this node learned from the planes (/api/datalink/fixes). Nothing is fetched, nothing leaves the node.
 * Transcript text is never put into HTML: lines are rebuilt from text nodes and spans.
 *
 * ASCII-only on purpose (the browser decodes this file with the page's charset) and no backslashes,
 * like datalink-card.js and datalink-fixes.js.
 */
(function () {
  'use strict';

  var DOT = String.fromCharCode(183), DEG = String.fromCharCode(176);
  var MAX_SUGGEST = 8;
  var NZ_NAME = /^[A-Z0-9]{2,5}$/;
  var LEARNED_NAME = /^[A-Z][A-Z0-9]{1,6}$/;
  var D2R = Math.PI / 180;

  // Fix names that are also ordinary English or ATC words: never underlined in an ATC line (the box still
  // finds them). Built 24 Nov 2026 by tools/skip_words.py from the 523 current NZ names against the 50,000
  // commonest English words (wordfreq) plus an ATC word list.
  var SKIP = ['BEGUM', 'BERRY', 'BIGHT', 'BLUNT', 'BRETT', 'BRILL', 'BROWN', 'BURLY', 'CABLE', 'CHUTE', 'CLARK',
    'CONGA', 'CONOR', 'COOKS', 'CREEK', 'CROWN', 'DOGGY', 'DUGAN', 'DUMMY', 'DUNNO', 'ELBOW', 'ELMER', 'FALLS',
    'FERNS', 'FIRTH', 'FLAKE', 'GLENN', 'GOOSE', 'GORGE', 'GRANT', 'GREEN', 'GRETA', 'GROVE', 'GUARD', 'HAWKE',
    'HEADS', 'HOBBS', 'HOOKS', 'HURST', 'IRISH', 'JAMIE', 'JOLLY', 'KELSO', 'KERRY', 'KYLIE', 'LAKES', 'LEECH',
    'LEGER', 'MANGA', 'MANGO', 'MARKS', 'MARLO', 'MAYOR', 'MITRE', 'MONKS', 'MOOSE', 'NEVIS', 'PARRA', 'PEAKS',
    'PINES', 'QUAIL', 'RILEY', 'ROCKY', 'SANDY', 'SHELL', 'SKEET', 'SNELL', 'STEED', 'STONY', 'SUPRA', 'SWEET',
    'WARDS', 'WEBER', 'WELLS', 'WHALE'];
  var SKIP_SET = {};
  SKIP.forEach(function (w) { SKIP_SET[w] = 1; });

  function num(v) { return typeof v === 'number' && isFinite(v); }
  function norm(q) { return (typeof q === 'string' ? q : '').trim().toUpperCase(); }
  function arr(v) { return Array.isArray(v) ? v : []; }

  // ---- index ---------------------------------------------------------------------------------------------
  function buildIndex(o) {
    o = o || {};
    var renames = (o.renames && typeof o.renames === 'object') ? o.renames : {};
    var out = [], fixAt = {};

    arr(o.nz).forEach(function (r) {
      if (!Array.isArray(r) || typeof r[0] !== 'string' || !NZ_NAME.test(r[0]) || !num(r[1]) || !num(r[2])) return;
      var e = { name: r[0], lat: r[1], lon: r[2], kind: 'fix', src: 'list' };
      var nn = renames[r[0]];
      if (typeof nn === 'string' && NZ_NAME.test(nn)) { e.name = nn; e.was = r[0]; }
      if (fixAt[e.name] !== undefined) return;
      fixAt[e.name] = out.length; out.push(e);
    });

    arr(o.manual).forEach(function (m) {
      if (!m || typeof m.name !== 'string' || !NZ_NAME.test(m.name) || !num(m.lat) || !num(m.lon)) return;
      if (fixAt[m.name] !== undefined) return;
      fixAt[m.name] = out.length; out.push({ name: m.name, lat: m.lat, lon: m.lon, kind: 'fix', src: 'manual' });
    });

    var navIds = {};
    arr(o.navaids).forEach(function (v) {
      if (!v || typeof v.name !== 'string' || !num(v.lat) || !num(v.lon)) return;
      var id = v.name.split(' ')[0];
      if (!NZ_NAME.test(id) || (v.type !== 'VOR' && v.type !== 'NDB')) return;
      navIds[id] = 1;
      var e = { name: id, lat: v.lat, lon: v.lon, kind: v.type, src: 'navaid' };
      if (typeof v.airfield === 'string' && v.airfield) e.airfield = v.airfield;
      out.push(e);
    });

    arr(o.learned).forEach(function (f) {
      if (!f || typeof f.name !== 'string' || !LEARNED_NAME.test(f.name) || navIds[f.name]) return;
      if (!num(f.lat) || !num(f.lon)) return;
      var n = (num(f.n) && f.n > 0) ? Math.floor(f.n) : 1;
      var i = fixAt[f.name];
      if (i !== undefined) {
        var e = out[i];
        e.lat = f.lat; e.lon = f.lon; e.src = 'learned'; e.n = n;
      } else {
        fixAt[f.name] = out.length;
        out.push({ name: f.name, lat: f.lat, lon: f.lon, kind: 'fix', src: 'learned', n: n });
      }
    });

    out.sort(function (a, b) { return a.name < b.name ? -1 : a.name > b.name ? 1 : 0; });
    return out;
  }

  // ---- search ----------------------------------------------------------------------------------------------
  function search(index, query, max) {
    var q = norm(query), lim = num(max) && max > 0 ? Math.floor(max) : MAX_SUGGEST;
    if (!q) return [];
    var groups = [[], [], [], []], seen = [];
    arr(index).forEach(function (e) {
      var was = e.was || '';
      var g = e.name === q ? 0 : was === q ? 1 : e.name.indexOf(q) === 0 ? 2 : (was && was.indexOf(q) === 0) ? 3 : -1;
      if (g >= 0) groups[g].push(e);
    });
    var out = [];
    groups.forEach(function (g) {
      g.forEach(function (e) {
        if (out.length < lim && seen.indexOf(e) < 0) { seen.push(e); out.push(e); }
      });
    });
    return out;
  }

  function lookup(index, name) {
    var q = norm(name), was = null, i, e;
    if (!q) return null;
    var list = arr(index);
    for (i = 0; i < list.length; i++) {
      e = list[i];
      if (e.name === q) return e;
      if (!was && e.was === q) was = e;
    }
    return was;
  }

  // ---- words in an ATC line ----------------------------------------------------------------------------------
  var fixMapFor = null, fixMap = {};
  function fixesByName(index) {
    if (index === fixMapFor) return fixMap;
    fixMapFor = index; fixMap = {};
    arr(index).forEach(function (e) { if (e.kind === 'fix' && fixMap[e.name] === undefined) fixMap[e.name] = e; });
    return fixMap;
  }
  function isWordChar(c) {
    return (c >= 48 && c <= 57) || (c >= 65 && c <= 90) || (c >= 97 && c <= 122);
  }
  function isLetters5(w) {
    if (w.length !== 5) return false;
    for (var i = 0; i < 5; i++) {
      var c = w.charCodeAt(i);
      if (!((c >= 65 && c <= 90) || (c >= 97 && c <= 122))) return false;
    }
    return true;
  }
  // Split text into runs; a run of letters/digits that is a 5-letter current fix name (not a common word) is
  // marked. Joining every t gives the text back exactly.
  function tokens(text, index) {
    var s = typeof text === 'string' ? text : '', out = [], i = 0, map = fixesByName(index);
    while (i < s.length) {
      var w = isWordChar(s.charCodeAt(i)), j = i + 1;
      while (j < s.length && isWordChar(s.charCodeAt(j)) === w) j++;
      var t = s.slice(i, j), fix = null;
      if (w && isLetters5(t)) {
        var up = t.toUpperCase();
        if (!SKIP_SET[up] && map[up]) fix = map[up];
      }
      out.push({ t: t, fix: fix });
      i = j;
    }
    return out;
  }

  // ---- card text --------------------------------------------------------------------------------------------
  function nmBetween(lat1, lon1, lat2, lon2) {
    var p1 = lat1 * D2R, p2 = lat2 * D2R, dp = p2 - p1, dl = (lon2 - lon1) * D2R;
    var h = Math.sin(dp / 2) * Math.sin(dp / 2) + Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) * Math.sin(dl / 2);
    return 3440.065 * 2 * Math.atan2(Math.sqrt(h), Math.sqrt(1 - h));
  }
  function bearing(lat1, lon1, lat2, lon2) {
    var p1 = lat1 * D2R, p2 = lat2 * D2R, dl = (lon2 - lon1) * D2R;
    var y = Math.sin(dl) * Math.cos(p2), x = Math.cos(p1) * Math.sin(p2) - Math.sin(p1) * Math.cos(p2) * Math.cos(dl);
    return (Math.atan2(y, x) / D2R + 360) % 360;
  }
  function pad3(n) { var s = String(n); while (s.length < 3) s = '0' + s; return s; }

  function sourceText(e) {
    if (e.src === 'learned') return 'learned from ' + e.n + (e.n === 1 ? ' flight' : ' flights');
    if (e.src === 'manual') return 'position not verified';
    if (e.src === 'navaid') return e.airfield || e.kind;
    return '2013 list';
  }
  function label(e) {
    if (e.kind !== 'fix') return e.name + ' ' + e.kind;
    return e.name + (e.was ? ' (was ' + e.was + ')' : '');
  }
  function describe(e, rxLat, rxLon) {
    if (!e) return '';
    var parts = [label(e)];
    if (num(rxLat) && num(rxLon)) {
      var d = Math.round(nmBetween(rxLat, rxLon, e.lat, e.lon));
      var b = d === 0 ? 0 : Math.round(bearing(rxLat, rxLon, e.lat, e.lon)) % 360;
      parts.push(d + ' nm ' + pad3(b) + DEG + ' from you');
    }
    parts.push(sourceText(e));
    return parts.join(' ' + DOT + ' ');
  }
  function notFound(query) {
    return 'No fix called ' + norm(query).slice(0, 20) + ' in the list. It may be newer than 2013.';
  }

  // ---- DOM: the box on the map -------------------------------------------------------------------------------
  var SVG_NS = 'http://www.w3.org/2000/svg';
  function make(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = text;
    return e;
  }
  function svgEl(tag, attrs) {
    var e = document.createElementNS(SVG_NS, tag);
    Object.keys(attrs).forEach(function (k) { e.setAttribute(k, attrs[k]); });
    return e;
  }
  function magnifier() {
    var s = svgEl('svg', { width: '18', height: '18', viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor',
      'stroke-width': '2' });
    s.appendChild(svgEl('circle', { cx: '10.5', cy: '10.5', r: '6.5' }));
    s.appendChild(svgEl('path', { d: 'M15.5 15.5L21 21' }));
    return s;
  }
  function suggestText(e) { return e.kind === 'fix' ? label(e) : e.name + ' ' + e.kind; }

  // o = {map, L, getIndex, rx, pulseMs, zoom}. getIndex() -> Entry[] (empty hides the box); rx() -> {lat, lon} or null.
  function mount(o) {
    var map = o.map, L = o.L, getIndex = o.getIndex, rx = o.rx || function () { return null; };
    var pulseMs = num(o.pulseMs) ? o.pulseMs : 10000, zoom = num(o.zoom) ? o.zoom : 9;
    var list = [], on = -1, timer = null, blurTimer = null;

    var root = make('div', 'ff-ctl');
    var btn = make('button', 'ff-btn');
    btn.type = 'button'; btn.title = 'Find an IFR fix'; btn.setAttribute('aria-label', 'Find an IFR fix');
    btn.appendChild(magnifier());
    var box = make('div', 'ff-box'), row = make('div', 'ff-row');
    var input = make('input', 'ff-input');
    input.type = 'text'; input.placeholder = 'Find fix'; input.maxLength = 12;
    input.setAttribute('aria-label', 'Find an IFR fix by name');
    input.setAttribute('autocomplete', 'off'); input.setAttribute('spellcheck', 'false');
    var x = make('button', 'ff-x', String.fromCharCode(215));
    x.type = 'button'; x.title = 'Clear'; x.setAttribute('aria-label', 'Clear');
    var sugg = make('ul', 'ff-sugg'), card = make('div', 'ff-card');
    sugg.style.display = 'none'; card.style.display = 'none';
    row.appendChild(input); row.appendChild(x);
    box.appendChild(row); box.appendChild(sugg); box.appendChild(card);
    root.appendChild(btn); root.appendChild(box);

    var layer = L.layerGroup().addTo(map);

    function index() { var ix = getIndex ? getIndex() : []; return Array.isArray(ix) ? ix : []; }
    function setCard(text) { card.textContent = text || ''; card.style.display = text ? '' : 'none'; }
    function drawSugg() {
      sugg.textContent = '';
      list.forEach(function (e, i) {
        var li = make('li', i === on ? 'ff-on' : '', suggestText(e));
        li.addEventListener('mousedown', function (ev) { ev.preventDefault(); });   // keep focus in the box
        li.addEventListener('click', function () { pick(e); });
        sugg.appendChild(li);
      });
      sugg.style.display = list.length ? '' : 'none';
    }
    function update() {
      list = search(index(), input.value);
      on = list.length ? 0 : -1;
      drawSugg();
    }
    function hideSugg() { list = []; on = -1; drawSugg(); }

    function show(e) {
      if (!e || !num(e.lat) || !num(e.lon)) return;
      layer.clearLayers();
      clearTimeout(timer);
      var wrap = make('div'), ring = make('div', 'ff-ring ff-pulse'), lbl = make('span', 'ff-lbl', e.name);
      wrap.appendChild(ring); wrap.appendChild(lbl);
      L.marker([e.lat, e.lon], { icon: L.divIcon({ className: 'ff-mark', html: wrap, iconSize: [26, 26], iconAnchor: [13, 13] }),
        interactive: false, keyboard: false, zIndexOffset: 1000 }).addTo(layer);
      timer = setTimeout(function () { ring.classList.remove('ff-pulse'); }, pulseMs);
      var r = rx() || {};
      setCard(describe(e, r.lat, r.lon));
      input.value = e.name; hideSugg();
      root.classList.add('ff-open');              // phones: the card and x show for a tapped name too
      var z = Math.max(map.getZoom(), zoom), sz = map.getSize();
      if (sz.x > 0 && sz.y > 0) map.flyTo([e.lat, e.lon], z, { duration: 0.8 });
      else map.setView([e.lat, e.lon], z, { animate: false });   // 2D map hidden (3D view): flyTo would go NaN
    }
    function pick(e) { show(e); input.blur(); }   // drop the phone keyboard once a fix is chosen
    function clear() {
      layer.clearLayers();
      clearTimeout(timer);
      input.value = '';
      hideSugg();
      setCard('');
      root.classList.remove('ff-open');
    }
    function enter() {
      if (on >= 0 && list[on]) { pick(list[on]); return; }
      var e = lookup(index(), input.value);
      if (e) { pick(e); return; }
      if (!norm(input.value)) return;
      layer.clearLayers(); clearTimeout(timer); hideSugg();
      setCard(notFound(input.value));
    }

    input.addEventListener('input', update);
    input.addEventListener('focus', function () { clearTimeout(blurTimer); if (input.value) update(); });
    input.addEventListener('blur', function () { blurTimer = setTimeout(hideSugg, 150); });
    input.addEventListener('keydown', function (ev) {
      ev.stopPropagation();                       // the dashboard's own keys stay quiet while typing
      if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
        ev.preventDefault();
        if (!list.length) return;
        on = Math.max(0, Math.min(list.length - 1, on + (ev.key === 'ArrowDown' ? 1 : -1)));
        drawSugg();
      } else if (ev.key === 'Enter') {
        ev.preventDefault(); enter();
      } else if (ev.key === 'Escape') {
        ev.preventDefault(); clear(); input.blur();
      }
    });
    x.addEventListener('click', function () { clear(); });
    btn.addEventListener('click', function () { root.classList.add('ff-open'); input.focus(); });

    var Ctl = L.Control.extend({ options: { position: 'topleft' }, onAdd: function () { return root; } });
    new Ctl().addTo(map);
    L.DomEvent.disableClickPropagation(root);
    L.DomEvent.disableScrollPropagation(root);

    function refresh() {
      var has = index().length > 0;
      root.style.display = has ? '' : 'none';
      if (!has) clear();
    }
    refresh();
    return { el: root, show: show, clear: clear, refresh: refresh };
  }

  // ---- DOM: an ATC line with tappable fix names ---------------------------------------------------------------
  // Fills el with text nodes; marked words become span.atc-fix. Text is never parsed as HTML.
  function renderText(el, text, index, onPick) {
    if (!el) return;
    tokens(text, index).forEach(function (k) {
      if (!k.fix) { el.appendChild(document.createTextNode(k.t)); return; }
      var f = k.fix, s = make('span', 'atc-fix', k.t);
      s.setAttribute('role', 'button'); s.tabIndex = 0; s.title = 'Show ' + f.name + ' on the map';
      s.addEventListener('click', function (ev) { ev.stopPropagation(); if (onPick) onPick(f); });
      s.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); ev.stopPropagation(); if (onPick) onPick(f); }
      });
      el.appendChild(s);
    });
  }

  var api = {
    SKIP: SKIP, buildIndex: buildIndex, search: search, lookup: lookup, tokens: tokens,
    describe: describe, notFound: notFound, mount: mount, renderText: renderText
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else window.fixFinder = api;
}());
