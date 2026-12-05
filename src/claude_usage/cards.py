"""Account cards and the bar meter as PNG images for SwiftBar, drawn by AppKit (macOS).

Python's standard library cannot draw text, so the drawing runs in osascript's JavaScript for
Automation with the system font, once per menu, for a light and a dark appearance. Anything that
goes wrong returns None and the menu falls back to its text lines.
"""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

from .view import CRIT_COLOR, OK_COLOR, WARN_COLOR, Card

OSASCRIPT = "/usr/bin/osascript"
PAINT_TIMEOUT = 20
CARD_LEVELS = {OK_COLOR: "ok", WARN_COLOR: "warn", CRIT_COLOR: "crit"}


@dataclass(frozen=True)
class Painted:
    """Base64 PNGs, each a (light appearance, dark appearance) pair."""
    cards: Tuple[Tuple[str, str], ...]  # one per card, in order
    meter: Optional[Tuple[str, str]]    # the bar meter, None when none was asked for


class CardPainter:
    """Paints cards through osascript (run: subprocess.run, or a fake in tests)."""

    def __init__(self, warn: float, crit: float, run: Callable[..., Any] = subprocess.run,
                 osascript: str = OSASCRIPT):
        """warn, crit: where the bar meter turns yellow and orange."""
        self._warn = warn
        self._crit = crit
        self._run = run
        self._osascript = osascript

    def paint(self, cards: Sequence[Card], meter: Optional[float],
              colored: bool) -> Optional[Painted]:
        """meter: the percentage the bar meter shows, None for no meter. colored: the big
        numbers take their level color, as the menu text does with colors on."""
        spec = {"cards": [card_spec(c) for c in cards], "meter": meter, "colored": colored,
                "warn": self._warn, "crit": self._crit}
        try:
            out = self._run([self._osascript, "-l", "JavaScript", "-e", PAINT_SCRIPT,
                             json.dumps(spec)], capture_output=True, text=True,
                            timeout=PAINT_TIMEOUT)
            if out.returncode != 0:
                return None
            data = json.loads(out.stdout)
            images = tuple((str(a), str(b)) for a, b in data["cards"])
            gauge = data.get("meter")
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
            return None
        if len(images) != len(cards) or not all(a and b for a, b in images):
            return None
        return Painted(images, (str(gauge[0]), str(gauge[1])) if gauge else None)


def card_spec(card: Card) -> Dict[str, Any]:
    """A card as the drawing script reads it: texts and level names, no colors."""
    return {"short": card.short, "label": card.label, "detail": card.detail,
            "badge": card.badge, "badgeLevel": CARD_LEVELS.get(card.badge_color or "", ""),
            "note": card.note,
            "limits": [{"name": x.name, "pct": x.pct, "value": x.value, "reset": x.reset,
                        "level": CARD_LEVELS.get(x.color or "", ""), "hot": x.hot}
                       for x in card.limits]}


