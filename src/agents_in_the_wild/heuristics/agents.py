"""Agent markers (T03 §3.2, §3.3).

Two marker levels:

- **strong** (used for classification): exact e-mail match against the heuristics' `author_mails`; agent
  GitHub accounts in the noreply form `<id>+<login>@users.noreply.github.com` or as `<login>[bot]`;
  the Claude Code footer; agent branch prefixes; agent labels.
- **weak** (recorded only, sensitivity count): name matches on the heuristics' `author_names`, with the
  Agent Mining Repository's semantics (substring, glob if the pattern has wildcards, regex with `re:`).

Agent accounts come from two sources: login-like `author_names` of the heuristics (automatic) and the curated
`configs/agent_accounts.csv` (manual, overrides automatic rows with the same login). One-word logins such as
`claude` or `cursor` are too generic to trust as plain accounts, so they count only in their `[bot]` form.
"""

from __future__ import annotations

import csv
import fnmatch
import json
import re
from dataclasses import dataclass
from dataclasses import field as dc_field
from functools import lru_cache
from pathlib import Path

from agents_in_the_wild import config

STRONG, WEAK = "strong", "weak"
CODING_AGENT, REVIEW_ASSISTANT = "coding_agent", "review_assistant"

_LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\[bot\])?$")
_NOREPLY_RE = re.compile(
    r"^(?:(?P<uid>\d+)\+)?(?P<login>[^@\s]+)@users\.noreply\.github\.com$", re.IGNORECASE
)
_COAUTHOR_RE = re.compile(r"(?im)^\s*co-?authored-?by:\s*(.*?)\s*<([^>]+)>\s*$")


@dataclass(frozen=True)
class MarkerHit:
    tool: str
    tool_kind: str
    level: str
    field: str  # author_email, committer_email, coauthor_email, author_name, committer_name,
    # coauthor_name, message, branch, label
    pattern: str


@dataclass(frozen=True)
class Account:
    login: str  # without "[bot]"
    tool: str
    tool_kind: str
    forms: str  # "any" (noreply e-mail or [bot]) | "bot_only"
    status: str
    source: str
    user_id: str = ""  # GitHub user id; set when one login is shared by several products (Copilot)


@dataclass
class CommitInfo:
    author_name: str = ""
    author_email: str = ""
    committer_name: str = ""
    committer_email: str = ""
    message: str = ""
    coauthors: list[tuple[str, str]] = dc_field(default_factory=list)

    def __post_init__(self):
        if not self.coauthors and self.message:
            self.coauthors = parse_coauthors(self.message)

    @property
    def subject(self) -> str:
        return self.message.splitlines()[0] if self.message else ""


def parse_coauthors(message: str) -> list[tuple[str, str]]:
    """`Co-authored-by: Name <email>` trailers as (name, email) pairs."""
    return [(n.strip(), e.strip()) for n, e in _COAUTHOR_RE.findall(message or "")]


def _match_weak(pattern: str, text: str) -> bool:
    """Agent Mining Repository semantics: `re:` regex, glob if wildcards, else substring (ignore case)."""
    p, t = pattern.strip().lower(), (text or "").strip().lower()
    if not p or not t:
        return False
    if p.startswith("re:"):
        try:
            return re.search(p[3:], t) is not None
        except re.error:
            return p[3:] in t
    if any(c in p for c in "*?["):
        return fnmatch.fnmatch(t, p)
    return p in t


def _norm_tool(name: str) -> str:
    return re.sub(r"[\s-]+", "_", name.strip().lower())


def _noreply_login(email: str) -> str | None:
    m = _NOREPLY_RE.match((email or "").strip())
    return m.group("login").lower() if m else None


def _noreply_uid(email: str) -> str:
    m = _NOREPLY_RE.match((email or "").strip())
    return (m.group("uid") or "") if m else ""


