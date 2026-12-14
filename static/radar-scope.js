/* PiLNK radar scope (AJ + Brain Trust, 13 Dec 2026).
   A round green-phosphor scope of the live sky: rotating sweep, fading trails, callsign / FL / type tags.
   Plain Canvas 2D on purpose: it has to run on Pi kiosk browsers that have no WebGL.
   This file is the pure part (no DOM): radar.html draws with it. Everything that comes off the radio
   (callsign, type) is treated as plain text - it is never put into HTML. */
(function (root) {
  'use strict';
  var RANGES = [10, 25, 50, 100];
  var EMERG = { '7500': 1, '7600': 1, '7700': 1 };
  var TRAIL_MAX = 120;          // points kept per plane (6 min at the 2 s feed is 180; 3 s apart is plenty)
  var PHOSPHOR_FLOOR = 0.18;    // a blip never fades out completely before the sweep comes round again
  var NO_LABEL_NM = 3.5;        // inside this the airport clutter is left unlabelled

  function project(c, lat, lon) {   // nm east / north of the centre (flat earth: fine to 100 nm)
    return { e: (lon - c.lon) * Math.cos(c.lat * Math.PI / 180) * 60, n: (lat - c.lat) * 60 };
  }
  function bearing(e, n) { var b = Math.atan2(e, n) * 180 / Math.PI; return (b + 360) % 360; }
  function toScreen(e, n, cx, cy, R, rangeNm) { return { x: cx + e / rangeNm * R, y: cy - n / rangeNm * R }; }

  // Plain printable letters, digits and a few separators only; nothing else from the radio survives.
  function cleanText(s, max) {
    if (s == null) return '';
    return String(s).replace(/[^A-Za-z0-9\-\/. ]/g, '').replace(/\s+/g, '').toUpperCase().slice(0, max || 8);
  }
  function callsign(a) {
    var c = cleanText(a && a.flight);
    return (!c || /^0+$/.test(c)) ? null : c;
  }
  function flightLevel(alt) {
    var n = typeof alt === 'number' && isFinite(alt) ? Math.max(0, Math.floor(alt / 100)) : 0;
    return ('00' + n).slice(-3);
  }
  function emergency(a) { var s = a && a.squawk != null ? String(a.squawk) : ''; return EMERG[s] ? s : null; }
  function onGround(a) { return a && a.alt_baro === 'ground'; }
  function shouldLabel(a, dNm) {
    if (cleanText(a && a.t, 4) === 'TWR') return false;
    if (emergency(a)) return true;                       // an emergency is always tagged, callsign or not
    if (!callsign(a)) return false;
    return !onGround(a) && dNm >= NO_LABEL_NM;
  }
  function cleanRange(v) { v = Number(v); return RANGES.indexOf(v) >= 0 ? v : 50; }
  function rings(range) { var s = range / 5, out = []; for (var i = 1; i <= 5; i++) out.push(s * i); return out; }

  // How bright a blip is: 1 just as the sweep passes its bearing, fading over the rest of the turn.
  function phosphor(blipBrg, sweepBrg) {
    var age = (((sweepBrg - blipBrg) % 360) + 360) % 360 / 360;   // 0 on the pass, nearly 1 just before the next
    return PHOSPHOR_FLOOR + (1 - PHOSPHOR_FLOOR) * Math.pow(1 - age, 1.6);
  }

  function Trails(keepSec) { this.keep = keepSec || 360; this.m = {}; }
  Trails.prototype.add = function (hex, lat, lon, t) {
    var a = this.m[hex] || (this.m[hex] = []), last = a[a.length - 1];
    if (last && last.lat === lat && last.lon === lon) return;   // the feed repeats a position it has not refreshed
    if (last && t < last.t) return;
    a.push({ lat: lat, lon: lon, t: t });
    if (a.length > TRAIL_MAX) a.splice(0, a.length - TRAIL_MAX);
  };
  Trails.prototype.get = function (hex) { return this.m[hex] || []; };
  Trails.prototype.prune = function (now) {
    var cut = now - this.keep;
    for (var k in this.m) { var a = this.m[k], i = 0; while (i < a.length && a[i].t < cut) i++; if (i) a.splice(0, i); if (!a.length) delete this.m[k]; }
  };
  Trails.prototype.keepOnly = function (hexes) {
    var keep = {}; hexes.forEach(function (h) { keep[h] = 1; });
    for (var k in this.m) if (!keep[k]) delete this.m[k];
  };

  // Data blocks: outermost first (the brief); a clash tries the other three corners before the tag is skipped.
  function placeLabels(cands, o) {
    var w = o.w, h = o.h, g = o.gap || 12, box = o.box, placed = [], out = [];
    var corners = [[g, -g - h], [g, g], [-g - w, -g - h], [-g - w, g]];   // up-right, down-right, up-left, down-left
    cands.slice().sort(function (a, b) { return ((b.prio ? 1 : 0) - (a.prio ? 1 : 0)) || (b.r - a.r); }).forEach(function (c) {
      for (var i = 0; i < 4; i++) {
        var bx = c.x + corners[i][0], by = c.y + corners[i][1];
        if (box) { if (bx < box[0] || by < box[1] || bx + w > box[2] || by + h > box[3]) continue; }
        var hit = placed.some(function (p) { return !(bx + w <= p[0] || p[0] + w <= bx || by + h <= p[1] || p[1] + h <= by); });
        if (hit) continue;
        placed.push([bx, by]); out.push({ id: c.id, x: c.x, y: c.y, bx: bx, by: by, corner: i }); return;
      }
    });
    return out;
  }

  function title(ap, mode) {
    if (mode === 'rx') return 'MY RECEIVER';
    if (!ap) return 'RADAR';
    var name = String(ap.name || '').replace(/\b(international|intl|airport|aerodrome|airfield|regional)\b/gi, '')
      .replace(/[^A-Za-z0-9 \-.']/g, '').replace(/\s+/g, ' ').trim().toUpperCase().slice(0, 24);
    var icao = cleanText(ap.icao, 4).toUpperCase();
    return ((icao ? icao + '  ' : '') + (name ? name + ' APPROACH' : 'APPROACH')).slice(0, 40);
  }

  var api = { RANGES: RANGES, TRAIL_MAX: TRAIL_MAX, PHOSPHOR_FLOOR: PHOSPHOR_FLOOR, NO_LABEL_NM: NO_LABEL_NM,
    project: project, bearing: bearing, toScreen: toScreen, cleanText: cleanText, callsign: callsign,
    flightLevel: flightLevel, emergency: emergency, onGround: onGround, shouldLabel: shouldLabel,
    cleanRange: cleanRange, rings: rings, phosphor: phosphor, Trails: Trails, placeLabels: placeLabels, title: title };
  if (typeof module === 'object' && module.exports) module.exports = api; else root.RadarScope = api;
})(this);
