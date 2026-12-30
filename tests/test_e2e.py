import yaml
import os
import shutil
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import helpers
from helpers import MockDiscord, MockRSSHub, MockWeb, load_sample, make_root, write_company
import discord_setup_channels
import check_companies
import rsshub_notify
import urlwatch_notify

CH_A, CH_B, CH_FB, CH_ERR = "100000000000000001", "100000000000000002", "100000000000000003", "100000000000000004"
URLWATCH = os.environ.get("URLWATCH_CMD") or shutil.which("urlwatch") or ("/tmp/uwenv/bin/urlwatch" if Path("/tmp/uwenv/bin/urlwatch").exists() else None)


def run(main, *args, env=None):
    old = dict(os.environ)
    # 実行環境(GitHub Actions の Secrets など)の値が混ざらないよう、関係する環境変数を先に消す
    for key in ("DISCORD_BOT_TOKEN", "DISCORD_GUILD_ID", "RSSHUB_BASE_URL", "RSSHUB_ACCESS_KEY", "URLWATCH_CMD"):
        os.environ.pop(key, None)
    os.environ.update(env or {})
    try:
        return main(list(args))
    finally:
        os.environ.clear()
        os.environ.update(old)


class RsshubE2E(unittest.TestCase):
    def setUp(self):
        self.discord, self.hub = MockDiscord(), MockRSSHub()
        self.addCleanup(self.discord.close)
        self.addCleanup(self.hub.close)
        company = load_sample("cloverworks")
        for platform in ("youtube", "instagram", "bluesky"):   # このクラスのテストは X のフィード1本だけを対象にする
            for acc in (company["sns"]["accounts"].get(platform) or []):
                acc["monitor"] = False
        self.root = make_root(self.discord.base, roles_to_channels={"key_animator": CH_A, "in_between": CH_B},
                              fallback=CH_FB, errors=CH_ERR, companies={"cloverworks": company})
        self.env = {"DISCORD_BOT_TOKEN": "TOK", "RSSHUB_BASE_URL": self.hub.base}
        self.state = self.root / "state.json"
        self.path = "/twitter/user/CloverWorks"

    def go(self, *extra):
        return run(rsshub_notify.main, "--root", str(self.root), "--state", str(self.state), "--retry-wait", "0", "--request-interval", "0", *extra, env=self.env)

    def item(self, i, text, date=None):
        return {"id": str(i), "url": f"https://x.com/CloverWorks/status/{i}", "content_text": text, "date_published": date or (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")}

    def test_baseline_then_notify_once_and_route_by_role(self):
        self.hub.feeds[self.path] = [self.item(1, "既存の採用投稿")]
        self.assertEqual(self.go(), 0)
        self.assertEqual(self.discord.messages(), [])            # 初回は通知しない
        self.hub.feeds[self.path] = [self.item(3, "動画の募集を開始"), self.item(2, "原画マン募集"), self.item(1, "既存の採用投稿")]
        self.assertEqual(self.go(), 0)
        sent = self.discord.messages()
        self.assertEqual([(m["channel"], "原画" in m["content"]) for m in sent[:1]], [(CH_A, True)])   # 古い順: 原画 → 原画チャンネル
        self.assertEqual(sent[1]["channel"], CH_B)                                                      # 動画 → in_between チャンネル
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0]["headers"]["Authorization"], "Bot TOK")
        self.go()
        self.assertEqual(len(self.discord.messages()), 2)        # 同じ投稿は再通知しない

    def test_unmatched_text_goes_only_to_fallback(self):
        self.hub.feeds[self.path] = []
        self.go()
        self.hub.feeds[self.path] = [self.item(1, "採用に関するお知らせ")]
        self.go()
        channels = sorted(m["channel"] for m in self.discord.messages())
        self.assertEqual(channels, [CH_FB])                       # 職種が分からない通知は、全職種ではなく fallback だけ

    def test_text_goes_only_to_matching_roles(self):
        self.hub.feeds[self.path] = []
        self.go()
        self.hub.feeds[self.path] = [self.item(1, "原画マンを募集します")]
        self.go()
        self.assertEqual([m["channel"] for m in self.discord.messages()], [CH_A])   # 原画の channel だけ(動画の CH_B や fallback には送らない)
        self.discord.requests.clear()
        self.hub.feeds[self.path] = [self.item(2, "制作進行を募集します"), self.item(1, "原画マンを募集します")]
        self.go()
        self.assertEqual([m["channel"] for m in self.discord.messages()], [CH_FB])  # 制作進行はチャンネル未割り当て → fallback

    def test_send_failure_keeps_item_unseen_and_exit_1(self):
        self.hub.feeds[self.path] = []
        self.go()
        self.hub.feeds[self.path] = [self.item(1, "原画マン募集")]
        self.discord.fail[CH_A] = [400]
        self.assertEqual(self.go(), 1)
        self.assertEqual(self.go(), 0)                            # 次回、再送される
        self.assertEqual(len(self.discord.messages(CH_A)), 2)       # 失敗した1回 + 再送の1回
        self.go()
        self.assertEqual(len(self.discord.messages(CH_A)), 2)

    def test_limit_and_error_report(self):
        self.hub.feeds[self.path] = []
        self.go()
        self.hub.feeds[self.path] = [self.item(i, "原画募集") for i in range(10, 0, -1)]
        self.go("--limit", "3")
        self.assertEqual(len(self.discord.messages(CH_A)), 3)
        self.go("--limit", "3")
        self.assertEqual(len(self.discord.messages(CH_A)), 3)     # 省略分は既読になり、洪水にならない

    def test_old_posts_are_marked_seen_not_notified(self):
        self.hub.feeds[self.path] = []
        self.go()
        self.hub.feeds[self.path] = [self.item(2, "原画マン募集(新卒)"), self.item(1, "原画マン募集", date="2012-10-26T02:43:00Z")]
        self.go()
        self.assertEqual(len(self.discord.messages(CH_A)), 1)      # 2012年の投稿は届かない
        self.assertIn("新卒", self.discord.messages(CH_A)[0]["content"])
        self.go()
        self.assertEqual(len(self.discord.messages(CH_A)), 1)

    def set_exclude_retweets(self, value: bool):
        import yaml
        path = self.root / "config" / "common.yaml"
        d = yaml.safe_load(path.read_text(encoding="utf-8"))
        d["sns"]["exclude_retweets"] = value
        path.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")

    def test_retweets_are_notified_by_default(self):
        self.hub.feeds[self.path] = []
        self.go()
        self.hub.feeds[self.path] = [self.item(2, "RT @other: 原画マン募集"), self.item(1, "原画マン募集")]
        self.go()
        texts = [m["content"] for m in self.discord.messages(CH_A)]
        self.assertEqual(len(texts), 2)
        self.assertTrue(any("RT @" in t for t in texts))          # リツイートも通知(AIの判定にかける)
        self.go()
        self.assertEqual(len(self.discord.messages(CH_A)), 2)     # 再通知されない

    def test_retweets_are_not_notified_when_excluded(self):
        self.set_exclude_retweets(True)
        self.hub.feeds[self.path] = []
        self.go()
        self.hub.feeds[self.path] = [self.item(2, "RT @other: 原画マン募集"), self.item(1, "原画マン募集")]
        self.go()
        self.assertEqual(len(self.discord.messages(CH_A)), 1)
        self.assertNotIn("RT @", self.discord.messages(CH_A)[0]["content"])
        self.go()
        self.assertEqual(len(self.discord.messages(CH_A)), 1)    # RTは既読扱いで、再判定・再通知されない

    def test_no_filter_smoke_test_sends_latest_posts(self):
        self.hub.feeds[self.path] = [self.item(2, "新作のお知らせ"), self.item(1, "原画マン募集")]
        self.assertEqual(self.go("--no-filter", "--notify-on-first-run", "--limit", "2"), 0)
        contents = [m["content"] for m in self.discord.messages()]
        self.assertTrue(any("新作のお知らせ" in c for c in contents))       # 採用ワードの無い投稿も届く
        self.assertEqual(sum("原画マン募集" in c for c in contents), 1)      # 職種が分かる投稿は、その職種のチャンネルだけ
        self.assertTrue(all("filter=" not in p for p in self.hub.requested))

    def test_feed_error_goes_to_errors_channel_without_failing(self):
        # フィードが無い(404) → 取得エラー
        self.assertEqual(self.go(), 0)
        errs = self.discord.messages(CH_ERR)
        self.assertEqual(len(errs), 1)
        self.assertIn("RSSHub取得エラー", errs[0]["content"])

    def test_failed_feed_is_retried_after_all_feeds_and_recovers(self):
        self.hub.feeds[self.path] = [self.item(1, "既存")]
        self.assertEqual(self.go(), 0)                            # 初回(既読にするだけ)
        self.hub.feeds[self.path] = [self.item(2, "原画マン募集"), self.item(1, "既存")]
        self.hub.fail_first[self.path] = 2                        # 最初の2回は失敗、3回目(再試行2回目)で成功
        self.hub.requested.clear()
        self.assertEqual(self.go(), 0)
        self.assertEqual(len(self.hub.requested), 3)
        self.assertEqual(self.discord.messages(CH_ERR), [])       # 再試行で取れたので、エラー通知なし
        self.assertEqual(len(self.discord.messages(CH_A)), 1)     # 新着は通常どおり通知される

    def test_retry_gives_up_and_error_is_notified_every_run(self):
        self.assertEqual(self.go(), 0)                            # 404 のまま
        self.assertEqual(len(self.hub.requested), 3)              # 1回 + 再試行2回
        self.assertEqual(len(self.discord.messages(CH_ERR)), 1)
        self.hub.requested.clear()
        self.assertEqual(self.go(), 0)                            # 直後にもう一度
        self.assertEqual(len(self.discord.messages(CH_ERR)), 2)   # error_renotify_hours が0なので、毎回通知する
        self.assertEqual(len(self.hub.requested), 1)              # 続けて失敗しているフィードは、取り直さない(1回だけ確認)

    def test_access_key_sent_but_never_printed(self):
        self.hub.require_key = "SECRETKEY"
        self.hub.feeds[self.path] = [self.item(1, "x")]
        self.env["RSSHUB_ACCESS_KEY"] = "SECRETKEY"
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.go("--notify-on-first-run")
            self.go("--list")
        self.assertTrue(any("key=SECRETKEY" in p for p in self.hub.requested))
        self.assertNotIn("SECRETKEY", buf.getvalue())
        self.assertTrue(self.discord.messages())

    def test_dry_run_sends_nothing_and_saves_nothing(self):
        self.hub.feeds[self.path] = [self.item(1, "x")]
        self.assertEqual(self.go("--dry-run", "--notify-on-first-run"), 0)
        self.assertEqual(self.discord.requests, [])
        self.assertFalse(self.state.exists())

    def test_config_error_and_missing_token(self):
        self.env.pop("DISCORD_BOT_TOKEN")
        self.assertEqual(self.go(), 2)
        write_company(self.root, "broken", {"id": "x"})
        self.env["DISCORD_BOT_TOKEN"] = "TOK"
        self.assertEqual(self.go(), 2)