# Layout in points, drawn at 2x. Colors: light and dark shades of the Figma design (file "AI
# Usage", section "SwiftBar menu - cards"); the levels match xbar.SWIFTBAR_COLORS.
PAINT_SCRIPT = r"""
ObjC.import('AppKit');
var PAL = {
  card: ['#FFFFFF', '#3A3A3C'], line: ['#DCDCE0', '#48484A'], text: ['#1D1D1F', '#F5F5F7'],
  text2: ['#6E6E73', '#AEAEB2'], track: ['#E3E3E8', '#505054'],
  ok: ['#248A3D', '#30D158'], warn: ['#B8860B', '#FFD60A'], crit: ['#C93400', '#FF9F0A'],
  warnSoft: ['#FFF3D1', '#4A3F12'], critSoft: ['#FFE6D9', '#4D2C10'],
  warnInk: ['#7A5800', '#FFD60A'], critInk: ['#A12A00', '#FF9F0A']
};
var W = 340, PADX = 14, PADT = 10, PADB = 12, GAP = 10, SCALE = 2;
var MEDIUM = 0.23, SEMIBOLD = 0.3, BOLD = 0.4;

function color(hex, alpha) {
  var n = parseInt(hex.slice(1), 16);
  return $.NSColor.colorWithSRGBRedGreenBlueAlpha(((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255,
                                                  (n & 255) / 255, alpha === undefined ? 1 : alpha);
}
// The color at pct along stops [[pct, hex], ...], blended between its two neighbours.
function mix(stops, pct) {
  for (var i = 1; i < stops.length; i++) {
    var a = stops[i - 1], b = stops[i];
    if (pct <= b[0]) {
      var t = b[0] > a[0] ? (pct - a[0]) / (b[0] - a[0]) : 1;
      var x = parseInt(a[1].slice(1), 16), y = parseInt(b[1].slice(1), 16);
      var ch = function (s) { return (((x >> s) & 255) * (1 - t) + ((y >> s) & 255) * t) / 255; };
      return $.NSColor.colorWithSRGBRedGreenBlueAlpha(ch(16), ch(8), ch(0), 1);
    }
  }
  return color(stops[stops.length - 1][1]);
}
function font(size, weight, digits) {
  return digits ? $.NSFont.monospacedDigitSystemFontOfSizeWeight(size, weight)
                : $.NSFont.systemFontOfSizeWeight(size, weight);
}
function attrs(f, c) {
  var p = $.NSMutableParagraphStyle.alloc.init;
  p.setLineBreakMode($.NSLineBreakByTruncatingTail);
  var d = $.NSMutableDictionary.alloc.init;
  d.setObjectForKey(f, $.NSFontAttributeName);
  d.setObjectForKey(c, $.NSForegroundColorAttributeName);
  d.setObjectForKey(p, $.NSParagraphStyleAttributeName);
  return d;
}
// NSAttributedString does not bridge to JXA; an NSString drawn with its attributes does.
function str(s, f, c) { return {s: $(s), a: attrs(f, c)}; }
function width(t) { return t.s.sizeWithAttributes(t.a).width; }
function symbol(name, size, c) {
  try {
    var img = $.NSImage.imageWithSystemSymbolNameAccessibilityDescription(name, $(name));
    if (!img || img.isNil()) return null;
    img = img.imageWithSymbolConfiguration(
      $.NSImageSymbolConfiguration.configurationWithPointSizeWeight(size, SEMIBOLD));
    var s = img.size, out = $.NSImage.alloc.initWithSize(s), r = $.NSMakeRect(0, 0, s.width, s.height);
    out.lockFocus;
    img.drawInRect(r);
    c.set;
    $.NSRectFillUsingOperation(r, $.NSCompositingOperationSourceAtop);
    out.unlockFocus;
    return out;
  } catch (e) { return null; }
}

// Measured layout of one card, the same for both appearances.
function layout(card) {
  var rows = [], y = PADT + 20;
  if (card.note) { rows.push({kind: 'note', top: y + GAP}); y += GAP + 18; }
  card.limits.forEach(function (l) {
    var top = y + GAP;
    if (l.pct === null) { rows.push({kind: 'none', top: top, l: l}); y = top + 18; return; }
    rows.push({kind: 'limit', top: top, l: l});
    y = top + 24 + 5 + 6;  // one line (name, reset, %), a gap, the bar
  });
  return {rows: rows, h: y + PADB};
}

function bitmap(w, h, draw) {
  var rep = $.NSBitmapImageRep.alloc.initWithBitmapDataPlanesPixelsWidePixelsHighBitsPerSampleSamplesPerPixelHasAlphaIsPlanarColorSpaceNameBytesPerRowBitsPerPixel(
    null, w * SCALE, h * SCALE, 8, 4, true, false, $.NSDeviceRGBColorSpace, 0, 0);
  rep.size = $.NSMakeSize(w, h);
  $.NSGraphicsContext.saveGraphicsState;
  $.NSGraphicsContext.setCurrentContext($.NSGraphicsContext.graphicsContextWithBitmapImageRep(rep));
  draw();
  $.NSGraphicsContext.restoreGraphicsState;
  return rep.representationUsingTypeProperties($.NSBitmapImageFileTypePNG, $({}))
            .base64EncodedStringWithOptions(0).js;
}

function paintCard(card, dark, colored) {
  var k = dark ? 1 : 0, P = function (n) { return color(PAL[n][k]); };
  var L = layout(card), H = L.h;
  function Y(top, h) { return H - top - h; }
  function rect(x, top, w, h, r, fill) {
    fill.setFill;
    $.NSBezierPath.bezierPathWithRoundedRectXRadiusYRadius($.NSMakeRect(x, Y(top, h), w, h), r, r).fill;
  }
  function text(t, x, top, w, h) {
    if (w > 0) t.s.drawInRectWithAttributes($.NSMakeRect(x, Y(top, h), w, h), t.a);
  }
  function icon(img, x, top, h) {
    if (!img) return 0;
    var s = img.size;
    img.drawInRect($.NSMakeRect(x, Y(top + (h - s.height) / 2, s.height), s.width, s.height));
    return s.width;
  }
  return bitmap(W, H, function () {
    var box = $.NSBezierPath.bezierPathWithRoundedRectXRadiusYRadius($.NSMakeRect(0.5, 0.5, W - 1, H - 1), 12, 12);
    P('card').setFill; box.fill;
    P('line').setStroke; box.setLineWidth(1); box.stroke;
    var inner = W - 2 * PADX, right = W - PADX, badgeW = 0;
    if (card.badge) {
      var lv = card.badgeLevel === 'crit' ? 'crit' : 'warn';
      var bt = str(card.badge, font(12, SEMIBOLD), P(lv + 'Ink'));
      var bi = symbol(lv === 'crit' ? 'xmark.octagon.fill' : 'exclamationmark.triangle.fill', 11, P(lv + 'Ink'));
      var iw = bi ? bi.size.width + 4 : 0;
      badgeW = 6 + iw + width(bt) + 8;
      rect(right - badgeW, PADT - 1, badgeW, 22, 6, P(lv + 'Soft'));
      icon(bi, right - badgeW + 6, PADT - 1, 22);
      text(bt, right - badgeW + 6 + iw, PADT + 2, width(bt) + 2, 16);
    }
    var room = inner - (badgeW ? badgeW + 8 : 0), x0 = PADX;
    [str(card.short, font(13, BOLD), P('text')), str(card.label, font(13, MEDIUM), P('text')),
     card.detail ? str(card.detail, font(12, 0), P('text2')) : null].forEach(function (t) {
      if (!t || room <= 0) return;
      var w = Math.min(width(t) + 1, room);
      text(t, x0, PADT + (t.a.objectForKey($.NSFontAttributeName).pointSize < 13 ? 2 : 1), w, 18);
      x0 += w + 6; room -= w + 6;
    });
    var clock = symbol('clock', 10, P('text2')), flame = symbol('flame.fill', 11, P('crit'));
    L.rows.forEach(function (row) {
      if (row.kind === 'note') { text(str(card.note, font(13, 0), P('text2')), PADX, row.top, inner, 18); return; }
      var l = row.l;
      if (row.kind === 'none') {
        var v = str(l.value, font(13, 0), P('text2'));
        text(str(l.name, font(13, MEDIUM), P('text')), PADX, row.top, inner - width(v) - 8, 18);
        text(v, right - width(v) - 1, row.top, width(v) + 2, 18);
        return;
      }
      var lv = l.level || 'ok';
      var pct = str(l.value, font(20, BOLD, true), colored ? P(lv) : P('text'));
      var pw = width(pct);
      text(pct, right - pw - 1, row.top - 1, pw + 2, 26);
      var end = right - pw - 10;  // the name and the reset stay left of the %
      var nm = str(l.name, font(13, MEDIUM), P('text')), nw = Math.min(width(nm) + 1, end - PADX);
      text(nm, PADX, row.top + 4, nw, 17);
      var x = PADX + nw + 10;
      if (l.reset && end - x > 40) {
        x += icon(clock, x, row.top + 4, 17) + 4;
        var r = str(l.reset, font(12, 0), P('text2'));
        var rw = Math.min(width(r) + 1, end - x - (l.hot ? 18 : 0));
        text(r, x, row.top + 5, rw, 16);
        x += rw + 4;
      }
      if (l.hot && end - x >= 12) icon(flame, x, row.top + 4, 17);
      var by = row.top + 24 + 5;
      rect(PADX, by, inner, 6, 3, P('track'));
      var fw = Math.max(0, Math.min(1, l.pct / 100)) * inner;
      if (fw > 0) rect(PADX, by, Math.max(6, fw), 6, 3, P(lv));
    });
  });
}

// The bar meter: a capsule filled up to pct, green into yellow at warn and orange at crit.
function paintMeter(pct, warn, crit, dark) {
  var k = dark ? 1 : 0, w = 28, h = 9;
  return bitmap(w + 3, h, function () {  // 3 clear points keep the numbers off the meter
    var shape = $.NSBezierPath.bezierPathWithRoundedRectXRadiusYRadius($.NSMakeRect(0, 0, w, h), h / 2, h / 2);
    (dark ? $.NSColor.colorWithWhiteAlpha(1, 0.28) : $.NSColor.colorWithWhiteAlpha(0, 0.18)).setFill;
    shape.fill;
    var fw = Math.max(0, Math.min(1, pct / 100)) * w;
    if (fw <= 0) return;
    $.NSGraphicsContext.saveGraphicsState;
    shape.addClip;
    $.NSBezierPath.clipRect($.NSMakeRect(0, 0, Math.max(h, fw), h));
    // initWithColorsAndLocations is variadic, which JXA cannot call: evenly spaced stops instead.
    var stops = [[0, PAL.ok[k]], [Math.max(0, warn - 15), PAL.ok[k]], [warn, PAL.warn[k]],
                 [crit, PAL.crit[k]], [100, PAL.crit[k]]], colors = [];
    for (var i = 0; i <= 20; i++) colors.push(mix(stops, i * 5));
    $.NSGradient.alloc.initWithColors($(colors)).drawInRectAngle($.NSMakeRect(0, 0, w, h), 0);
    $.NSGraphicsContext.restoreGraphicsState;
  });
}

function run(argv) {
  var spec = JSON.parse(argv[0]);
  var out = {cards: spec.cards.map(function (c) {
    return [paintCard(c, false, spec.colored), paintCard(c, true, spec.colored)];
  }), meter: null};
  if (spec.meter !== null && spec.meter !== undefined)
    out.meter = [paintMeter(spec.meter, spec.warn, spec.crit, false),
                 paintMeter(spec.meter, spec.warn, spec.crit, true)];
  return JSON.stringify(out);
}
"""
