"""Bot detection (T03 §3.4).

An identity is a bot if its login, name or e-mail matches a regex of the Agent Mining Repository's
`patterns/bots.csv` (case-insensitive search) or ends with `[bot]` / `[bot]@users.noreply.github.com`,
unless it is an agent account (agents are checked first).
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from functools import lru_cache

from agents_in_the_wild import config
from agents_in_the_wild.heuristics.agents import AgentMarkers, default_markers


@dataclass(frozen=True)
class BotMatch:
    tool: str
    pattern: str


class BotDetector:
    def __init__(self, patterns: list[tuple[str, str]], markers: AgentMarkers):
        self.patterns = [(re.compile(p, re.IGNORECASE), p, t) for p, t in dict.fromkeys(patterns)]
        self.markers = markers

    @classmethod
    def load(cls, markers: AgentMarkers | None = None) -> BotDetector:
        with open(config.PATTERNS_DIR / "bots.csv", newline="", encoding="utf-8") as fh:
            rows = [(r["pattern"], r["tool"]) for r in csv.DictReader(fh)]
        return cls(rows, markers or default_markers())

    def match(self, name: str = "", email: str = "", login: str = "") -> BotMatch | None:
        """Bot match for an identity, or None (also None for agent accounts)."""
        if self.markers.account_for(name, email) or self.markers.account_for_login(login):
            return None
        values = [v.strip() for v in (login, name, email) if v and v.strip()]
        for rx, pat, tool in self.patterns:
            if any(rx.search(v) for v in values):
                return BotMatch(tool, pat)
        for v in values:
            if v.lower().endswith("[bot]") or v.lower().endswith("[bot]@users.noreply.github.com"):
                return BotMatch("bot_suffix", "[bot] suffix")
        return None

    def is_bot(self, name: str = "", email: str = "", login: str = "") -> bool:
        return self.match(name, email, login) is not None

    def pattern_rows(self) -> list[dict]:
        rows = [
            {
                "level": "bot",
                "tool": t,
                "tool_kind": "bot",
                "field": "login/name/email",
                "match_type": "regex",
                "pattern": p,
                "extension": False,
                "source": "patterns/bots.csv",
            }
            for _, p, t in self.patterns
        ]
        rows.append(
            {
                "level": "bot",
                "tool": "bot_suffix",
                "tool_kind": "bot",
                "field": "login/name/email",
                "match_type": "suffix",
                "pattern": "[bot]",
                "extension": False,
                "source": "docs/tasks/pilot/T03_heuristics.md",
            }
        )
        return rows


@lru_cache(maxsize=1)
def default_bots() -> BotDetector:
    return BotDetector.load()