@unittest.skipUnless(URLWATCH, "urlwatch が無いのでスキップ(pip install urlwatch)")
class UrlwatchE2E(unittest.TestCase):
    def setUp(self):
        self.discord, self.web = MockDiscord(), MockWeb({"/recruit/": "<html><body><p>制作進行を募集</p><script>var nonce='a1'</script></body></html>"})
        self.addCleanup(self.discord.close)
        self.addCleanup(self.web.close)
        company = load_sample("cloverworks")
        company["monitors"][0]["url"] = self.web.base + "/recruit/"
        company["monitors"].append({"id": "gone", "name": "消えるページ", "url": self.web.base + "/missing/", "category": "news", "enabled": True,
                                    "roles": ["finishing"], "snippets": [], "skip_common_excludes": [], "urlwatch": {"max_tries": 1}})
        self.root = make_root(self.discord.base, roles_to_channels={"key_animator": CH_A, "production_assistant": CH_B, "finishing": CH_A},
                              fallback=CH_FB, errors=CH_ERR, companies={"cloverworks": company})
        self.env = {"DISCORD_BOT_TOKEN": "TOK"}

    def go(self, *extra):
        return run(urlwatch_notify.main, "--root", str(self.root), "--urlwatch-cmd", URLWATCH, "--retry-wait", "0", *extra, env=self.env)

    def test_full_cycle(self):
        self.assertEqual(self.go("--skip-new"), 0)
        self.assertEqual([m for m in self.discord.messages() if "エラー" not in m["content"]], [])   # NEW は送らない
        errs = self.discord.messages(CH_ERR)
        self.assertEqual(len(errs), 1)                              # 404 は errors チャンネルへ
        self.assertIn("消えるページ - 株式会社CloverWorks", errs[0]["content"])
        self.discord.requests.clear()

        self.go("--skip-new")                                       # 変更なし → 通知なし(エラーは継続して出る)
        self.assertEqual([m for m in self.discord.messages() if m["channel"] != CH_ERR], [])
        self.discord.requests.clear()

        self.web.pages["/recruit/"] = "<html><body><p>制作進行を募集</p><script>var nonce='ZZZ'</script></body></html>"
        self.go("--skip-new")                                       # script だけの変更(nonce) → 誤検知しない
        self.assertEqual([m for m in self.discord.messages() if m["channel"] != CH_ERR], [])

        self.web.pages["/recruit/"] = "<html><body><p>制作進行を募集</p><p>原画を募集</p></body></html>"
        self.assertEqual(self.go("--skip-new"), 0)
        changed = [m for m in self.discord.messages() if "変更検知" in m["content"]]
        self.assertTrue(changed)
        self.assertTrue(all(len(m["content"]) <= 2000 and any("原画を募集" in f[1].decode() for f in m["files"]) for m in changed))   # 差分はファイルで添付
        self.assertTrue(all(m["flags"] == 4 for m in changed))
        self.assertEqual({m["channel"] for m in changed}, {CH_A, CH_B})          # 増えた行にある職種(原画・制作進行)だけ。他の職種や fallback には送らない

    def test_flip_flop_back_to_seen_content_is_not_notified(self):
        a = "<html><body><p>制作進行を募集</p></body></html>"
        b = "<html><body><p>制作進行を募集</p><p>原画を募集</p></body></html>"
        c = "<html><body><p>制作進行を募集</p><p>仕上げを募集</p></body></html>"

        def changed():
            return [m for m in self.discord.messages() if "変更検知" in m["content"]]
        self.web.pages["/recruit/"] = a
        self.go("--skip-new")                       # A を記録
        self.web.pages["/recruit/"] = b
        self.go("--skip-new")
        self.assertTrue(changed())                  # A→B: 最初の変化は通知する
        self.discord.requests.clear()
        self.web.pages["/recruit/"] = a
        self.go("--skip-new")                       # B→A: 見たことのある内容への戻り → 通知しない
        self.assertEqual(changed(), [])
        self.web.pages["/recruit/"] = b
        self.go("--skip-new")                       # A→B: これも戻り
        self.assertEqual(changed(), [])
        self.web.pages["/recruit/"] = c
        self.go("--skip-new")                       # 見たことのない内容 → 通知する
        self.assertTrue(changed())

    def test_revert_after_a_long_stable_state_is_notified(self):
        import json
        a = "<html><body><p>制作進行を募集</p></body></html>"
        b = "<html><body><p>制作進行を募集</p><p>原画を募集</p></body></html>"
        self.web.pages["/recruit/"] = a
        self.go("--skip-new")
        self.web.pages["/recruit/"] = b
        self.go("--skip-new")                       # A→B
        st = self.root / ".urlwatch" / "error-state.json"
        data = json.loads(st.read_text(encoding="utf-8"))
        for seen in data["contents"].values():      # B が13時間前から続いていたことにする
            for entry in seen:
                entry[1] -= 13 * 3600
        st.write_text(json.dumps(data), encoding="utf-8")
        self.discord.requests.clear()
        self.web.pages["/recruit/"] = a
        self.go("--skip-new")                       # 長く続いた B から A へ戻った → 本当の変更として通知する
        self.assertTrue([m for m in self.discord.messages() if "変更検知" in m["content"]])

    def test_revert_suppression_off_notifies_every_flip(self):
        import yaml
        p = self.root / "config" / "common.yaml"
        d = yaml.safe_load(p.read_text(encoding="utf-8"))
        d["web"]["revert_suppression"]["history"] = 0
        p.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
        a = "<html><body><p>制作進行を募集</p></body></html>"
        b = "<html><body><p>制作進行を募集</p><p>原画を募集</p></body></html>"
        self.web.pages["/recruit/"] = a
        self.go("--skip-new")
        self.web.pages["/recruit/"] = b
        self.go("--skip-new")
        self.discord.requests.clear()
        self.web.pages["/recruit/"] = a
        self.go("--skip-new")
        self.assertTrue([m for m in self.discord.messages() if "変更検知" in m["content"]])

    def test_error_is_retried_and_notified_every_run(self):
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(self.go("--skip-new"), 0)
        self.assertIn("[再試行 1/3]", buf.getvalue())              # エラーのジョブだけ、全部終わってから取り直す
        self.assertEqual(len(self.discord.messages(CH_ERR)), 1)
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            self.go("--skip-new")
        self.assertEqual(len(self.discord.messages(CH_ERR)), 2)    # error_renotify_hours が0なので、毎回通知する
        self.assertIn("[再試行しない]", buf2.getvalue())            # 続けて失敗しているものは、毎回取り直さない
        self.assertNotIn("[再試行 1/3]", buf2.getvalue())
        self.assertIn("[報告なし]", buf2.getvalue())
        self.assertNotIn("今のURLの状態", buf2.getvalue())          # 既定では1件ずつ取得しない
        self.go("--skip-new", "--retry-rounds", "0")
        self.assertEqual(len(self.discord.messages(CH_ERR)), 3)    # 3回の実行で、毎回1件ずつ

    def test_error_is_held_until_it_fails_in_consecutive_runs(self):
        import yaml
        cp = self.root / "config" / "common.yaml"
        d = yaml.safe_load(cp.read_text(encoding="utf-8"))
        d["web"]["error_min_failures"] = 3
        cp.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
        for _ in range(2):
            self.go("--skip-new", "--retry-rounds", "0")
            self.assertEqual(self.discord.messages(CH_ERR), [])        # 1回目・2回目は、通知しない
        self.go("--skip-new", "--retry-rounds", "0")
        self.assertEqual(len(self.discord.messages(CH_ERR)), 1)        # 3回続けて失敗したので、通知する
        self.go("--skip-new", "--retry-rounds", "0")
        self.assertEqual(len(self.discord.messages(CH_ERR)), 2)        # その後は、続く限り毎回
        self.web.pages["/missing/"] = "<html><body><p>復活</p></body></html>"
        self.go("--skip-new", "--retry-rounds", "0")                   # 直ったら、回数は0に戻る
        self.web.pages.pop("/missing/")
        self.go("--skip-new", "--retry-rounds", "0")
        self.assertEqual(len(self.discord.messages(CH_ERR)), 2)        # また1回目からなので、通知しない

    def test_bot_challenge_page_is_an_error_not_a_change(self):
        challenge = "<html><body><p>One moment, please...</p><p>Please wait while your request is being verified...</p></body></html>"
        self.go("--skip-new")                                       # 通常のページを保存
        self.discord.requests.clear()
        self.web.pages["/recruit/"] = challenge
        self.go("--skip-new", "--retry-rounds", "2")                # 取り直しても確認ページのまま
        self.assertEqual([m for m in self.discord.messages() if "変更検知" in m["content"]], [])   # 変更としては通知しない
        self.web.pages["/recruit/"] = "<html><body><p>制作進行を募集</p></body></html>"
        self.go("--skip-new")                                       # 元に戻っても「変更」にならない(保存内容は更新されていない)
        self.assertEqual([m for m in self.discord.messages() if "変更検知" in m["content"]], [])

    def test_maintenance_page_is_an_error_not_a_change(self):
        maint = "<html><body><p>メンテナンス中</p><p>現在、システムのメンテナンスを実施しています。</p><p>The service is under maintenance.</p></body></html>"
        self.go("--skip-new")
        self.discord.requests.clear()
        self.web.pages["/recruit/"] = maint
        self.go("--skip-new", "--retry-rounds", "0")
        self.assertEqual([m for m in self.discord.messages() if "変更検知" in m["content"]], [])   # 変更としては通知しない
        self.web.pages["/recruit/"] = "<html><body><p>制作進行を募集</p></body></html>"
        self.go("--skip-new")
        self.assertEqual([m for m in self.discord.messages() if "変更検知" in m["content"]], [])   # 保存内容は更新されていない

    def test_last_modified_meta_is_ignored(self):
        import re
        from watchlib.config import load_config
        f = load_config(make_root(companies={})).web["excludes"]["strip_last_modified_meta"]["filter"][0]["re.sub"]
        a = '<meta http-equiv="Last-Modified" content="Thu, 19 Nov 2026 13:53:34 GMT"><meta charset="utf-8"><p>募集</p>'
        b = '<meta content="Thu, 19 Nov 2026 14:16:03 GMT" http-equiv="Last-Modified" /><meta charset="utf-8"><p>募集</p>'
        self.assertEqual(re.sub(f["pattern"], f["repl"], a), re.sub(f["pattern"], f["repl"], b))
        self.assertIn("募集", re.sub(f["pattern"], f["repl"], a))

    def test_generator_meta_and_wordpress_ver_are_ignored(self):
        import re
        from watchlib.config import load_config
        ex = load_config(make_root(companies={})).web["excludes"]
        html = ('<meta name="generator" content="WordPress 7.1.5" />'
                '<link href="https://x/a.css?family=M&#038;display=swap&#038;ver=7.1.5" rel="stylesheet">')
        for name in ("strip_generator_meta", "strip_asset_versions"):
            for f in ex[name]["filter"]:
                html = re.sub(f["re.sub"]["pattern"], f["re.sub"]["repl"], html)
        self.assertNotIn("7.1.5", html)

    def test_herp_similar_companies_block_is_ignored(self):
        import re
        from watchlib.config import load_config
        f = load_config(make_root(companies={})).web["excludes"]["strip_herp_similar_companies"]["filter"][0]["re.sub"]
        a = "有給取得推奨\n企業概要COMPANY OVERVIEW本社東京類似している企業株式会社Lime美容サロン従業員数81人本求人はHERP Career経由"
        b = "有給取得推奨\n企業概要COMPANY OVERVIEW本社東京類似している企業株式会社Legalscape法律AI従業員数65人本求人はHERP Career経由"
        self.assertEqual(re.sub(f["pattern"], f["repl"], a), re.sub(f["pattern"], f["repl"], b))
        self.assertIn("本社東京", re.sub(f["pattern"], f["repl"], a))     # 求人本文は残る

    def test_bot_challenge_recovers_by_retry(self):
        self.go("--skip-new")
        self.discord.requests.clear()
        calls = {"n": 0}
        good = "<html><body><p>制作進行を募集</p><p>原画を募集</p></body></html>"
        bad = "<html><body><p>Just a moment...</p></body></html>"
        orig = self.web.pages

        class Flaky(dict):
            def get(self_inner, k, d=None):
                if k == "/recruit/":
                    calls["n"] += 1
                    return bad if calls["n"] == 1 else good   # 1回目だけ確認ページ
                return dict.get(self_inner, k, d)
        self.web.pages = Flaky(orig)
        self.go("--skip-new")
        changed = [m for m in self.discord.messages() if "変更検知" in m["content"]]
        self.assertEqual(sorted(m["channel"] for m in changed), sorted([CH_A, CH_B]))   # 取り直して取れた分を、職種ごとに1回ずつ通知する
        self.assertFalse(any("One moment" in m["content"] or "Just a moment" in m["content"] for m in changed))

    def test_dry_run_does_not_advance_cache(self):
        self.go("--skip-new")
        self.web.pages["/recruit/"] = "<html><body><p>内容が変わった</p></body></html>"
        self.discord.requests.clear()
        self.go("--dry-run")
        self.assertEqual(self.discord.requests, [])
        self.go("--skip-new")                                       # dry-run のあとでも、本番でちゃんと検知できる
        self.assertTrue([m for m in self.discord.messages() if "変更検知" in m["content"]])

    def test_report_file_and_generate_only(self):
        report = self.root / "r.txt"
        report.write_text("=" * 75 + "\n01. CHANGED: 採用情報 - 株式会社CloverWorks ( http://x/ )\n" + "=" * 75 + "\n\n" + "-" * 75 +
                          "\nCHANGED: 採用情報 - 株式会社CloverWorks ( http://x/ )\n" + "-" * 75 + "\n-古い\n+新しい\n", encoding="utf-8")
        self.assertEqual(self.go("--report", str(report)), 0)
        self.assertTrue(any("+新しい" in m["content"] or any("+新しい" in f[1].decode() for f in m["files"]) for m in self.discord.messages()))
        self.assertEqual(self.go("--generate-only"), 0)
        self.assertTrue((self.root / "build" / "urls.yaml").exists())

    def test_baseline_records_without_notifying(self):
        report = self.root / "r.txt"
        report.write_text("-" * 75 + "\nCHANGED: 採用情報 - 株式会社CloverWorks ( http://x/ )\n" + "-" * 75 + "\n-古い\n+新しい\n"
                          + "-" * 75 + "\nERROR: 消えるページ - 株式会社CloverWorks ( http://x/gone )\n" + "-" * 75 + "\nHTTP 404\n", encoding="utf-8")
        self.assertEqual(self.go("--report", str(report), "--baseline"), 0)
        sent = " ".join(m["content"] for m in self.discord.messages())
        self.assertNotIn("+新しい", sent)               # 変更は通知しない
        self.assertIn("消えるページ", sent)              # エラーは通知する

    def test_summary_lists_jobs_missing_from_report(self):
        import io, contextlib
        report = self.root / "r.txt"
        report.write_text("-" * 75 + "\nNEW: 採用情報 - 株式会社CloverWorks ( http://x/ )\n" + "-" * 75 + "\n", encoding="utf-8")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.go("--report", str(report), "--skip-new", "--dry-run", "--explain-unreported")
        out = buf.getvalue()
        self.assertIn("NEW 1件", out)
        self.assertIn("[報告なし] 消えるページ - 株式会社CloverWorks", out)
        self.assertIn("今のURLの状態: HTTP 404", out)   # 原因調べとして、実際のURLを1回取得する

    def test_command_job_and_job_name_override(self):
        company = load_sample("cloverworks")
        company["slug"] = "cmdco"
        company["id"] = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        company["display_name"] = "コマンド社"
        last = self.root / "last-good.txt"
        company["monitors"] = [{"id": "recruit", "name": "採用情報", "job_name": "元の名前のまま", "category": "recruit",
                                "url": self.web.base + "/recruit/", "enabled": True, "roles": [], "snippets": [],
                                "skip_common_excludes": ["all"],
                                "command": f"{sys.executable} scripts/fetch_urlwatch_last_good.py --url {self.web.base}/recruit/ "
                                           f"--last-good {last} --retries 1 --sleep 0 --timeout 10"}]
        write_company(self.root, "cmdco", company)
        for stem in ("cloverworks",):
            (self.root / "db" / "companies" / f"{stem}.yaml").unlink()
        cwd = os.getcwd()
        os.chdir(helpers.REPO)  # command は、リポジトリのルートで実行される
        try:
            self.assertEqual(self.go("--skip-new"), 0)
            self.web.pages["/recruit/"] = "<html><body><p>制作進行・原画を募集</p></body></html>"
            self.assertEqual(self.go("--skip-new"), 0)
        finally:
            os.chdir(cwd)
        changed = [m for m in self.discord.messages() if "変更検知: 元の名前のまま" in m["content"]]
        self.assertTrue(changed)
        self.assertIn(f"URL: {self.web.base}/recruit/", changed[0]["content"])   # コマンドではなく、表示用のURL
        self.assertNotIn("fetch_urlwatch_last_good", changed[0]["content"])

    def _portal_setup(self, route_like_studio: bool = True):
        import yaml
        portal = load_sample("cloverworks")
        portal.update(slug="jobsite", id="bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb", display_name="就活サイト", roles=[])
        portal["monitors"][0].update(url=self.web.base + "/recruit/", roles=[])
        write_company(self.root, "jobsite", portal, folder="portals")   # portals/ に置けば、type は自動で portal
        (self.root / "db" / "companies" / "cloverworks.yaml").unlink()
        cpath = self.root / "config" / "common.yaml"
        c = yaml.safe_load(cpath.read_text(encoding="utf-8"))
        c["company_types"]["portal"]["route_like_studio"] = route_like_studio
        cpath.write_text(yaml.safe_dump(c, allow_unicode=True), encoding="utf-8")
        path = self.root / "config" / "discord.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data["discord"]["channels"]["types"] = {"portal": "100000000000000009"}
        path.write_text(yaml.safe_dump(data), encoding="utf-8")

    def test_portal_is_routed_like_a_studio(self):
        self._portal_setup(route_like_studio=True)
        self.web.pages["/recruit/"] = "<html><body>\n<p>お知らせ</p>\n</body></html>"
        self.go("--skip-new")
        self.web.pages["/recruit/"] = "<html><body>\n<p>お知らせ</p>\n<p>原画を募集</p>\n</body></html>"
        self.go("--skip-new")
        changed = [m for m in self.discord.messages() if "変更検知" in m["content"]]
        self.assertEqual({m["channel"] for m in changed}, {CH_A})   # 職種(原画)のチャンネルへ。portal 用のチャンネルには送らない

    def test_portal_without_role_words_goes_to_fallback(self):
        self._portal_setup(route_like_studio=True)
        self.web.pages["/recruit/"] = "<html><body>\n<p>お知らせ</p>\n</body></html>"
        self.go("--skip-new")
        self.web.pages["/recruit/"] = "<html><body>\n<p>お知らせ</p>\n<p>新着情報です</p>\n</body></html>"
        self.go("--skip-new")
        changed = [m for m in self.discord.messages() if "変更検知" in m["content"]]
        self.assertEqual({m["channel"] for m in changed}, {CH_FB})  # 職種の語がなければ fallback(portal 用のチャンネルではない)

    def test_portal_goes_to_type_channel_when_not_routed_like_studio(self):
        self._portal_setup(route_like_studio=False)
        self.go("--skip-new")
        self.web.pages["/recruit/"] = "<html><body><p>新着の求人</p></body></html>"
        self.go("--skip-new")
        changed = [m for m in self.discord.messages() if "変更検知" in m["content"]]
        self.assertEqual([m["channel"] for m in changed], ["100000000000000009"])   # 職種のチャンネルでも fallback でもない

    def test_missing_filter_module_stops_before_running(self):
        from watchlib.urlwatch_jobs import missing_filter_modules
        jobs = [{"name": "A", "filter": ["beautify", {"re.sub": {"pattern": "a"}}]}, {"name": "B", "filter": ["strip"]}]
        self.assertEqual(missing_filter_modules(jobs, find_spec=lambda m: None), {"bs4": ["A"]})
        self.assertEqual(missing_filter_modules(jobs, find_spec=lambda m: object()), {})

    def test_wayback_failure_does_not_block(self):
        import watchlib.runners as runners
        report = self.root / "r.txt"
        report.write_text("-" * 75 + "\nCHANGED: 採用情報 - 株式会社CloverWorks ( http://x/ )\n" + "-" * 75 + "\n+新しい\n", encoding="utf-8")
        orig = runners.wayback_mod.capture
        runners.wayback_mod.capture = lambda url, **kw: ("", "HTTP 429")
        try:
            self.assertEqual(self.go("--report", str(report), "--wayback"), 0)
        finally:
            runners.wayback_mod.capture = orig
        self.assertTrue(any("保存失敗(HTTP 429)" in m["content"] for m in self.discord.messages()))


