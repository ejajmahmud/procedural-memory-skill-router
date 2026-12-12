"""CLI entrypoint for Procedural Memory Skill Router."""
import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from .core import ProceduralSkillRouter, SkillParseError, parse_skill_markdown


def _demo_skills():
    raws = [
        """---
name: sql-optimizer
description: Optimize slow SQL queries, inspect EXPLAIN ANALYZE plans, and design indexes.
triggers: [slow query, explain analyze, btree index]
tags: [sql, postgres]
---
Inspect query plans.""",
        """---
name: security-auditor
description: Audit web code for SQL injection, XSS, CSRF, and hardcoded secrets.
triggers: [sql injection, security audit, owasp]
tags: [security, owasp]
---
Sanitize inputs.""",
        """---
name: docker-packager
description: Author multi-stage Dockerfiles and docker-compose production stacks.
triggers: [dockerfile, docker-compose, container]
tags: [docker, devops]
---
Keep images minimal.""",
    ]
    return [parse_skill_markdown(r) for r in raws]


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="procedural-memory-skill-router",
        description="Index SKILL.md frontmatter and route requests to top-K procedural skills.",
    )
    parser.add_argument("--skills-dir", type=str, help="Directory of *.md skill files.")
    parser.add_argument("--query", type=str, default="Check slow query with explain analyze", help="Request text.")
    parser.add_argument("--top-k", type=int, default=2, help="Number of skills to return.")
    args = parser.parse_args(argv)

    try:
        router = ProceduralSkillRouter()
        if args.skills_dir:
            sdir = Path(args.skills_dir)
            if not sdir.is_dir():
                raise SkillParseError(f"Not a directory: {args.skills_dir}")
            for path in sorted(sdir.glob("*.md")):
                router.register(parse_skill_markdown(path.read_text(encoding="utf-8"), str(path)))
        else:
            router.register_many(_demo_skills())

        report = router.route(args.query, top_k=args.top_k)
        payload = {
            "query": report.query,
            "ambiguous": report.ambiguous,
            "confidence_margin": report.confidence_margin,
            "matches": [
                {
                    "name": m.skill.name,
                    "confidence": m.confidence,
                    "raw_score": m.raw_score,
                    "matched_triggers": list(m.matched_triggers),
                    "matched_tags": list(m.matched_tags),
                }
                for m in report.matches
            ],
            "overlap_warnings": [
                {"a": w.skill_a, "b": w.skill_b, "reason": w.reason, "similarity": w.similarity}
                for w in report.overlap_warnings
            ],
        }
        print(json.dumps(payload, indent=2))
        return 0
    except (SkillParseError, OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