class AgentMarkers:
    def __init__(
        self,
        heuristics: dict[str, dict],
        branch_prefixes: dict[str, str],
        labels: dict[str, str],
        manual_accounts: list[Account],
        review_tools: set[str],
        claude_footer_regex: str,
        suggestion_prefix: str,
    ):
        self.review_tools = review_tools
        self.claude_footer = re.compile(claude_footer_regex)
        self.suggestion_prefix = suggestion_prefix.lower()
        self.mails: dict[str, str] = {}
        self.names: list[tuple[str, str]] = []
        for tool, h in heuristics.items():
            for m in h.get("author_mails") or []:
                self.mails.setdefault(m.strip().lower(), tool)
            for n in h.get("author_names") or []:
                self.names.append((n, tool))
        self.branch_prefixes = {p.lower(): t for p, t in branch_prefixes.items()}
        self.labels = labels
        self.accounts: dict[str, Account] = {}
        for name, tool in self.names:
            if _LOGIN_RE.match(name):
                login = name.removesuffix("[bot]")
                distinctive = "-" in login or name.endswith("[bot]")
                self.accounts.setdefault(
                    login.lower(),
                    Account(
                        login,
                        tool,
                        self.kind(tool),
                        "any" if distinctive else "bot_only",
                        "derived",
                        f"heuristics-json/{tool}.json",
                    ),
                )
        self.id_accounts: dict[tuple[str, str], Account] = {}
        for acc in manual_accounts:
            if acc.user_id:
                self.id_accounts[(acc.user_id, acc.login.lower())] = acc
            else:
                self.accounts[acc.login.lower()] = acc

    # --- loading -------------------------------------------------------------
    @classmethod
    def load(cls) -> AgentMarkers:
        heuristics: dict[str, dict] = {}
        for f in sorted(config.HEURISTICS_JSON_DIR.glob("*.json")):
            entries = json.loads(f.read_text(encoding="utf-8"))
            merged: dict[str, list] = {}
            for e in entries:
                for k in ("author_mails", "author_names", "branch_name_prefix", "labels"):
                    merged.setdefault(k, []).extend(e.get(k) or [])
            heuristics[f.stem] = merged
        branch_prefixes: dict[str, str] = {}
        for tool, h in heuristics.items():
            for p in h["branch_name_prefix"]:
                branch_prefixes.setdefault(p, tool)
        for row in _read_csv(config.PATTERNS_DIR / "branches.csv"):
            branch_prefixes.setdefault(row["pattern"], _norm_tool(row["tool"]))
        labels: dict[str, str] = {}
        for tool, h in heuristics.items():
            for p in h["labels"]:
                labels.setdefault(p, tool)
        for row in _read_csv(config.PATTERNS_DIR / "labels.csv"):
            labels.setdefault(row["pattern"], _norm_tool(row["tool"]))
        a = config.STUDY["agents"]
        manual = [
            Account(
                r["login"],
                r["tool"],
                r["tool_kind"],
                r["forms"],
                r["status"],
                r["source"],
                r.get("user_id") or "",
            )
            for r in _read_csv(config.ROOT / a["manual_accounts_csv"])
        ]
        return cls(
            heuristics,
            branch_prefixes,
            labels,
            manual,
            set(a["review_assistant_tools"]),
            a["claude_footer_regex"],
            a["copilot_suggestion_subject_prefix"],
        )

    def kind(self, tool: str) -> str:
        return REVIEW_ASSISTANT if tool in self.review_tools else CODING_AGENT

    # --- matching ------------------------------------------------------------
    def account_for(self, name: str = "", email: str = "") -> Account | None:
        """Agent account behind a commit identity (noreply e-mail or `<login>[bot]` name), if any."""
        login = _noreply_login(email)
        if login is not None:
            by_id = self.id_accounts.get((_noreply_uid(email), login.removesuffix("[bot]")))
            if by_id:
                return by_id
            is_bot = login.endswith("[bot]")
            acc = self.accounts.get(login.removesuffix("[bot]"))
            if acc and (is_bot or acc.forms == "any"):
                return acc
        n = (name or "").strip().lower()
        if n.endswith("[bot]"):
            return self.accounts.get(n.removesuffix("[bot]"))
        return None

    def account_for_login(self, login: str) -> Account | None:
        """Agent account for a GitHub login as reported by the API (e.g. `copilot-swe-agent[bot]`)."""
        lg = (login or "").strip().lower()
        if not lg:
            return None
        acc = self.accounts.get(lg.removesuffix("[bot]"))
        if acc and (lg.endswith("[bot]") or acc.forms == "any"):
            return acc
        return None

    def identity_hits(self, name: str, email: str, role: str) -> list[MarkerHit]:
        """Hits for one identity; role is author, committer or coauthor."""
        hits = []
        e = (email or "").strip().lower()
        if e in self.mails:
            tool = self.mails[e]
            hits.append(MarkerHit(tool, self.kind(tool), STRONG, f"{role}_email", e))
        acc = self.account_for(name, email)
        if acc is not None:
            fld = f"{role}_email" if _noreply_login(email) else f"{role}_name"
            hits.append(MarkerHit(acc.tool, acc.tool_kind, STRONG, fld, f"account:{acc.login}"))
        for pat, tool in self.names:
            if _match_weak(pat, name):
                hits.append(MarkerHit(tool, self.kind(tool), WEAK, f"{role}_name", pat))
        return hits

    def commit_hits(self, c: CommitInfo) -> list[MarkerHit]:
        hits = self.identity_hits(c.author_name, c.author_email, "author")
        hits += self.identity_hits(c.committer_name, c.committer_email, "committer")
        for n, e in c.coauthors:
            hits += self.identity_hits(n, e, "coauthor")
        if self.claude_footer.search(c.message or ""):
            hits.append(MarkerHit("claude_code", CODING_AGENT, STRONG, "message", self.claude_footer.pattern))
        return list(dict.fromkeys(hits))  # dedupe, keep order

    def branch_hits(self, branch: str | None) -> list[MarkerHit]:
        b = (branch or "").strip().lower()
        return [
            MarkerHit(t, self.kind(t), STRONG, "branch", p)
            for p, t in self.branch_prefixes.items()
            if b and b.startswith(p)
        ]

    def label_hits(self, label: str) -> list[MarkerHit]:
        lbl = (label or "").strip()
        return [
            MarkerHit(t, self.kind(t), STRONG, "label", p)
            for p, t in self.labels.items()
            if lbl and re.search(p, lbl, re.IGNORECASE)
        ]

    def is_copilot_review_suggestion(self, c: CommitInfo) -> bool:
        """Accepted Copilot review suggestion (T03 §3.3, extended; open question Q7).

        True for an `Apply suggestion…` commit with any Copilot co-author trailer, and for any commit
        co-authored by the Copilot code-review identity (`copilot_review`), whose accepted suggestions are
        also committed as "Update <file>" or "Potential fix for pull request finding".
        """
        accs = [(n, self.account_for(n, e)) for n, e in c.coauthors]
        if any(a and a.tool == "copilot_review" for _, a in accs):
            return True
        if not c.subject.lower().startswith(self.suggestion_prefix):
            return False
        return any(
            (a and a.tool in ("copilot", "copilot_review")) or n.strip().lower() == "copilot" for n, a in accs
        )

    def hits_from_record(self, rec: dict) -> list[MarkerHit]:
        """Recompute identity hits for a stored commit record; message hits are kept from the scan.

        Lets the account list change after scanning without re-fetching (the full message is not stored).
        """
        hits = self.identity_hits(rec["author_name"], rec["author_email"], "author")
        hits += self.identity_hits(rec["committer_name"], rec["committer_email"], "committer")
        for n, e in rec["coauthors"]:
            hits += self.identity_hits(n, e, "coauthor")
        hits += [MarkerHit(**h) for h in rec["marker_hits"] if h["field"] == "message"]
        return list(dict.fromkeys(hits))

    def suggestion_from_record(self, rec: dict) -> bool:
        return self.is_copilot_review_suggestion(
            CommitInfo(message=rec["subject"], coauthors=[tuple(x) for x in rec["coauthors"]])
        )

    # --- reporting -------------------------------------------------------------
    def marker_rows(self) -> list[dict]:
        """Rows for reports/pilot/marker_table.csv (every strong and weak pattern)."""
        rows = []

        def add(level, tool, kind, fld, match_type, pattern, source):
            rows.append(
                {
                    "level": level,
                    "tool": tool,
                    "tool_kind": kind,
                    "field": fld,
                    "match_type": match_type,
                    "pattern": pattern,
                    "extension": False,
                    "source": source,
                }
            )

        for m, t in sorted(self.mails.items(), key=lambda x: (x[1], x[0])):
            add(
                STRONG,
                t,
                self.kind(t),
                "author/committer/coauthor email",
                "exact",
                m,
                f"heuristics-json/{t}.json",
            )
        for acc in sorted(self.accounts.values(), key=lambda a: (a.tool, a.login.lower())):
            forms = "noreply email or [bot]" if acc.forms == "any" else "[bot] only"
            src = acc.source if acc.status == "derived" else f"configs/agent_accounts.csv ({acc.source})"
            add(
                STRONG,
                acc.tool,
                acc.tool_kind,
                "identity",
                f"account ({forms}; {acc.status})",
                acc.login,
                src,
            )
        for acc in self.id_accounts.values():
            src = f"configs/agent_accounts.csv ({acc.source})"
            add(
                STRONG,
                acc.tool,
                acc.tool_kind,
                "identity",
                f"account (user id {acc.user_id}; {acc.status})",
                acc.login,
                src,
            )
        add(
            STRONG,
            "claude_code",
            CODING_AGENT,
            "message",
            "regex",
            self.claude_footer.pattern,
            "configs/study.toml",
        )
        for p, t in sorted(self.branch_prefixes.items(), key=lambda x: (x[1], x[0])):
            add(STRONG, t, self.kind(t), "branch", "prefix", p, "heuristics-json + patterns/branches.csv")
        for p, t in sorted(self.labels.items(), key=lambda x: (x[1], x[0])):
            add(STRONG, t, self.kind(t), "label", "regex", p, "heuristics-json + patterns/labels.csv")
        for p, t in sorted(set(self.names), key=lambda x: (x[1], x[0])):
            add(
                WEAK,
                t,
                self.kind(t),
                "author/committer/coauthor name",
                "agent-mining",
                p,
                f"heuristics-json/{t}.json",
            )
        return rows


def _read_csv(path: Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


@lru_cache(maxsize=1)
def default_markers() -> AgentMarkers:
    return AgentMarkers.load()