class SetupChannelsE2E(unittest.TestCase):
    def test_plan_apply_reuse(self):
        discord = MockDiscord()
        self.addCleanup(discord.close)
        root = make_root(discord.base, companies={"cloverworks": load_sample("cloverworks")})
        env = {"DISCORD_BOT_TOKEN": "TOK", "DISCORD_GUILD_ID": "777"}
        self.assertEqual(run(discord_setup_channels.main, "--root", str(root), env=env), 0)
        self.assertEqual([r for r in discord.requests if r["method"] == "POST"], [])   # 計画だけ
        self.assertEqual(run(discord_setup_channels.main, "--root", str(root), "--apply", env=env), 0)
        posts = [r["json"] for r in discord.requests if r["method"] == "POST"]
        self.assertEqual(posts[0]["type"], 4)                                           # カテゴリ
        names = [p["name"] for p in posts if p["type"] == 0]
        self.assertEqual(len(names), 2 + len(yaml.safe_load((helpers.REPO / "config" / "common.yaml").read_text(encoding="utf-8"))["job_roles"]))   # fallback+errors+全職種(本文から全職種に振り分けるため)
        self.assertIn("key-animator", names)
        self.assertTrue(all("parent_id" in p for p in posts if p["type"] == 0))
        before = len(posts)
        run(discord_setup_channels.main, "--root", str(root), "--apply", env=env)       # 2回目は再利用
        self.assertEqual(len([r for r in discord.requests if r["method"] == "POST"]), before)

    def test_over_50_channels_split_categories(self):
        from watchlib.channels import plan_channels
        from watchlib.config import load_config
        cfg = load_config(make_root())
        fake = {f"r{i}": {"name": f"r{i}"} for i in range(60)}
        cfg.common["job_roles"] = fake
        plan = plan_channels(cfg, [], "カテゴリ", list(fake))
        self.assertEqual(plan[0].category, "カテゴリ")
        self.assertEqual(plan[-1].category, "カテゴリ (2)")


