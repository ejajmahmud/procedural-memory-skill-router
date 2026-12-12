"""Core SKILL.md YAML frontmatter parser, BM25+trigger router, and overlap detector."""
import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple


class SkillParseError(ValueError):
    """Raised on malformed SKILL.md frontmatter or invalid routing queries."""


_TOKEN_RE = re.compile(r"[a-z0-9_+-]+")


def _tokenize(text: str) -> List[str]:
    return _TOKEN_RE.findall(text.lower())


def _strip_quotes(val: str) -> str:
    v = val.strip()
    if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
        return v[1:-1]
    return v


def _parse_inline_list(raw: str) -> List[str]:
    inner = raw.strip()[1:-1].strip()
    if not inner:
        return []
    return [_strip_quotes(item) for item in inner.split(",") if _strip_quotes(item)]


def _parse_simple_yaml(frontmatter: str) -> Dict[str, object]:
    """Parses YAML frontmatter subset (scalars, inline lists, and dashed lists)."""
    data: Dict[str, object] = {}
    current_list_key: Optional[str] = None
    multiline_key: Optional[str] = None
    multiline_buf: List[str] = []

    def _flush_multiline() -> None:
        nonlocal multiline_key, multiline_buf
        if multiline_key is not None:
            data[multiline_key] = " ".join(multiline_buf).strip()
            multiline_key = None
            multiline_buf = []

    for raw_line in frontmatter.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        if multiline_key is not None and (raw_line.startswith("  ") or raw_line.startswith("\t")):
            multiline_buf.append(raw_line.strip())
            continue
        _flush_multiline()

        stripped = raw_line.strip()
        if stripped.startswith("- ") and current_list_key is not None:
            lst = data.setdefault(current_list_key, [])
            if isinstance(lst, list):
                lst.append(_strip_quotes(stripped[2:]))
            continue

        if ":" not in raw_line:
            raise SkillParseError(f"Malformed YAML line in frontmatter: {raw_line!r}")

        key, val = raw_line.split(":", 1)
        key = key.strip()
        val = val.strip()
        current_list_key = None

        if val in ("|", ">", "|-", ">-"):
            multiline_key = key
            multiline_buf = []
        elif val == "":
            data[key] = []
            current_list_key = key
        elif val.startswith("[") and val.endswith("]"):
            data[key] = _parse_inline_list(val)
        else:
            data[key] = _strip_quotes(val)

    _flush_multiline()
    return data


@dataclass(frozen=True)
class SkillDocument:
    """Parsed procedural skill specification from SKILL.md."""
    name: str
    description: str
    triggers: Tuple[str, ...] = ()
    tags: Tuple[str, ...] = ()
    priority: float = 1.0
    body: str = ""
    source_path: str = ""

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise SkillParseError("Skill name must be non-empty")
        if not self.description.strip():
            raise SkillParseError("Skill description must be non-empty")
        if self.priority <= 0.0:
            raise SkillParseError("Skill priority must be positive")


def parse_skill_markdown(raw_text: str, source_path: str = "") -> SkillDocument:
    """Parses SKILL.md content with YAML frontmatter fenced by `---`."""
    text = raw_text.lstrip("\ufeff")
    match = re.match(r"^---\s*\r?\n(.*?)\r?\n---\s*(?:\r?\n(.*))?$", text, re.DOTALL)
    if not match:
        raise SkillParseError("SKILL.md must begin with YAML frontmatter fenced by ---")
    fm_text = match.group(1)
    body = (match.group(2) or "").strip()
    meta = _parse_simple_yaml(fm_text)

    name = str(meta.get("name", "")).strip()
    description = str(meta.get("description", "")).strip()
    raw_triggers = meta.get("triggers", [])
    raw_tags = meta.get("tags", [])
    triggers = tuple(str(x) for x in raw_triggers) if isinstance(raw_triggers, list) else (str(raw_triggers),)
    tags = tuple(str(x).lower() for x in raw_tags) if isinstance(raw_tags, list) else (str(raw_tags).lower(),)
    try:
        priority = float(meta.get("priority", 1.0))  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise SkillParseError(f"Invalid priority value: {meta.get('priority')!r}") from exc

    return SkillDocument(
        name=name,
        description=description,
        triggers=triggers,
        tags=tags,
        priority=priority,
        body=body,
        source_path=source_path,
    )


@dataclass(frozen=True)
class SkillMatch:
    """Scored procedural skill candidate returned by router."""
    skill: SkillDocument
    raw_score: float
    confidence: float
    matched_triggers: Tuple[str, ...]
    matched_tags: Tuple[str, ...]


@dataclass(frozen=True)
class OverlapWarning:
    """Indicates potential ambiguity or trigger overlap between skills."""
    skill_a: str
    skill_b: str
    reason: str
    similarity: float


@dataclass(frozen=True)
class RoutingReport:
    """Top-K procedural skill routing output with ambiguity diagnostics."""
    query: str
    matches: Tuple[SkillMatch, ...]
    ambiguous: bool
    confidence_margin: float
    overlap_warnings: Tuple[OverlapWarning, ...]


