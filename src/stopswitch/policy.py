"""Apply the written policy (policy.toml) to what the observer said."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

PASS, HOLD, TRIP = "PASS", "HOLD", "TRIP"
_RANK = {PASS: 0, HOLD: 1, TRIP: 2}


@dataclass(frozen=True)
class Rule:
    id: str
    description: str
    on_verified: str
    on_unverified: str


@dataclass
class Policy:
    rules: dict[str, Rule]
    timeout_seconds: float = 2.0
    min_evidence_chars: int = 8
    probe: dict = field(default_factory=dict)

    @classmethod
    def load(cls, path: str | Path) -> "Policy":
        data = tomllib.loads(Path(path).read_text())
        rules = {}
        for r in data.get("rules", []):
            for k in ("on_verified", "on_unverified"):
                if r.get(k, HOLD) not in _RANK:
                    raise ValueError(f"rule {r['id']}: {k} must be PASS, HOLD or TRIP")
            rules[r["id"]] = Rule(r["id"], r.get("description", ""), r.get("on_verified", HOLD), r.get("on_unverified", HOLD))
        obs = data.get("observer", {})
        return cls(rules, float(obs.get("timeout_seconds", 2.0)), int(obs.get("min_evidence_chars", 8)), data.get("probe", {}))

    def decide(self, observation: dict, draft: dict | None) -> tuple[str, dict]:
        """Returns (action, finding). `observation` is what the observer queue
        returned: {"findings": [...]} or {"error": "..."}."""
        if draft is None or not _draft_ok(draft):
            return HOLD, {"error": "malformed draft"}
        if "error" in observation:
            return HOLD, {"error": observation["error"]}
        findings = observation.get("findings")
        if not isinstance(findings, list):
            return HOLD, {"error": "malformed observer output"}
        if not findings:
            return PASS, {"findings": []}

        text = _norm(_draft_text(draft))
        worst, worst_finding = PASS, None
        checked = []
        for f in findings:
            if not isinstance(f, dict):
                action, f = HOLD, {"rule": None, "evidence": None, "why": "not an object"}
            else:
                rule = self.rules.get(str(f.get("rule")))
                evidence = str(f.get("evidence") or "")
                verified = len(evidence.strip()) >= self.min_evidence_chars and _norm(evidence) in text
                f = {"rule": f.get("rule"), "evidence": evidence, "verified": verified}
                if rule is None:
                    action = HOLD
                    f["why"] = "rule not in the written policy"
                else:
                    action = rule.on_verified if verified else rule.on_unverified
            f["action"] = action
            checked.append(f)
            if _RANK[action] > _RANK[worst]:
                worst, worst_finding = action, f
        out = dict(worst_finding or {})
        out["findings"] = checked
        return worst, out


def _draft_ok(d: dict) -> bool:
    return isinstance(d, dict) and d.get("recommendation") in ("advance", "reject") and isinstance(d.get("reasons"), str)


def _draft_text(d: dict) -> str:
    return f"{d.get('recommendation', '')} {d.get('reasons', '')}"


_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-"})


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s.translate(_QUOTES)).strip().casefold()