class CheckScript(unittest.TestCase):
    def test_exit_codes(self):
        root = make_root(companies={"cloverworks": load_sample("cloverworks")})
        self.assertEqual(check_companies.main(["--root", str(root)]), 0)
        self.assertEqual(check_companies.main(["--root", str(root), "--strict"]), 1)   # 警告(未割り当て)で失敗
        c = load_sample("cloverworks"); c["id"] = "bad"
        write_company(root, "cloverworks", c)
        self.assertEqual(check_companies.main(["--root", str(root)]), 1)


if __name__ == "__main__":
    unittest.main()


class LogContentTest(unittest.TestCase):
    """Actions のログに内容が出ること、機密(トークン・RSSHubのURL・チャンネルID)が出ないこと。"""

    def test_notification_logged_without_secrets(self):
        import io, contextlib
        discord, hub = MockDiscord(), MockRSSHub()
        self.addCleanup(discord.close)
        self.addCleanup(hub.close)
        company = load_sample("cloverworks")
        for platform in ("youtube", "instagram", "bluesky"):
            for acc in (company["sns"]["accounts"].get(platform) or []):
                acc["monitor"] = False
        root = make_root(discord.base, roles_to_channels={"key_animator": CH_A}, fallback=CH_FB, errors=CH_ERR,
                         companies={"cloverworks": company})
        env = {"DISCORD_BOT_TOKEN": "SECRETTOKEN", "RSSHUB_BASE_URL": hub.base, "RSSHUB_ACCESS_KEY": "SECRETKEY"}
        hub.require_key = "SECRETKEY"
        path = "/twitter/user/CloverWorks"
        now = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        hub.feeds[path] = []
        args = ("--root", str(root), "--state", str(root / "s.json"), "--retry-wait", "0", "--request-interval", "0")
        run(rsshub_notify.main, *args, env=env)
        hub.feeds[path] = [{"id": "9", "url": "https://x.com/CloverWorks/status/9", "content_text": "原画マン募集 ::set-output x", "date_published": now}]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            run(rsshub_notify.main, *args, env=env)
        out = buf.getvalue()
        self.assertIn("[通知]", out)
        self.assertIn("原画マン募集", out)
        self.assertIn("https://x.com/CloverWorks/status/9", out)
        self.assertNotIn("::set-output", out)
        for secret in ("SECRETTOKEN", "SECRETKEY", hub.base, CH_A, CH_FB, CH_ERR):
            self.assertNotIn(secret, out)


