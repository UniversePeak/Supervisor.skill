import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.path_safety import atomic_write_text, validate_slug
from tools.skill_writer import (
    DEFAULT_METHOD_CORE,
    DEFAULT_PLAYBOOK,
    PLACEHOLDER_METHOD_CORE,
    PLACEHOLDER_PLAYBOOK,
    _next_version,
    create_skill,
    slugify,
    update_skill,
)
from tools.validate_skill import parse_frontmatter, validate_skill
from tools.version_manager import rollback


REPO_ROOT = Path(__file__).resolve().parents[1]

try:
    from pypinyin import lazy_pinyin
except ImportError:
    lazy_pinyin = None


class SkillWriterTests(unittest.TestCase):
    def create_sample(self, base_dir: Path) -> Path:
        return create_skill(
            base_dir=base_dir,
            slug="advisor-a",
            meta={"name": "A 导", "profile": {"discipline": "计算机"}},
            method_core_content="# Method\n\nmethod sentinel",
            academic_content="# Academic\n\nacademic sentinel",
            persona_content="# Persona\n\npersona sentinel",
            playbook_content="# Playbook\n\nplaybook sentinel",
        )

    def test_slugify_ascii_punctuation_with_and_without_pypinyin(self):
        slug = slugify("Dr. Wang (Advisor)")
        self.assertEqual(slug, "dr-wang-advisor")
        self.assertEqual(validate_slug(slug), slug)
        with patch.dict(sys.modules, {"pypinyin": None}):
            slug = slugify("Dr. Wang (Advisor)")
            self.assertEqual(slug, "dr-wang-advisor")
            self.assertEqual(validate_slug(slug), slug)

    @unittest.skipUnless(lazy_pinyin is not None, "pypinyin is not installed")
    def test_slugify_chinese_punctuation(self):
        for name, expected in (("阿卜杜拉·买买提", "a-bo-du-la-mai-mai-ti"),
                               ("王教授（博导）", "wang-jiao-shou-bo-dao")):
            with self.subTest(name=name):
                slug = slugify(name)
                self.assertEqual(slug, expected)
                self.assertEqual(validate_slug(slug), slug)
                self.assertNotEqual(slug, "a-bo-du-la-·-mai-mai-ti")

    def test_slugify_truncates_long_ascii_name_without_edge_dashes(self):
        slug = slugify("-" + "A" * 63 + "_ Advisor " * 10)
        self.assertEqual(slug, "a" * 63)
        self.assertLessEqual(len(slug), 64)
        self.assertFalse(slug.startswith("-") or slug.endswith("-"))
        self.assertEqual(validate_slug(slug), slug)

    def test_slugify_empty_and_unportable_names(self):
        self.assertEqual(slugify(""), "advisor")
        self.assertEqual(slugify("   "), "advisor")
        self.assertEqual(slugify("!!!###"), "")
        with patch.dict(sys.modules, {"pypinyin": None}):
            self.assertEqual(slugify("张伟"), "")
            self.assertEqual(slugify(" _Dr.__ Wang_ "), "dr-wang")

    def test_cli_create_unportable_name_requests_explicit_slug(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            result = subprocess.run([sys.executable, str(REPO_ROOT / "tools/skill_writer.py"),
                "--action", "create", "--base-dir", temp_dir, "--name", "!!!###"],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(result.returncode, 1)
            self.assertIn("--slug", result.stderr)
            self.assertNotIn("Traceback", result.stderr)

    def test_cli_create_invalid_explicit_slug_reports_constraint(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            for slug in ("Invalid_Slug", ""):
                with self.subTest(slug=slug):
                    result = subprocess.run([sys.executable, str(REPO_ROOT / "tools/skill_writer.py"),
                        "--action", "create", "--base-dir", temp_dir,
                        "--name", "Advisor", "--slug", slug],
                        capture_output=True, text=True, encoding="utf-8")
                    self.assertEqual(result.returncode, 1)
                    self.assertIn("slug 必须为 1-64", result.stderr)
                    self.assertNotIn("Traceback", result.stderr)

    def test_cli_create_explicit_slug_overrides_unportable_name(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            subprocess.run([sys.executable, str(REPO_ROOT / "tools/skill_writer.py"),
                "--action", "create", "--base-dir", temp_dir,
                "--name", "!!!###", "--slug", "advisor-a"], check=True, capture_output=True)
            validate_skill(Path(temp_dir) / "advisor-a", require_folder_match=True)

    def test_generated_skill_uses_portable_frontmatter_and_thin_router(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = self.create_sample(Path(temp_dir))

            validate_skill(skill_dir, require_folder_match=True)
            frontmatter = parse_frontmatter(skill_dir / "SKILL.md")
            self.assertEqual(set(frontmatter), {"name", "description"})
            skill_text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
            self.assertNotIn("academic sentinel", skill_text)
            self.assertIn("academic.md", skill_text)
            meta = json.loads((skill_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["schema_version"], 2)

    def test_create_refuses_nonempty_target(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "advisor-a"
            target.mkdir()
            (target / "keep.txt").write_text("keep", encoding="utf-8")

            with self.assertRaises(FileExistsError):
                self.create_sample(Path(temp_dir))
            self.assertEqual((target / "keep.txt").read_text(encoding="utf-8"), "keep")

    def test_update_after_rollback_advances_past_existing_snapshots(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = self.create_sample(Path(temp_dir))
            update_skill(skill_dir, persona_patch="q1")
            q1_state = (skill_dir / "persona.md").read_text(encoding="utf-8")
            update_skill(skill_dir, persona_patch="q2")
            rollback(skill_dir, "v1")

            update_skill(skill_dir, persona_patch="q3")

            meta = json.loads((skill_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["version"], "v4")
            self.assertEqual((skill_dir / "versions/v2/persona.md").read_text(encoding="utf-8"),
                             q1_state)
            rollback(skill_dir, "v2")
            self.assertEqual((skill_dir / "persona.md").read_text(encoding="utf-8"), q1_state)

    def test_next_version_uses_numeric_prefixes_from_metadata_and_snapshot_directories(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = self.create_sample(Path(temp_dir))
            for name in ("v2", "v10_restored", "v9_20261122120000", "before_rollback_20261122120000"):
                (skill_dir / "versions" / name).mkdir()
            (skill_dir / "versions/v99").write_text("not a snapshot directory", encoding="utf-8")

            for current, expected in (("v1_restored", "v11"), ("v12_restored", "v13")):
                with self.subTest(current=current):
                    self.assertEqual(_next_version(current, skill_dir), expected)

    def test_next_update_snapshots_post_rollback_content_under_new_label(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = self.create_sample(Path(temp_dir))
            update_skill(skill_dir, persona_patch="q1")
            update_skill(skill_dir, persona_patch="q2")
            rollback(skill_dir, "v1")
            update_skill(skill_dir, persona_patch="q3")
            q3_state = (skill_dir / "persona.md").read_text(encoding="utf-8")

            self.assertEqual(update_skill(skill_dir, persona_patch="q4"), "v5")

            self.assertEqual((skill_dir / "versions/v4/persona.md").read_text(encoding="utf-8"),
                             q3_state)
            rollback(skill_dir, "v4")
            self.assertEqual((skill_dir / "persona.md").read_text(encoding="utf-8"), q3_state)

    def test_rollback_before_the_issued_label_was_snapshotted_retires_it(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = self.create_sample(Path(temp_dir))
            self.assertEqual(update_skill(skill_dir, persona_patch="q1"), "v2")

            rollback(skill_dir, "v1")

            meta = json.loads((skill_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["version_ceiling"], "v2")
            self.assertEqual(update_skill(skill_dir, persona_patch="q2"), "v3")
            snapshot_names = [path.name for path in (skill_dir / "versions").iterdir() if path.is_dir()]
            self.assertNotIn("v2", snapshot_names)
            meta = json.loads((skill_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["version"], "v3")
            self.assertEqual(meta["version_ceiling"], "v3")

    def test_legacy_skill_without_ceiling_starts_tracking_on_update(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = self.create_sample(Path(temp_dir))
            meta = json.loads((skill_dir / "meta.json").read_text(encoding="utf-8"))
            del meta["version_ceiling"]
            atomic_write_text(skill_dir / "meta.json", json.dumps(meta, ensure_ascii=False, indent=2))

            self.assertEqual(update_skill(skill_dir, persona_patch="q1"), "v2")
            meta = json.loads((skill_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["version_ceiling"], "v2")

    def test_next_version_prefers_the_recorded_ceiling_over_snapshot_names(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = self.create_sample(Path(temp_dir))

            self.assertEqual(_next_version("v1_restored", skill_dir, "v7"), "v8")
            self.assertEqual(_next_version("v1_restored", skill_dir, "v2"), "v3")
            self.assertEqual(_next_version("v1_restored", skill_dir), "v2")

    def test_template_settings_control_missing_content(self):
        cases = [
            ("strict_distill", None, False),
            ("hybrid_distill", None, True),
            ("template_first", None, True),
            ("hybrid_distill", False, False),
            ("strict_distill", True, True),
        ]
        for strategy, setting, enabled in cases:
            with self.subTest(strategy=strategy, setting=setting), tempfile.TemporaryDirectory() as temp_dir:
                skill_dir = create_skill(Path(temp_dir), "advisor-a", {"name": "A 导"},
                    None, "# Academic\nUser evidence", "# Persona\nUser evidence",
                    distill_strategy=strategy, use_template_methodology=setting)
                meta = json.loads((skill_dir / "meta.json").read_text(encoding="utf-8"))
                self.assertEqual(meta["use_template_methodology"], enabled)
                method = (skill_dir / "method_core.md").read_text(encoding="utf-8")
                playbook = (skill_dir / "playbook.md").read_text(encoding="utf-8")
                if enabled:
                    self.assertEqual(method, DEFAULT_METHOD_CORE)
                    self.assertEqual(playbook, DEFAULT_PLAYBOOK.format(mode_label="学术理想型"))
                else:
                    self.assertIn("待补充", method)
                    self.assertIn("待补充", playbook)
                    self.assertNotIn("预蒸馏方法论", method)
                    self.assertNotIn("最小必要改动", playbook)
                validate_skill(skill_dir, require_folder_match=True)

    def test_disabled_templates_preserve_supplied_content(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = create_skill(Path(temp_dir), "advisor-a", {"name": "A 导"},
                "# Method\nConfirmed method", "# Academic", "# Persona",
                playbook_content="# Playbook\nConfirmed strategy",
                distill_strategy="strict_distill", use_template_methodology=False)
            self.assertEqual((skill_dir / "method_core.md").read_text(encoding="utf-8"),
                             "# Method\nConfirmed method")
            self.assertEqual((skill_dir / "playbook.md").read_text(encoding="utf-8"),
                             "# Playbook\nConfirmed strategy")

    def test_cli_strict_distillation_defaults_to_no_templates(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            subprocess.run([sys.executable, str(REPO_ROOT / "tools/skill_writer.py"),
                "--action", "create", "--base-dir", temp_dir, "--slug", "advisor-a",
                "--distill-strategy", "strict_distill"], check=True, capture_output=True)
            skill_dir = Path(temp_dir) / "advisor-a"
            meta = json.loads((skill_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertFalse(meta["use_template_methodology"])
            self.assertIn("待补充", (skill_dir / "method_core.md").read_text(encoding="utf-8"))

    def test_update_strict_distillation_removes_untouched_defaults(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = self.create_sample(Path(temp_dir))
            meta_path = skill_dir / "meta.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["distill_strategy"] = "hybrid_distill"
            meta["use_template_methodology"] = True
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
            atomic_write_text(skill_dir / "method_core.md", DEFAULT_METHOD_CORE)
            atomic_write_text(skill_dir / "playbook.md", DEFAULT_PLAYBOOK.format(mode_label="学术理想型"))

            version = update_skill(skill_dir, distill_strategy="strict_distill")

            updated = json.loads(meta_path.read_text(encoding="utf-8"))
            self.assertEqual(version, "v2")
            self.assertEqual(updated["distill_strategy"], "strict_distill")
            self.assertFalse(updated["use_template_methodology"])
            self.assertIn("待补充", (skill_dir / "method_core.md").read_text(encoding="utf-8"))
            self.assertIn("待补充", (skill_dir / "playbook.md").read_text(encoding="utf-8"))
            skill_text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("strict_distill", skill_text)
            self.assertIn("`disabled`", skill_text)
            validate_skill(skill_dir, require_folder_match=True)

    def test_update_strict_distillation_preserves_edited_method(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = self.create_sample(Path(temp_dir))
            meta_path = skill_dir / "meta.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["distill_strategy"] = "hybrid_distill"
            meta["use_template_methodology"] = True
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
            atomic_write_text(skill_dir / "method_core.md", "# Method\n\nUser confirmed method")

            update_skill(skill_dir, distill_strategy="strict_distill")

            updated = json.loads(meta_path.read_text(encoding="utf-8"))
            self.assertFalse(updated["use_template_methodology"])
            self.assertEqual((skill_dir / "method_core.md").read_text(encoding="utf-8"),
                             "# Method\n\nUser confirmed method")

    def test_update_to_hybrid_fills_untouched_placeholders(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = create_skill(Path(temp_dir), "advisor-a", {"name": "A 导"},
                None, "# Academic", "# Persona", distill_strategy="strict_distill")
            meta_path = skill_dir / "meta.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            self.assertFalse(meta["use_template_methodology"])
            self.assertIn("待补充", (skill_dir / "method_core.md").read_text(encoding="utf-8"))

            update_skill(skill_dir, distill_strategy="hybrid_distill")

            updated = json.loads(meta_path.read_text(encoding="utf-8"))
            self.assertTrue(updated["use_template_methodology"])
            self.assertEqual((skill_dir / "method_core.md").read_text(encoding="utf-8"),
                             DEFAULT_METHOD_CORE)
            self.assertEqual((skill_dir / "playbook.md").read_text(encoding="utf-8"),
                             DEFAULT_PLAYBOOK.format(mode_label="学术理想型"))
            self.assertIn("`enabled`", (skill_dir / "SKILL.md").read_text(encoding="utf-8"))

    def test_mode_change_refreshes_template_playbook(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = create_skill(Path(temp_dir), "advisor-a", {"name": "A 导"},
                None, "# Academic", "# Persona", working_mode="graduation_first")
            playbook_path = skill_dir / "playbook.md"
            self.assertIn("毕业优先型", playbook_path.read_text(encoding="utf-8"))

            update_skill(skill_dir, working_mode="academic_ideal")

            playbook = playbook_path.read_text(encoding="utf-8")
            self.assertIn("学术理想型", playbook)
            self.assertNotIn("毕业优先型", playbook)
            meta = json.loads((skill_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["working_mode"], "academic_ideal")
            skill_text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
            self.assertIn("学术理想型", skill_text)
            validate_skill(skill_dir, require_folder_match=True)

    def test_mode_change_preserves_edited_playbook(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = create_skill(Path(temp_dir), "advisor-a", {"name": "A 导"},
                None, "# Academic", "# Persona",
                playbook_content="# Playbook\nConfirmed strategy", working_mode="graduation_first")

            update_skill(skill_dir, working_mode="academic_ideal")

            self.assertEqual((skill_dir / "playbook.md").read_text(encoding="utf-8"),
                             "# Playbook\nConfirmed strategy")

    def test_update_writes_missing_playbook_with_current_setting(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = create_skill(Path(temp_dir), "advisor-a", {"name": "A 导"},
                None, "# Academic", "# Persona", working_mode="graduation_first")
            playbook_path = skill_dir / "playbook.md"
            playbook_path.unlink()

            update_skill(skill_dir, persona_patch="## Style\nDirect")
            self.assertEqual(playbook_path.read_text(encoding="utf-8"),
                             DEFAULT_PLAYBOOK.format(mode_label="毕业优先型（含合理裁缝）"))

            playbook_path.unlink()
            update_skill(skill_dir, distill_strategy="strict_distill")
            self.assertEqual(playbook_path.read_text(encoding="utf-8"), PLACEHOLDER_PLAYBOOK)

    def test_explicit_template_setting_overrides_strategy_default(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = self.create_sample(Path(temp_dir))
            meta_path = skill_dir / "meta.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["distill_strategy"] = "hybrid_distill"
            meta["use_template_methodology"] = True
            meta_path.write_text(json.dumps(meta), encoding="utf-8")

            update_skill(skill_dir, distill_strategy="strict_distill",
                         use_template_methodology=True)

            updated = json.loads(meta_path.read_text(encoding="utf-8"))
            self.assertEqual(updated["distill_strategy"], "strict_distill")
            self.assertTrue(updated["use_template_methodology"])
            self.assertIn("`enabled`", (skill_dir / "SKILL.md").read_text(encoding="utf-8"))

    def test_same_strategy_preserves_explicit_template_optout(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = self.create_sample(Path(temp_dir))
            meta_path = skill_dir / "meta.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["distill_strategy"] = "hybrid_distill"
            meta["use_template_methodology"] = False
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
            atomic_write_text(skill_dir / "method_core.md", PLACEHOLDER_METHOD_CORE)
            atomic_write_text(skill_dir / "playbook.md", PLACEHOLDER_PLAYBOOK)

            update_skill(skill_dir, distill_strategy="hybrid_distill")

            updated = json.loads(meta_path.read_text(encoding="utf-8"))
            self.assertFalse(updated["use_template_methodology"])
            self.assertEqual((skill_dir / "method_core.md").read_text(encoding="utf-8"),
                             PLACEHOLDER_METHOD_CORE)

    def test_dry_run_prints_diff_without_modifying_source(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            base_dir = Path(temp_dir) / "advisors"
            skill_dir = self.create_sample(base_dir)
            patch = Path(temp_dir) / "patch.md"
            patch.write_text("## New rule\n- evidence-bound", encoding="utf-8")
            before = {
                path.name: path.read_bytes()
                for path in skill_dir.iterdir()
                if path.is_file()
            }

            result = subprocess.run(
                [
                    sys.executable,
                    str(REPO_ROOT / "tools" / "skill_writer.py"),
                    "--action",
                    "update",
                    "--base-dir",
                    str(base_dir),
                    "--slug",
                    "advisor-a",
                    "--academic-patch",
                    str(patch),
                    "--distill-strategy",
                    "strict_distill",
                    "--dry-run",
                ],
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
            )

            after = {
                path.name: path.read_bytes()
                for path in skill_dir.iterdir()
                if path.is_file()
            }
            self.assertEqual(before, after)
            self.assertIn("DRY RUN", result.stdout)
            self.assertIn("evidence-bound", result.stdout)
            self.assertIn("`disabled`", result.stdout)
            self.assertEqual(list((skill_dir / "versions").iterdir()), [])

    def test_partial_correction_is_rejected_without_touching_the_skill(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = self.create_sample(Path(temp_dir))
            before = {
                path.name: path.read_bytes()
                for path in skill_dir.iterdir()
                if path.is_file()
            }

            for kwargs in ({"correction_line": "- [组会] 不应该：x；应该：y"},
                           {"correction_target": "academic"}):
                with self.subTest(kwargs=kwargs):
                    with self.assertRaisesRegex(ValueError, "必须同时提供"):
                        update_skill(skill_dir, **kwargs)

            after = {
                path.name: path.read_bytes()
                for path in skill_dir.iterdir()
                if path.is_file()
            }
            self.assertEqual(before, after)
            self.assertEqual(list((skill_dir / "versions").iterdir()), [])

    def test_unknown_correction_target_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = self.create_sample(Path(temp_dir))

            with self.assertRaisesRegex(ValueError, "不支持的纠偏目标"):
                update_skill(skill_dir, correction_target="voice", correction_line="- x")

            meta = json.loads((skill_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["version"], "v1")
            self.assertEqual(meta["corrections_count"], 0)
            self.assertEqual((skill_dir / "persona.md").read_text(encoding="utf-8"),
                             "# Persona\n\npersona sentinel")

    def test_correction_lands_in_the_named_file_and_is_counted(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = self.create_sample(Path(temp_dir))

            version = update_skill(skill_dir, correction_target="academic",
                                   correction_line="- [组会] 不应该：直接下结论；应该：先问证据")
            self.assertEqual(version, "v2")
            academic = (skill_dir / "academic.md").read_text(encoding="utf-8")
            self.assertIn("academic sentinel", academic)
            self.assertEqual(academic.count("## Correction 记录"), 1)
            self.assertTrue(academic.rstrip().splitlines()[-1].startswith("- [组会]"))
            self.assertEqual((skill_dir / "persona.md").read_text(encoding="utf-8"),
                             "# Persona\n\npersona sentinel")

            update_skill(skill_dir, correction_target="academic",
                         correction_line="- [改稿] 不应该：a；应该：b")
            academic = (skill_dir / "academic.md").read_text(encoding="utf-8")
            self.assertEqual(academic.count("## Correction 记录"), 1)
            meta = json.loads((skill_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["corrections_count"], 2)

    def test_cli_update_reports_invalid_input_without_traceback(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            base_dir = Path(temp_dir) / "advisors"
            skill_dir = self.create_sample(base_dir)
            cases = (
                ("--slug", "advisor-a", "--correction-line", "- [组会] 不应该：x；应该：y"),
                ("--slug", "../escape"),
            )

            for extra in cases:
                with self.subTest(extra=extra):
                    result = subprocess.run([sys.executable, str(REPO_ROOT / "tools/skill_writer.py"),
                        "--action", "update", "--base-dir", str(base_dir), *extra],
                        capture_output=True, text=True, encoding="utf-8")
                    self.assertEqual(result.returncode, 1)
                    self.assertTrue(result.stderr.startswith("错误："), result.stderr)
                    self.assertNotIn("Traceback", result.stderr)
                    self.assertNotIn("OK:", result.stdout)

            meta = json.loads((skill_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["version"], "v1")
            self.assertEqual(list((skill_dir / "versions").iterdir()), [])

    def test_cli_update_rejects_create_only_content_flags(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            base_dir = Path(temp_dir) / "advisors"
            skill_dir = self.create_sample(base_dir)
            content = Path(temp_dir) / "replacement.md"
            content.write_text("# Replacement\n\nnew sentinel", encoding="utf-8")

            for flag in ("--academic", "--persona", "--method-core", "--playbook"):
                with self.subTest(flag=flag):
                    result = subprocess.run([sys.executable, str(REPO_ROOT / "tools/skill_writer.py"),
                        "--action", "update", "--base-dir", str(base_dir),
                        "--slug", "advisor-a", flag, str(content)],
                        capture_output=True, text=True, encoding="utf-8")
                    self.assertEqual(result.returncode, 1)
                    self.assertTrue(result.stderr.startswith("错误："), result.stderr)
                    self.assertIn(f"{flag}-patch", result.stderr)
                    self.assertNotIn("Traceback", result.stderr)
                    self.assertNotIn("OK:", result.stdout)

            self.assertEqual((skill_dir / "academic.md").read_text(encoding="utf-8"),
                             "# Academic\n\nacademic sentinel")
            self.assertEqual((skill_dir / "persona.md").read_text(encoding="utf-8"),
                             "# Persona\n\npersona sentinel")
            meta = json.loads((skill_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["version"], "v1")
            self.assertEqual(list((skill_dir / "versions").iterdir()), [])

    def test_cli_update_requires_something_to_apply(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            base_dir = Path(temp_dir) / "advisors"
            skill_dir = self.create_sample(base_dir)

            result = subprocess.run([sys.executable, str(REPO_ROOT / "tools/skill_writer.py"),
                "--action", "update", "--base-dir", str(base_dir), "--slug", "advisor-a"],
                capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(result.returncode, 1)
            self.assertTrue(result.stderr.startswith("错误："), result.stderr)
            self.assertNotIn("Traceback", result.stderr)
            self.assertNotIn("OK:", result.stdout)
            meta = json.loads((skill_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["version"], "v1")
            self.assertEqual(list((skill_dir / "versions").iterdir()), [])

    def test_whitespace_only_patch_is_rejected_without_a_new_version(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = self.create_sample(Path(temp_dir))
            before = {
                path.name: path.read_bytes()
                for path in skill_dir.iterdir()
                if path.is_file()
            }

            for field in ("method_core_patch", "academic_patch", "persona_patch", "playbook_patch"):
                with self.subTest(field=field):
                    with self.assertRaisesRegex(ValueError, "内容为空"):
                        update_skill(skill_dir, **{field: "  \n\t\n"})

            after = {
                path.name: path.read_bytes()
                for path in skill_dir.iterdir()
                if path.is_file()
            }
            self.assertEqual(before, after)
            self.assertEqual(list((skill_dir / "versions").iterdir()), [])

    def test_whitespace_only_correction_line_is_rejected(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = self.create_sample(Path(temp_dir))

            with self.assertRaisesRegex(ValueError, "必须同时提供"):
                update_skill(skill_dir, correction_target="academic", correction_line=" \n ")

            meta = json.loads((skill_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["version"], "v1")
            self.assertEqual(meta["corrections_count"], 0)
            self.assertNotIn("Correction 记录",
                             (skill_dir / "academic.md").read_text(encoding="utf-8"))
            self.assertEqual(list((skill_dir / "versions").iterdir()), [])

    def test_cli_treats_blank_update_values_as_nothing_to_apply(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            base_dir = Path(temp_dir) / "advisors"
            skill_dir = self.create_sample(base_dir)
            blank = Path(temp_dir) / "blank.md"
            blank.write_text("   \n\n", encoding="utf-8")
            cases = (
                (["--material-score", ""], "没有可应用的更新内容"),
                (["--correction-line", "   "], "没有可应用的更新内容"),
                (["--academic-patch", str(blank)], "内容为空"),
            )

            for extra, expected in cases:
                with self.subTest(extra=extra):
                    result = subprocess.run([sys.executable, str(REPO_ROOT / "tools/skill_writer.py"),
                        "--action", "update", "--base-dir", str(base_dir),
                        "--slug", "advisor-a", *extra],
                        capture_output=True, text=True, encoding="utf-8")
                    self.assertEqual(result.returncode, 1)
                    self.assertTrue(result.stderr.startswith("错误："), result.stderr)
                    self.assertIn(expected, result.stderr)
                    self.assertNotIn("Traceback", result.stderr)
                    self.assertNotIn("OK:", result.stdout)

            self.assertEqual((skill_dir / "academic.md").read_text(encoding="utf-8"),
                             "# Academic\n\nacademic sentinel")
            meta = json.loads((skill_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["version"], "v1")
            self.assertEqual(list((skill_dir / "versions").iterdir()), [])

    def test_invalid_material_score_is_rejected_instead_of_reset(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = self.create_sample(Path(temp_dir))
            meta_path = skill_dir / "meta.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["material_sufficiency_score"] = 88
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            before = meta_path.read_bytes()

            for value in ("85ab", "120", "-1", "88%", "8.5"):
                with self.subTest(value=value):
                    with self.assertRaisesRegex(ValueError, "0-100"):
                        update_skill(skill_dir, material_sufficiency_score=value)

            self.assertEqual(before, meta_path.read_bytes())
            self.assertEqual(list((skill_dir / "versions").iterdir()), [])

    def test_material_score_accepts_the_documented_range(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            skill_dir = self.create_sample(Path(temp_dir))

            for value, expected in (("0", 0), ("100", 100), (" 72 ", 72), (65, 65)):
                with self.subTest(value=value):
                    update_skill(skill_dir, material_sufficiency_score=value)
                    meta = json.loads((skill_dir / "meta.json").read_text(encoding="utf-8"))
                    self.assertEqual(meta["material_sufficiency_score"], expected)

    def test_cli_rejects_invalid_material_score_on_create_and_update(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            base_dir = Path(temp_dir) / "advisors"
            skill_dir = self.create_sample(base_dir)

            for action_args in (["--action", "update", "--slug", "advisor-a"],
                                ["--action", "create", "--name", "新导师"]):
                with self.subTest(action=action_args[1]):
                    result = subprocess.run([sys.executable, str(REPO_ROOT / "tools/skill_writer.py"),
                        *action_args, "--base-dir", str(base_dir), "--material-score", "88%"],
                        capture_output=True, text=True, encoding="utf-8")
                    self.assertEqual(result.returncode, 1)
                    self.assertTrue(result.stderr.startswith("错误："), result.stderr)
                    self.assertIn("0-100", result.stderr)
                    self.assertNotIn("Traceback", result.stderr)
                    self.assertNotIn("OK:", result.stdout)

            meta = json.loads((skill_dir / "meta.json").read_text(encoding="utf-8"))
            self.assertEqual(meta["version"], "v1")
            self.assertEqual(meta["material_sufficiency_score"], 60)
            self.assertEqual(sorted(path.name for path in base_dir.iterdir()), ["advisor-a"])


if __name__ == "__main__":
    unittest.main()
