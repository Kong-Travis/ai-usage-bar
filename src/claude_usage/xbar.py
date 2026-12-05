"""Text output for SwiftBar (macOS) and Argos (GNOME), both BitBar-compatible."""
from __future__ import annotations

from typing import Iterator, List, Optional, Protocol, Sequence, Tuple

from .domain import AGY, CLAUDE, CODEX
from .view import (CHECK_UPDATE, COLORS, COMPACT, CRIT_COLOR, HIDE_ACCOUNT, LANGUAGE, OK_COLOR, OPEN, QUIT, REFRESH,
                   SHOW_ACCOUNT, UPDATE, WARN_COLOR, WARNING_ICON, CARDS, Card, Menu, MenuItem)

SWIFTBAR, ARGOS = "swiftbar", "argos"
CLI_FLAGS = {REFRESH: "--force", UPDATE: "--update", CHECK_UPDATE: "--check-update"}
# Settings take one value: the language, the account label, or on / off.
SETTING_FLAGS = {LANGUAGE: "--lang", SHOW_ACCOUNT: "--show", HIDE_ACCOUNT: "--hide",
                 COMPACT: "--compact", COLORS: "--colors", CARDS: "--cards"}
# The icon of the compact bar. CoreGlyphs' name_availability.plist lists "speedometer" in the
# 2019 set (macOS 10.15) and name_aliases.strings maps it to gauge.with.dots.needle.67percent,
# so it resolves on Big Sur, the oldest macOS with sfimage, and on every later one.
COMPACT_SFIMAGE, UPDATE_SFIMAGE = "speedometer", "arrow.down.circle"
COMPACT_ARGOS_ICON = "utilities-system-monitor-symbolic"
UPDATE_ARGOS_ICON = "software-update-available-symbolic"
# MenuItem.icon -> SF Symbol. Each name is in the 2019 or 2020 set of CoreGlyphs'
# name_availability.plist (macOS 10.15 / 11), so it draws on Big Sur and later:
# sparkle 2020 (Anthropic's spark mark), terminal 2020 (Codex, a terminal agent),
# atom 2020 (Antigravity), exclamationmark.triangle 2019.
ITEM_SFIMAGE = {CLAUDE: "sparkle", CODEX: "terminal", AGY: "atom",
                WARNING_ICON: "exclamationmark.triangle"}
# The same for Argos: freedesktop / Adwaita symbolic names (not checked on a GNOME desktop
# here; an unknown name draws no icon, the text stays).
ITEM_ARGOS_ICON = {CLAUDE: "starred-symbolic", CODEX: "utilities-terminal-symbolic",
                   AGY: "applications-science-symbolic", WARNING_ICON: "dialog-warning-symbolic"}

# Level colors always tint icons; text gets them only with Menu.colored, otherwise it keeps the
# system color. SwiftBar gets "light,dark" pairs (no space: params split on spaces): the view's
# colors suit a dark background, a light menu bar needs darker shades. Argos has no pair syntax
# and the GNOME top bar is dark, so it keeps the view's color.
SWIFTBAR_COLORS = {OK_COLOR: "#248a3d," + OK_COLOR, WARN_COLOR: "#b8860b," + WARN_COLOR,
                   CRIT_COLOR: "#c93400," + CRIT_COLOR}


def is_level_color(color: str) -> bool:
    """A limit level color: it tints icons, and text only when the menu is colored."""
    return color in SWIFTBAR_COLORS


def xbar_quote(value: str) -> str:
    """A parameter value SwiftBar and Argos read as one word, spaces included."""
    if not any(c in value for c in " \t'\""):
        return value
    return "'%s'" % value if '"' in value else '"%s"' % value


ImagePair = Tuple[str, str]  # base64 PNGs: light appearance, dark appearance
CARD_ROW_COLOR = "gray"  # any color: it only keeps the card's menu item enabled


class CardImages(Protocol):
    """What the renderer needs from a painter's result (cards.Painted)."""
    cards: Tuple[ImagePair, ...]
    meter: Optional[ImagePair]


class Painter(Protocol):
    """Draws account cards and the bar meter as images (cards.CardPainter); None on failure."""

    def paint(self, cards: Sequence[Card], meter: Optional[float],
              colored: bool) -> Optional[CardImages]: ...