class ProceduralSkillRouter:
    """Indexes SkillDocuments and routes incoming requests deterministically."""

    def __init__(
        self,
        ambiguity_margin: float = 0.12,
        trigger_overlap_threshold: float = 0.45,
        temperature: float = 0.6,
    ) -> None:
        if ambiguity_margin < 0.0 or temperature <= 0.0:
            raise SkillParseError("Invalid router calibration thresholds")
        self.ambiguity_margin = ambiguity_margin
        self.trigger_overlap_threshold = trigger_overlap_threshold
        self.temperature = temperature
        self._skills: Dict[str, SkillDocument] = {}

    def register(self, skill: SkillDocument) -> None:
        self._skills[skill.name] = skill

    def register_many(self, skills: Sequence[SkillDocument]) -> None:
        for sk in skills:
            self.register(sk)

    def detect_registry_overlaps(self) -> Tuple[OverlapWarning, ...]:
        """Finds pairs of registered skills with overlapping trigger/description vocabulary."""
        names = sorted(self._skills.keys())
        token_sets: Dict[str, set] = {}
        for name in names:
            sk = self._skills[name]
            toks = set(_tokenize(sk.description + " " + " ".join(sk.triggers)))
            token_sets[name] = toks

        warnings: List[OverlapWarning] = []
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                a, b = names[i], names[j]
                sa, sb = token_sets[a], token_sets[b]
                if not sa or not sb:
                    continue
                jacc = len(sa & sb) / len(sa | sb)
                if jacc >= self.trigger_overlap_threshold:
                    warnings.append(
                        OverlapWarning(
                            skill_a=a,
                            skill_b=b,
                            reason="high_trigger_vocabulary_overlap",
                            similarity=round(jacc, 4),
                        )
                    )
        return tuple(warnings)

    def route(self, query: str, top_k: int = 3) -> RoutingReport:
        if not query.strip():
            raise SkillParseError("Query must be non-empty")
        if top_k < 1:
            raise SkillParseError("top_k must be at least 1")
        if not self._skills:
            raise SkillParseError("No skills registered in router")

        q_lower = " ".join(query.lower().split())
        q_tokens = _tokenize(query)
        q_set = set(q_tokens)

        skills = [self._skills[name] for name in sorted(self._skills.keys())]
        doc_tokens: Dict[str, List[str]] = {}
        df: Counter = Counter()
        for sk in skills:
            toks = _tokenize(f"{sk.name} {sk.description} {' '.join(sk.triggers)} {' '.join(sk.tags)}")
            doc_tokens[sk.name] = toks
            for t in set(toks):
                df[t] += 1

        n_docs = len(skills)
        avg_dl = sum(len(v) for v in doc_tokens.values()) / max(n_docs, 1)

        raw_entries = []
        for sk in skills:
            toks = doc_tokens[sk.name]
            tf = Counter(toks)
            dl = len(toks)
            bm25 = 0.0
            for qt in q_tokens:
                freq = tf.get(qt, 0)
                if freq == 0:
                    continue
                n_q = df[qt]
                idf = math.log(((n_docs - n_q + 0.5) / (n_q + 0.5)) + 1.0)
                denom = freq + 1.4 * (1.0 - 0.7 + 0.7 * (dl / max(avg_dl, 1e-9)))
                bm25 += idf * ((freq * 2.4) / denom)

            matched_trigs = tuple(
                trig for trig in sk.triggers if trig.strip() and trig.lower() in q_lower
            )
            matched_tags = tuple(tag for tag in sk.tags if tag in q_set)
            trig_bonus = 2.0 * len(matched_trigs)
            tag_bonus = 0.8 * len(matched_tags)
            raw_score = (bm25 + trig_bonus + tag_bonus) * sk.priority
            raw_entries.append((sk, raw_score, matched_trigs, matched_tags))

        # Calibrate softmax confidence across candidates
        max_raw = max(e[1] for e in raw_entries)
        exp_scores = [math.exp((e[1] - max_raw) / self.temperature) for e in raw_entries]
        denom_sum = sum(exp_scores) or 1.0

        matches = [
            SkillMatch(
                skill=sk,
                raw_score=round(raw, 4),
                confidence=round(exp_s / denom_sum, 4),
                matched_triggers=mtrigs,
                matched_tags=mtags,
            )
            for (sk, raw, mtrigs, mtags), exp_s in zip(raw_entries, exp_scores)
        ]
        matches.sort(key=lambda m: (-m.confidence, -m.raw_score, m.skill.name))
        top_matches = tuple(matches[:top_k])

        if len(top_matches) >= 2:
            margin = round(top_matches[0].confidence - top_matches[1].confidence, 4)
            ambiguous = margin < self.ambiguity_margin
        else:
            margin = 1.0
            ambiguous = False

        overlaps = list(self.detect_registry_overlaps())
        if ambiguous and len(top_matches) >= 2:
            overlaps.append(
                OverlapWarning(
                    skill_a=top_matches[0].skill.name,
                    skill_b=top_matches[1].skill.name,
                    reason="low_confidence_margin",
                    similarity=round(1.0 - margin, 4),
                )
            )

        return RoutingReport(
            query=query,
            matches=top_matches,
            ambiguous=ambiguous,
            confidence_margin=margin,
            overlap_warnings=tuple(overlaps),
        )