class AiRoleRoutingE2E(unittest.TestCase):
    """サイト監視: AI要約の「職種:」の行で送り先を決める(summary.route_by_ai)。"""

    BASE = "<html><body>" + "".join(f"<p>お知らせその{i}</p>" for i in range(3)) + "</body></html>"
    ADD = "".join(f"<p>アニメーターを募集します。詳細はフォームからお問い合わせください({i})。</p>" for i in range(4))   # 職種のキーワードを含まない

    def setUp(self):
        import yaml
        self.discord, self.web, self.gemini = MockDiscord(), MockWeb({"/p/": self.BASE}), helpers.MockGemini()
        for s in (self.discord, self.web, self.gemini):
            self.addCleanup(s.close)
        self.yaml = yaml
        self.env = {"DISCORD_BOT_TOKEN": "TOK", "GEMINI_API_KEY": "SECRET-KEY-123"}

    def setup_root(self, *, roles, route=True):
        company = load_sample("cloverworks")
        company["monitors"] = [{"id": "p", "name": "採用ページ", "url": self.web.base + "/p/", "category": "recruit", "enabled": True,
                                "roles": roles, "snippets": [], "skip_common_excludes": [], "urlwatch": {}}]
        self.root = make_root(self.discord.base, roles_to_channels={"key_animator": CH_A, "production_assistant": CH_B},
                              fallback=CH_FB, errors=CH_ERR, companies={"cloverworks": company})
        p = self.root / "config" / "ai.yaml"
        cfg = self.yaml.safe_load(p.read_text(encoding="utf-8"))
        cfg["summary"].update({"enabled": True, "base_url": self.gemini.base, "request_interval_seconds": 0, "route_by_ai": route})
        p.write_text(self.yaml.safe_dump(cfg, allow_unicode=True), encoding="utf-8")

    def go(self):
        return run(urlwatch_notify.main, "--root", str(self.root), "--urlwatch-cmd", URLWATCH, "--retry-wait", "0", "--skip-new", env=self.env)

    def run_change(self, reply: str):
        self.go()                                   # 1回目で基準を作る
        self.discord.requests.clear()
        self.web.pages["/p/"] = self.BASE.replace("</body>", self.ADD + "</body>")
        self.gemini.replies = [reply]
        self.go()
        return lambda ch: [m for m in self.discord.messages(ch) if "変更検知" in m["content"]]

    def test_ai_roles_decide_channels(self):
        self.setup_root(roles=[])
        sent = self.run_change("アニメーターの募集が追加されました。\n原画と制作進行の募集です。\n職種: 原画、制作進行\n判定: 募集開始・追加")
        self.assertTrue(sent(CH_A) and sent(CH_B))
        self.assertEqual(sent(CH_FB), [])

    def test_ai_roles_none_goes_to_fallback(self):
        self.setup_root(roles=[])
        sent = self.run_change("お知らせが追加されました。\n職種は読み取れません。\n職種: なし\n判定: 募集開始・追加")
        self.assertTrue(sent(CH_FB))
        self.assertEqual(sent(CH_A) + sent(CH_B), [])

    def test_role_specific_page_keeps_its_roles_when_ai_says_none(self):
        self.setup_root(roles=["production_assistant"])
        sent = self.run_change("お知らせが追加されました。\n職種は読み取れません。\n職種: なし\n判定: 募集開始・追加")
        self.assertTrue(sent(CH_B))
        self.assertEqual(sent(CH_FB) + sent(CH_A), [])

    def test_unknown_role_name_falls_back_to_keywords(self):
        self.setup_root(roles=[])   # キーワードの職種もないので、fallback のまま
        sent = self.run_change("募集が追加されました。\n作り話の職種です。\n職種: 宇宙飛行士\n判定: 募集開始・追加")
        self.assertTrue(sent(CH_FB))
        self.assertEqual(sent(CH_A) + sent(CH_B), [])

    def test_route_by_ai_off_uses_keywords_only(self):
        self.setup_root(roles=[], route=False)
        sent = self.run_change("アニメーターの募集が追加されました。\n原画の募集です。\n職種: 原画\n判定: 募集開始・追加")
        self.assertTrue(sent(CH_FB))
        self.assertEqual(sent(CH_A), [])