class XbarRenderer:
    """Renders a Menu as BitBar plugin output.

    self_path is the plugin file, which the menu runs again for its refresh and update items.
    painter: draws the account cards (SwiftBar on macOS); without one, or when it fails, the
    menu keeps the text lines the cards stand in for.
    """

    def __init__(self, self_path: str, flavor: str = SWIFTBAR, painter: Optional[Painter] = None):
        self._self_path = self_path
        self._flavor = flavor
        self._painter = painter if flavor == SWIFTBAR else None

    def render(self, menu: Menu) -> str:
        painted = self.paint(menu)
        images: Optional[Iterator[ImagePair]] = iter(painted.cards) if painted else None
        lines = [self.title(menu, painted.meter if painted else None), "---"]
        for item in menu.items:
            if item.action and item.action.kind == QUIT:
                continue  # the host app has its own quit
            if item.card is not None:
                if images is not None:
                    # SwiftBar disables an item without an action or a color, and AppKit
                    # fades a disabled item's image; a color keeps the card at full strength.
                    lines.append("| image=%s,%s color=%s" % (next(images) + (CARD_ROW_COLOR,)))
                continue
            if item.in_card and images is not None:
                continue  # drawn on the card
            lines.append("---" if item.separator else self.item(item, menu.colored))
        return "\n".join(lines) + "\n"

    def paint(self, menu: Menu) -> Optional[CardImages]:
        """The card images of the menu and its bar meter, None to keep the text lines."""
        cards = [i.card for i in menu.items if i.card is not None]
        if not self._painter or not menu.cards or not cards:
            return None
        # SwiftBar draws one header image: the update icon wins over the meter, as does compact.
        meter = None if menu.compact or menu.update_available else menu.worst
        return self._painter.paint(cards, meter, menu.colored)

    def title(self, menu: Menu, meter: Optional[ImagePair] = None) -> str:
        if menu.compact:
            return self.compact_title(menu)
        line = menu.title + " |"
        if meter:  # the meter of the worst limit, left of the numbers
            line += " image=%s,%s" % meter
        if menu.colored and menu.title_color:
            line += " color=" + self.color(menu.title_color)
        if self._flavor == ARGOS:
            if menu.update_available:
                line += " iconName=" + UPDATE_ARGOS_ICON
            line += " dropdown=false"  # Argos repeats button lines in the menu otherwise
        elif menu.update_available:
            line += " sfimage=" + UPDATE_SFIMAGE
        return line

    def compact_title(self, menu: Menu) -> str:
        """An icon and no text, tinted with the level color of the worst limit. Without a
        tint (nothing known) SwiftBar draws it as a template image, like the other menu bar
        icons."""
        if self._flavor == ARGOS:
            icon = UPDATE_ARGOS_ICON if menu.update_available else COMPACT_ARGOS_ICON
            return " | iconName=%s dropdown=false" % icon
        line = " | sfimage=" + (UPDATE_SFIMAGE if menu.update_available else COMPACT_SFIMAGE)
        if menu.title_color:
            line += " sfcolor=" + self.color(menu.title_color)
        return line + " tooltip=" + xbar_quote(menu.title.replace("|", "/"))

    def item(self, item: MenuItem, colored: bool = False) -> str:
        """One menu line. colored: level colors apply to the text, not only to the icon."""
        params: List[str] = []
        if item.color and (colored or not is_level_color(item.color)):
            params.append("color=" + self.color(item.color))
        if item.size:
            params.append("size=%d" % item.size)
        if item.checked:  # Argos has no checkmark; a check icon stands in for it
            params.append("iconName=object-select-symbolic" if self._flavor == ARGOS
                          else "checked=true")
        params += self.icon_params(item)
        a = item.action
        if a and a.kind == OPEN:
            params.append("href=" + a.url)
        elif a and a.kind in CLI_FLAGS:
            params.append('bash="%s" param1=%s terminal=false refresh=true'
                          % (self._self_path, CLI_FLAGS[a.kind]))
        elif a and a.kind in SETTING_FLAGS:
            params.append('bash="%s" param1=%s param2=%s terminal=false refresh=true'
                          % (self._self_path, SETTING_FLAGS[a.kind], xbar_quote(a.value)))
        text = item.text.replace("|", "/")
        return text + (" | " + " ".join(params) if params else "")

    def icon_params(self, item: MenuItem) -> List[str]:
        """The item's icon, tinted with the item's color (a level color included). On Argos a checked item already uses its
        one icon for the checkmark, which wins."""
        if self._flavor == ARGOS:
            name = ITEM_ARGOS_ICON.get(item.icon or "")
            return ["iconName=" + name] if name and not item.checked else []
        name = ITEM_SFIMAGE.get(item.icon or "")
        if not name:
            return []
        return ["sfimage=" + name] + (["sfcolor=" + self.color(item.color)] if item.color else [])

    def color(self, color: str) -> str:
        """A view color as this flavor writes it."""
        return SWIFTBAR_COLORS.get(color, color) if self._flavor == SWIFTBAR else color
