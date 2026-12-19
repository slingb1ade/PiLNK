/* Heard, no position (#826, 18 Dec 2026).
 * The Traffic list shows only aircraft with a position. A very close aircraft
 * can overload the receiver so its position messages fail while other messages
 * still get through; it then drops off the list and the map. This names the
 * aircraft heard in the last MAX_SEEN_S seconds that have no position, strongest
 * signal first. rssi at or above STRONG_DBFS is the decoder's own "strong
 * signal" line (-3 dBFS), where overload starts. */
(function (root) {
  var MAX_SEEN_S = 30, STRONG_DBFS = -3;
  var NAME = /^[A-Za-z0-9][A-Za-z0-9.\/-]{0,11}$/, HEX = /^~?[0-9a-fA-F]{6}$/;

  function num(v) { return (typeof v === 'number' && isFinite(v)) ? v : null; }

  function list(aircraft) {
    var out = [];
    (Array.isArray(aircraft) ? aircraft : []).forEach(function (a) {
      if (!a || typeof a !== 'object') return;
      var hex = typeof a.hex === 'string' ? a.hex : '';
      if (!HEX.test(hex)) return;
      if (a.lat && a.lon) return;                       // same test as the Traffic list: it is shown there
      var seen = num(a.seen);
      if (seen === null || seen < 0 || seen > MAX_SEEN_S) return;
      var fl = typeof a.flight === 'string' ? a.flight.trim() : '';
      var reg = typeof a.r === 'string' ? a.r.trim() : '';
      var label = NAME.test(fl) ? fl : NAME.test(reg) ? reg : hex.toUpperCase();
      var alt = a.alt_baro === 'ground' ? 'ground' : (num(a.alt_baro) === null ? null : Math.round(a.alt_baro));
      var rssi = num(a.rssi);
      out.push({ key: hex.toLowerCase(), label: label, alt: alt, rssi: rssi, seen: seen,
                 strong: rssi !== null && rssi >= STRONG_DBFS });
    });
    out.sort(function (p, q) {
      if (p.rssi !== q.rssi) {
        if (p.rssi === null) return 1;
        if (q.rssi === null) return -1;
        return q.rssi - p.rssi;
      }
      return p.seen - q.seen;
    });
    return out;
  }

  function commas(n) { return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, ','); }

  function summary(items, max) {
    items = Array.isArray(items) ? items : [];
    var parts = items.slice(0, max).map(function (o) {
      var s = o.label;
      if (o.alt === 'ground') s += ' ground';
      else if (typeof o.alt === 'number') s += ' ' + commas(o.alt) + ' ft';
      if (o.strong) s += ' (strong)';
      return s;
    });
    var more = items.length - parts.length;
    return parts.join(' · ') + (more > 0 ? ' +' + more + ' more' : '');
  }

  var api = { list: list, summary: summary, MAX_SEEN_S: MAX_SEEN_S, STRONG_DBFS: STRONG_DBFS };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.HeardNoPos = api;
})(this);