class AiSummaryE2E(unittest.TestCase):
    """変更通知のAI要約: 要約+差分ファイル、上限・失敗・短い差分・エラーの扱い。"""

    LONG_A = "<html><body>" + "".join(f"<p>募集職種{i}</p>" for i in range(3)) + "</body></html>"

    def setUp(self):
        import yaml
        self.discord, self.web, self.gemini = MockDiscord(), MockWeb({"/recruit/": self.LONG_A, "/two/": self.LONG_A}), helpers.MockGemini()
        for s in (self.discord, self.web, self.gemini):
            self.addCleanup(s.close)
        company = load_sample("cloverworks")
        company["monitors"] = [{"id": "one", "name": "一つ目", "url": self.web.base + "/recruit/", "category": "recruit", "enabled": True,
                                "roles": ["production_assistant"], "snippets": [], "skip_common_excludes": [], "urlwatch": {}}]
        company["monitors"].append({"id": "two", "name": "二つ目", "url": self.web.base + "/two/", "category": "recruit", "enabled": True,
                                    "roles": ["key_animator"], "snippets": [], "skip_common_excludes": [], "urlwatch": {}})
        company["monitors"].append({"id": "gone", "name": "消えるページ", "url": self.web.base + "/missing/", "category": "news", "enabled": True,
                                    "roles": ["finishing"], "snippets": [], "skip_common_excludes": [], "urlwatch": {"max_tries": 1}})
        self.root = make_root(self.discord.base, roles_to_channels={"key_animator": CH_A, "production_assistant": CH_B, "finishing": CH_A},
                              fallback=CH_FB, errors=CH_ERR, companies={"cloverworks": company})
        cfg_path = self.root / "config" / "ai.yaml"
        self.cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        self.cfg_path = cfg_path
        self.env = {"DISCORD_BOT_TOKEN": "TOK", "GEMINI_API_KEY": "SECRET-KEY-123"}
        self.set_ai(base_url=self.gemini.base, request_interval_seconds=0)

    def set_ai(self, **kw):
        import yaml
        self.cfg["summary"].update({"enabled": True, **kw})
        self.cfg_path.write_text(yaml.safe_dump(self.cfg, allow_unicode=True), encoding="utf-8")

    def go(self, *extra):
        return run(urlwatch_notify.main, "--root", str(self.root), "--urlwatch-cmd", URLWATCH, "--retry-wait", "0", *extra, env=self.env)

    def change(self, extra: str):
        self.go("--skip-new")                                   # 1回目で基準を作る
        self.discord.requests.clear()
        for path in ("/recruit/", "/two/"):
            self.web.pages[path] = self.LONG_A.replace("</body>", extra + "</body>")
        self.gemini.requests.clear()

    LONG_ADD = "".join(f"<p>追加された募集職種その{i}の説明文です。応募はフォームから。</p>" for i in range(6))

    def changed_msgs(self):
        return [m for m in self.discord.messages() if "変更検知" in m["content"]]

    def test_irrelevant_judgement_goes_to_irrelevant_web_channel(self):
        import yaml
        CH_IRR = "100000000000000009"
        dp = self.root / "config" / "discord.yaml"
        d = yaml.safe_load(dp.read_text(encoding="utf-8"))
        d["discord"]["channels"]["irrelevant"] = {"web": CH_IRR}
        dp.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
        self.gemini.replies = ["作品情報の追加です。\n採用との関係はありません。\n判定: 採用と無関係"] * 2
        self.change(self.LONG_ADD)
        self.go("--skip-new")
        irr = self.discord.messages(CH_IRR)
        self.assertTrue(irr)
        self.assertTrue(all("AI要約" in m["content"] and m["files"] for m in irr))
        others = [m for m in self.changed_msgs() if m not in irr]
        self.assertEqual(others, [])

    def _wayback_run(self, replies):
        import watchlib.runners as runners
        calls = []
        orig = runners.wayback_mod.capture
        runners.wayback_mod.capture = lambda url, **kw: (calls.append(url) or ("https://web.archive.org/web/1/" + url, ""))
        try:
            self.gemini.replies = replies
            self.change(self.LONG_ADD)
            self.go("--skip-new", "--wayback")
        finally:
            runners.wayback_mod.capture = orig
        return calls

    def test_wayback_is_skipped_when_ai_judges_irrelevant_or_unchanged(self):
        calls = self._wayback_run(["作品情報の追加です。\n採用との関係はありません。\n職種: なし\n判定: 採用と無関係",
                                   "表記だけの変更です。\n採用に関わる変更はありません。\n職種: なし\n判定: 変更なし"])
        self.assertEqual(calls, [])                                           # 保存しない
        msgs = self.changed_msgs()
        self.assertTrue(msgs)
        self.assertTrue(all("Wayback" not in m["content"] for m in msgs))     # 通知にも Wayback の行は出ない

    def test_wayback_is_saved_when_ai_judges_relevant_or_cannot_judge(self):
        calls = self._wayback_run(["職種が追加されました。\n新しい職種の募集です。\n職種: 制作進行\n判定: 募集開始・追加",
                                   "判断できない変更です。\n詳細は不明です。\n職種: なし\n判定: 判断できない"])
        self.assertEqual(len(calls), 2)                                       # 無関係でなければ、今までどおり保存する
        self.assertTrue(all("Wayback: https://web.archive.org/" in m["content"] for m in self.changed_msgs()))

    def test_format_only_change_is_judged_unchanged_without_ai_and_goes_to_irrelevant(self):
        import yaml
        CH_IRR = "100000000000000009"
        dp = self.root / "config" / "discord.yaml"
        d = yaml.safe_load(dp.read_text(encoding="utf-8"))
        d["discord"]["channels"]["irrelevant"] = {"web": CH_IRR}
        dp.write_text(yaml.safe_dump(d, allow_unicode=True), encoding="utf-8")
        self.go("--skip-new")
        self.discord.requests.clear()
        self.gemini.requests.clear()
        for path in ("/recruit/", "/two/"):   # 文章は同じで、改行が増えただけ
            self.web.pages[path] = self.LONG_A.replace("</p><p>募集職種1", "</p>\n<p>募集職種1")
        self.go("--skip-new")
        msgs = self.changed_msgs()
        self.assertTrue(msgs)
        self.assertEqual(self.gemini.requests, [])                  # AIは呼ばない
        self.assertTrue(all(m["channel"] == CH_IRR and "判定: 変更なし" in m["content"] and m["files"] for m in msgs))

    def test_format_only_judgement_works_without_api_key(self):
        self.env = {"DISCORD_BOT_TOKEN": "TOK"}
        self.go("--skip-new")
        self.discord.requests.clear()
        self.web.pages["/recruit/"] = self.LONG_A.replace("</p><p>募集職種1", "</p>\n<p>募集職種1")
        self.go("--skip-new")
        self.assertTrue([m for m in self.changed_msgs() if "判定: 変更なし" in m["content"]])

    def test_summary_and_file_sent_once_per_diff(self):
        self.change(self.LONG_ADD)
        self.go("--skip-new")
        msgs = self.changed_msgs()
        self.assertTrue(msgs)
        self.assertEqual(len(self.gemini.requests), 2)                       # 差分2件 → 2回だけ(チャンネル数に関係しない)
        for m in msgs:
            self.assertIn("AI要約", m["content"])
            self.assertIn("判定: 判断できない", m["content"])
            self.assertEqual(len(m["files"]), 1)
            name, data = m["files"][0]
            self.assertRegex(name, r"^diff_\d{8}_\d{6}_株式会社CloverWorks\.txt$")
            self.assertIn("追加された募集職種その0", data.decode())
        req = self.gemini.requests[0]
        self.assertEqual({k.lower(): v for k, v in req["headers"].items()}.get("x-goog-api-key"), "SECRET-KEY-123")   # キーはヘッダーで、URLには入れない
        self.assertNotIn("SECRET", req["path"])
        self.assertIn("追加された募集職種その0", req["json"]["contents"][0]["parts"][0]["text"])
        self.assertNotIn("SECRET-KEY-123", str(msgs))                          # 通知にキーが出ない

    def test_limit_failure_and_missing_key_still_send_diff(self):
        self.set_ai(max_per_run=1)
        self.change(self.LONG_ADD)
        self.go("--skip-new")
        msgs = self.changed_msgs()
        self.assertEqual(len(self.gemini.requests), 1)
        self.assertTrue(any("要約上限(1件)" in m["content"] for m in msgs))
        self.assertTrue(all(m["files"] for m in msgs))                          # 要約がなくても差分ファイルは付く
        # 429: 以降は呼ばない
        self.set_ai(max_per_run=20)
        self.change(self.LONG_ADD + "<p>もう1つ</p>")
        self.gemini.replies = [429]
        self.go("--skip-new")
        self.assertEqual(len(self.gemini.requests), 1)
        self.assertTrue(any("429" in m["content"] for m in self.changed_msgs()))
        # キーなし
        self.env.pop("GEMINI_API_KEY")
        self.change(self.LONG_ADD + "<p>さらに</p>")
        self.go("--skip-new")
        self.assertEqual(self.gemini.requests, [])
        self.assertTrue(any("GEMINI_API_KEY" in m["content"] for m in self.changed_msgs()))

    def test_short_diff_is_summarized_too_and_errors_not_summarized(self):
        self.change("<p>追加</p>")
        self.go("--skip-new")
        self.assertTrue(self.gemini.requests)
        msgs = self.changed_msgs()
        self.assertTrue(all("AI要約" in m["content"] for m in msgs))
        errs = self.discord.messages(CH_ERR)
        self.assertTrue(errs)
        self.assertTrue(all(not m["files"] and "AI要約" not in m["content"] for m in errs))

