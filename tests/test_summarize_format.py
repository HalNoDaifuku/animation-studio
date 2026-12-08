import unittest

import helpers  # noqa: F401
from watchlib.summarize import build_system_prompt, condense_diff, is_format_only, judgement_of, roles_of, roles_listing


class FormatOnlyTest(unittest.TestCase):
    def test_line_break_only(self):
        self.assertTrue(is_format_only("-P.A.WORKS本文へスキップ\n+P.A.WORKS\n+本文へスキップ"))

    def test_long_line_split_by_newline_condenses_to_nothing(self):
        body = ("--- @\tA\n+++ @\tB\n@@ -1 +1,2 @@\n-P.A.WORKS" + "本文へスキップ。" * 60
                + "\n+P.A.WORKS\n+" + "本文へスキップ。" * 60)
        condensed, _ = condense_diff(body)
        self.assertTrue(is_format_only(condensed))

    def test_real_change_is_not_format_only(self):
        self.assertFalse(is_format_only("-募集中\n+募集終了"))
        self.assertFalse(is_format_only("+原画を募集"))
        self.assertFalse(is_format_only("-原画を募集"))

    def test_judgement_parsed(self):
        self.assertEqual(judgement_of("a\nb\n判定: 変更なし"), "変更なし")


class RolesOfTest(unittest.TestCase):
    NAMES = {"原画": "key_animator", "動画": "in_between", "美術設定・美術監督": "art_direction", "3DCG(工程指定なし)": "cg_3d"}

    def test_names_to_ids(self):
        self.assertEqual(roles_of("a\nb\n職種: 原画、動画\n判定: 募集開始・追加", self.NAMES), ["key_animator", "in_between"])

    def test_name_with_middle_dot_and_parens_stays_whole(self):
        self.assertEqual(roles_of("職種: 美術設定・美術監督、3DCG(工程指定なし)\n判定: 変更なし", self.NAMES), ["art_direction", "cg_3d"])

    def test_none_means_empty_list(self):
        self.assertEqual(roles_of("職種: なし\n判定: 採用と無関係", self.NAMES), [])

    def test_no_line_or_unknown_names_mean_none(self):
        self.assertIsNone(roles_of("a\nb\n判定: 判断できない", self.NAMES))
        self.assertIsNone(roles_of("職種: 宇宙飛行士\n判定: 判断できない", self.NAMES))

    def test_unknown_names_are_dropped_and_duplicates_merged(self):
        self.assertEqual(roles_of("職種: 原画、宇宙飛行士、原画\n判定: 判断できない", self.NAMES), ["key_animator"])

    def test_width_and_ids_tolerated(self):
        self.assertEqual(roles_of("職種：in_between、3DCG（工程指定なし）\n判定: 判断できない", self.NAMES), ["in_between", "cg_3d"])

    def test_judgement_still_found_after_roles_line(self):
        self.assertEqual(judgement_of("a\nb\n職種: 原画\n判定: 募集終了"), "募集終了")


class PromptRolesTest(unittest.TestCase):
    ROLES = {"key_animator": {"name": "原画", "keywords": ["原画", "原画マン"], "exclude_words": ["原画展"]}}

    def test_roles_listed_with_hints(self):
        self.assertIn("- 原画(キーワード例: 原画, 原画マン / 除外: 原画展)", roles_listing(self.ROLES))

    def test_placeholder_replaced(self):
        p = build_system_prompt({"instructions": "リスト:\n{roles}", "examples": []}, self.ROLES)
        self.assertIn("- 原画(", p)
        self.assertNotIn("{roles}", p)


if __name__ == "__main__":
    unittest.main()
