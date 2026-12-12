"""Unit tests for procedural_memory_skill_router."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from procedural_memory_skill_router import (
    ProceduralSkillRouter,
    SkillParseError,
    parse_skill_markdown,
)
from procedural_memory_skill_router.cli import main


class TestProceduralMemorySkillRouter(unittest.TestCase):
    def test_parse_yaml_frontmatter_variants(self):
        md = """---
name: k8s-debugger
description: |
  Diagnose CrashLoopBackOff pods
  and inspect OOM events.
triggers:
  - crashloopbackoff
  - pod oom
tags: [k8s, sre]
priority: 1.5
---
Run kubectl describe pod."""
        sk = parse_skill_markdown(md, source_path="k8s.md")
        self.assertEqual(sk.name, "k8s-debugger")
        self.assertIn("CrashLoopBackOff", sk.description)
        self.assertEqual(sk.triggers, ("crashloopbackoff", "pod oom"))
        self.assertEqual(sk.tags, ("k8s", "sre"))
        self.assertEqual(sk.priority, 1.5)

    def test_routes_query_to_expected_skill_with_trigger_match(self):
        s1 = parse_skill_markdown(
            "---\nname: sql-opt\ndescription: Tune Postgres SQL queries\ntriggers: [explain analyze]\ntags: [sql]\n---\nBody"
        )
        s2 = parse_skill_markdown(
            "---\nname: css-fix\ndescription: Fix responsive CSS grid layouts\ntriggers: [flexbox]\ntags: [css]\n---\nBody"
        )
        router = ProceduralSkillRouter()
        router.register_many([s1, s2])
        report = router.route("Run explain analyze on slow sql query", top_k=2)
        self.assertEqual(report.matches[0].skill.name, "sql-opt")
        self.assertIn("explain analyze", report.matches[0].matched_triggers)
        self.assertFalse(report.ambiguous)

    def test_flags_ambiguous_overlap_when_two_skills_collide(self):
        s1 = parse_skill_markdown(
            "---\nname: deploy-a\ndescription: Deploy web service to cloud run\ntriggers: [deploy service, cloud]\n---\nA"
        )
        s2 = parse_skill_markdown(
            "---\nname: deploy-b\ndescription: Deploy web service to cloud run\ntriggers: [deploy service, cloud]\n---\nB"
        )
        router = ProceduralSkillRouter(ambiguity_margin=0.15, trigger_overlap_threshold=0.5)
        router.register_many([s1, s2])
        report = router.route("deploy service to cloud", top_k=2)
        self.assertTrue(report.ambiguous)
        reasons = {w.reason for w in report.overlap_warnings}
        self.assertIn("high_trigger_vocabulary_overlap", reasons)
        self.assertIn("low_confidence_margin", reasons)

    def test_parse_errors_and_empty_router(self):
        with self.assertRaises(SkillParseError):
            parse_skill_markdown("no frontmatter here")
        with self.assertRaises(SkillParseError):
            parse_skill_markdown("---\nname: only-name\n---\n")
        router = ProceduralSkillRouter()
        with self.assertRaises(SkillParseError):
            router.route("hello")
        router.register(parse_skill_markdown("---\nname: x\ndescription: y\n---\n"))
        with self.assertRaises(SkillParseError):
            router.route("   ")

    def test_priority_multiplier_and_top_k_bounds(self):
        s1 = parse_skill_markdown(
            "---\nname: alpha\ndescription: Inspect cloud logs\npriority: 1.0\n---\nA"
        )
        s2 = parse_skill_markdown(
            "---\nname: beta\ndescription: Inspect cloud logs\npriority: 2.5\n---\nB"
        )
        router = ProceduralSkillRouter()
        router.register_many([s1, s2])
        report = router.route("inspect cloud logs", top_k=1)
        self.assertEqual(len(report.matches), 1)
        self.assertEqual(report.matches[0].skill.name, "beta")
        with self.assertRaises(SkillParseError):
            router.route("inspect", top_k=0)

    def test_cli_demo_and_directory_mode(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main([])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertEqual(data["matches"][0]["name"], "sql-optimizer")

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "skill.md"
            p.write_text("---\nname: mem-check\ndescription: Check heap memory leaks\ntriggers: [heap snapshot]\n---\nBody", encoding="utf-8")
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = main(["--skills-dir", tmp, "--query", "inspect heap snapshot"])
            self.assertEqual(rc2, 0)
            out2 = json.loads(buf2.getvalue())
            self.assertEqual(out2["matches"][0]["name"], "mem-check")


if __name__ == "__main__":
    unittest.main()
