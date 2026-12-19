"""Standalone offline plugin. Copy only this file into a *temporary* providers/."""
from ..base import Channel, ChannelResult, Period, ProviderPlugin
from ..schema import GaugeWindow


class Orbit(ProviderPlugin):
    provider_id = "orbit"
    display_name = "Orbit"
    order = 5
    aliases = ("orb",)
    channels = (
        Channel("north", "北星", (Period("quarter", "季"), Period("day", "日")),
                "M 8 1;L 15 14;L 1 14;Z;M 8 6;L 11 12;L 5 12;Z", "△"),
        Channel("south", "南星", (Period("day", "日"), Period("quarter", "季")),
                "M 8 0;L 16 8;L 8 16;L 0 8;Z", "◆"),
    )

    def detect(self, home):
        return True

    def fetch(self, home, timeout):
        return [
            ChannelResult.ok("south", [GaugeWindow("季", 129600, 78), GaugeWindow("日", 1440, 17)]),
            ChannelResult.ok("north", [GaugeWindow("日", 1440, 85), GaugeWindow("季", 129600, 37)]),
        ]
