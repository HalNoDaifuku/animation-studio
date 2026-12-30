# アニメ会社データベース監視(新しい仕組み)セットアップ

会社ごとのYAML(`db/companies/*.yaml`)と共通設定(`common.yaml`)から、
**サイト監視(urlwatch)** と **SNS監視(RSSHub)** を動かし、結果を **Discord Bot** で **職種ごとのチャンネル**へ送ります。
いまの定期監視(`.urlwatch/urls.yaml` など)とは別のファイル・別のキャッシュで動くので、**今の監視は壊れません**。

## ファイル構成

| パス | 役割 |
|---|---|
| `config/common.yaml` | 職種・SNSフィルター・Web誤検知対策の共通設定 |
| `db/companies/*.yaml` | アニメ会社ごとの設定(アニメ会社だけを置く) |
| `db/portals/*.yaml` | アニメ会社ではない就活・求人サイト、SNSだけの窓口などの設定(同じ形式) |
| `scripts/verify_files.py` | 展開したファイルが、渡したZIPと一致するかの照合(`docs/FILES.sha256` と比較) |
| `config/discord.yaml` | 職種 → Discordチャンネルの対応(最初は全部 null) |
| `scripts/check_companies.py` | ① 設定ファイルのエラーチェック |
| `scripts/rsshub_notify.py` | ② 会社ファイル → RSSHub URL → 新着を Discord へ |
| `scripts/urlwatch_notify.py` | ③ 会社ファイル → urlwatch 実行 → 差分を Discord へ |
| `scripts/discord_setup_channels.py` | 職種ごとのチャンネルを Bot で自動作成 |
| `tests/` | 偽のDiscord/RSSHub/Webサーバーを使った自動テスト |
| `.github/workflows/watch-test.yml` | 手動実行のテスト用ワークフロー |

## 1. Discord Bot を作る

1. https://discord.com/developers/applications → New Application → 左の **Bot** でトークンを発行(**Reset Token**)。
2. 特権インテントは**不要**(送信だけなので Message Content 等はオフのまま)。
3. **OAuth2 → URL Generator**: scope は `bot`、権限は **View Channels / Send Messages / Manage Channels**(チャンネル自動作成を使うときだけ)。
   チャンネルを自分で作る場合は Manage Channels は不要。生成したURLでサーバーに招待。
4. トークンは**絶対にファイルへ書かない**。GitHub の Settings → Secrets に `DISCORD_BOT_TOKEN` として登録(ローカルでは環境変数)。

## 2. チャンネルを用意する

- 自動: `DISCORD_BOT_TOKEN=… DISCORD_GUILD_ID=<サーバーID> python scripts/discord_setup_channels.py`(計画だけ表示) → 良ければ `--apply`。
  出力された YAML を `config/discord.yaml` に貼る。会社ファイルで使われている職種 + 未分類 + 監視エラーのチャンネルを作ります。
- 手動: 開発者モードをオン → チャンネルを右クリック →「チャンネルIDをコピー」→ `config/discord.yaml` に `"…"` で囲んで書く。

### アニメ会社以外(就活サイト・求人ポータル・SNSだけの窓口など)
`db/companies/` には**アニメ会社だけ**を置きます。アニメ会社ではないもの(就活・求人サイト、就活情報のSNSアカウントだけの窓口など)は、**`db/portals/`** に同じ形式のYAMLで置きます(例: `db/portals/tukujob.yaml`)。
- サイトだけでも、SNSだけでも構いません。サイトだけなら `sns.accounts` は全部 null、SNSだけなら `monitors` を書かない(または空)にします。
- `db/portals/` のファイルは、所在地(`location`)を省略できます。
- `type` は省略すると `portal` になります(`common.yaml` の `company_types` に足せば、別の種別も使えます)。
- 送り先は、**アニメ会社と同じ**です(`common.yaml` の `company_types.portal.route_like_studio: true`)。通知の本文に職種の語があればその職種のチャンネルへ、なければ fallback へ送ります。portal 用のチャンネルは使いません(`false` にすると、職種では分けず `channels.types.portal` へ送る従来の動きに戻ります)。
- フォルダと type が食い違うと(db/companies/ に portal、db/portals/ に studio)、設定チェックがエラーにします。

### 送り先のルール
1. 通知の本文(SNSの投稿、サイトの差分で**増えた行(+)と消えた行(-)の両方**)に職種のキーワードがあれば、**その職種のチャンネルだけ**に送る(職種の除外語を含む場合はその職種を外す)。複数の職種があれば、その職種ぶんだけ送る。
   - 「アニメーター募集」「作画スタッフ募集」のように、原画・動画の工程を指定しない作画の募集は、職種 `animator_general`(作画(工程指定なし))に送ります(3DCGの `cg_3d` と同じ考え方)。専用のチャンネルは `config/discord.yaml` の `channels.roles.animator_general` に設定済みです(未設定の間は、種別のチャンネル → fallback へ届きます)。3Dアニメーターは作画ではないので、`cg_animator` に送ります。
2. 職種の候補は、監視URLの `roles`(空なら `common.yaml` の全職種)。会社の `roles` は、その会社だけ除外語を調整したいときの上書き。
3. 本文から職種が分からない通知や、職種にチャンネルが無い通知は、会社の `type` のチャンネル → `fallback`。全職種には送らない。同じチャンネルには1回だけ送る。
4. サイト監視のエラー・RSSHub取得エラー・urlwatch実行失敗は `errors`(未設定なら fallback / 職種のチャンネル)。

> 撮影の募集ページのように、職種専用のページは、監視URLに `roles: [compositing]` のように書くと、本文から職種が分からなくてもその職種へ送れます。
> 就活サイトなど(portal)も、アニメ会社と同じように職種で分けて送ります(`route_like_studio`)。

## 3. 使い方(ローカル)

```bash
pip install -r requirements.txt
python scripts/check_companies.py                 # エラーチェック(--strict で警告もNG、--json も可)
python -m unittest discover -s tests              # 自動テスト

# RSSHub
export RSSHUB_BASE_URL=https://あなたのRSSHub   RSSHUB_ACCESS_KEY=…(使うなら)
python scripts/rsshub_notify.py --list            # 作られるURLを確認(アクセスキーは伏せる)
python scripts/rsshub_notify.py --dry-run         # 送信内容を表示(送信も既読保存もしない)
python scripts/rsshub_notify.py                   # 本番。初回は通知せず既読にするだけ

# urlwatch
python scripts/urlwatch_notify.py --generate-only # build/urls.yaml を作るだけ
python scripts/urlwatch_notify.py --dry-run       # キャッシュのコピーで実行し、送信内容を表示
python scripts/urlwatch_notify.py --skip-new --wayback
```

## 4. GitHub Actions で試す

Secrets に `DISCORD_BOT_TOKEN`、`YOUTUBE_API_KEY`、(RSSHubを使うなら)`RSSHUB_BASE_URL` と `RSSHUB_ACCESS_KEY` を登録 →
Actions → **watch-test** → Run workflow。最初は `job=check` と `dry_run=true` から。
状態(`.urlwatch/cache-companies.db`、`.rsshub-state/state.json`)は Actions のキャッシュに保存されます。

`.gitignore` に追加を推奨: `build/` `.rsshub-state/` `.urlwatch/cache-companies.db`

## 4.5 定期実行(本番)

`.github/workflows/watch.yml` を、cron-job.org から3時間おき(2026-12〜。以前は1時間おき)に起動して、RSSHub → urlwatch の順で実行します(`watch-test` と状態を共有)。
- GitHub の定期実行は数分〜十数分遅れることがあります。
- 公開リポジトリは無料です。非公開リポジトリの場合も、3時間おきなら月約240分で、無料枠(月2000分)に収まります。
- 公開リポジトリは、60日間リポジトリに動きがないと定期実行が止まります(Actionsの画面で再開できます)。

## 5. 動作確認の範囲(正直なところ)

- **確認済み**: 偽サーバーによる自動テスト(Discordの429再試行・2000文字制限・User-Agent・Bot認証ヘッダー、ルーティング、RSSHub URL生成と既読管理、本物の urlwatch 2.29 の実行→差分→送信、設定の誤りの検出)。
- **未確認**(開発環境から外部サイトへ接続できないため): 本物の Discord への送信、本物の RSSHub・X のルート(`/twitter/user/…`、`/twitter/keyword/…`、`filter`/`filterout`)の挙動、検索クエリで `(A -"B")` の括弧が効くか、500字前後のクエリ上限。
  実際のRSSHubでは、まず `--list` のURLをブラウザで開いて確かめてください。ルートが違えば `common.yaml` の `sns.platforms` だけ直せば済みます。

## 取得エラーの再試行と、同じエラーの通知間隔

- SNS(RSSHub)とサイト(urlwatch)のどちらも、取得に失敗したものは「全部の確認が終わってから」待って、取り直します(すぐには取り直しません)。
  回数と待ち時間は `common.yaml` の `sns.fetch`(`retry_rounds` / `retry_wait_seconds`)と `web.retry`(`rounds` / `wait_seconds`)で変えられます。
- 取り直しても失敗したものだけを errors チャンネルへ通知し、エラーは省略せず、実行のたびにすべて通知します(`error_renotify_hours` が0のため。時間数を入れると、同じエラーをその時間は繰り返さなくなります)。
  記録は `.rsshub-state/state.json` と `.urlwatch/error-state.json` に入り、GitHub Actions のキャッシュで引き継ぎます。
- 接続タイムアウトが同じサイトで続く場合は、そのサイトが GitHub Actions のIP(海外・クラウド)からの接続を落としている可能性があります。
  再試行では直らないので、そのURLは `enabled: false` にして手動確認にするか、別の取得手段を検討してください。

- bot対策の確認ページ("One moment, please..." など)が返ってきたときは、変更とは扱わず「エラー」にして、全部の確認が終わってから取り直します(`common.yaml` の `web.bot_challenge`)。
  保存済みの内容は更新されないので、確認ページに変わった・元に戻った、という2回の誤検知も出ません。
- タイムアウト・再試行回数など通信の設定は、`common.yaml` の `network`(Discord・Wayback・urlwatch の実行上限)、`sns.fetch`、`web.retry` にまとめてあります。
- 前回から続けて失敗している(エラーを通知済みの)ジョブは、毎回取り直しません(待ち時間が無駄に延びるため)。直れば、次の回の最初の取得で通常どおり取れます。
- 報告に載らなかったジョブ(変更なし)は、件数だけを表示します。1件ずつ今のURLの状態を調べたいときは `python scripts/urlwatch_notify.py --explain-unreported` を使います(通信が増えるため、既定ではやりません)。

## X 以外のSNS(YouTube / Instagram / Bluesky)

- 会社ファイルの `sns.accounts` に `handle` を書いて `monitor: true` にすると、X と同じ仕組み(RSSHub)で監視されます。
  Bluesky は `bsky/posts/{handle}`(例: `someone.bsky.social`)です。
- YouTube は `@ID` を `handle` に書きます(@は不要)。`@ID` が分からないチャンネルは、チャンネルID(`UC` で始まる24文字)をそのまま `handle` に書けば、専用のルートで取得します。
- Instagram は、RSSHub 側の設定(ログイン情報など)が無いと取得できないことがあります。
  取得できない場合は errors チャンネルに出ます(エラーは毎回通知されます)。使えないときは `monitor: false` に戻してください。
- 通知の絞り込み(募集/応募/採用…)は X と同じです。

## 実行のしかた(定期実行について)

- `watch.yml` に `schedule`(GitHub の定期実行)は付けていません。cron-job.org などから、3時間おきに workflow_dispatch(GitHub API)で起動してください。
- 1回の実行の上限は55分です(`timeout-minutes: 55`)。3時間おきに起動しても、前の実行が終わるまで次は待つので、重なりません。
- 公開から30日より前の投稿は通知せず既読にします(`common.yaml` の `sns.fetch.max_age_days`、0で無効)。YouTube のように古い動画が一覧に出るフィードで、過去分が届くのを防ぎます。
- 実行が長くなりすぎないよう、SNS の再試行は「最初の取得に10分以上かかったとき」と「前回から続けて失敗しているフィード」では行いません(`common.yaml` の `sns.fetch.retry_time_budget_seconds`)。

## Actions のログ

ログには、何を確認して何を通知したかが分かる内容を出します。
- SNS: フィードごとの取得件数、通知した投稿(会社・アカウント・送り先の職種・公開日時・URL・本文の冒頭)、除外した古い投稿、取得エラー。
- サイト: 変更のあったページ(送り先の職種・URL・増えた行の冒頭)、エラー、変更のなかったページ名の一覧。
- 出さないもの: Discord の Bot トークン、RSSHub のURL・アクセスキー(フィードはキー名だけを出します)、Discord のチャンネルID(職種名、または末尾4桁だけ)。
- 外部ページの本文に含まれる `::` は、GitHub Actions のコマンドと解釈されないよう `: :` に変えて出します。

## YouTube は YouTube Data API で直接読む

RSSHub 経由だと YouTube の取得が遅くタイムアウトし、公式フィード(videos.xml)は GitHub Actions からだと 404 になったため、`common.yaml` の `sns.platforms.youtube.direct: youtube_api` で YouTube Data API(公式)を直接使います。
- GitHub の Secrets に **`YOUTUBE_API_KEY`**(Vercel に入れたものと同じキーでよい)を登録してください。未登録だと、YouTube は「YOUTUBE_API_KEY が未設定です」というエラーになります。
- 採用ワード・除外語での絞り込みは、これまでと同じ語をこちらで使います。
- `@ID` のチャンネルは、`channels.list(forHandle)` で一度だけチャンネルIDにして状態ファイルに控えます。1フィードあたり1〜2ユニットで、1日の無料枠(10,000)に対して十分小さい量です。
- エラーは HTTP 番号で出ます(403 はキーの制限・割当)。動画が1本もないチャンネルは 404 になるため、エラーにせず「新着なし」として扱います。キーはログに出しません。
- ログの `[取得]` の行に、YouTube のチャンネル名と会社名を並べて出します(`チャンネル名「…」(会社: …)`)。違う会社のチャンネルを登録していないか、見比べて確かめられます。動画が1本もないチャンネルは、名前が出ません。
- 待ち時間は `sns.fetch.youtube.timeout_seconds`。`direct` の行を消すと RSSHub 経由に戻ります。

## Instagram

RSSHub 経由の Instagram は bot 判定で 503 になりやすく、取得用のアカウントも制限される危険があるため、`common.yaml` の `sns.platforms.instagram.enabled: false` で全社まとめて止めています。再開するときは `true` にしてください(会社ごとの `monitor` 設定はそのまま残してあります)。

## 別の職種の言い方を無視する(ignore_words)

`config/common.yaml` の職種に `ignore_words` を書くと、その職種の判定のときだけ、本文からその語を消してから `keywords` を探します。例: エフェクト作画のキーワード「エフェクト」が、「3DCGエフェクトアーティスト」や、撮影の説明文の「エフェクトや動きを加える」に一致して、エフェクト作画のチャンネルに届いていたため、これらを `ignore_words` に入れました。

- 除外語(`exclude_words`)は、その語が本文にあればその職種に送りません。`ignore_words` は、その語だけを無視するので、同じ本文に「エフェクトアニメーター募集」のような本物の募集があれば、エフェクト作画にも送ります。
- 検索(SNSの取得)には使いません。取りこぼさないよう、取得は `keywords` のままです。
- 自分のキーワードを含む語にしてください(含まない語は効果がなく、検査で警告になります)。
- サイト監視では、AIの「職種:」(`summary.route_by_ai`)があれば、そちらが優先です。`ignore_words` は、AIが使えないとき・SNSのときのキーワード判定に効きます。AIにも手がかりとして伝わります。

## サイト監視の変更を AI(Gemini)で要約する

サイト監視(urlwatch)の「変更検知」は、差分(diff)のままだと読みづらいので、Gemini で要約して送ります。

- **送るもの**: 要約(4行。3行目が「職種: 原画、動画」(職種リストの名前。なければ「職種: なし」)で、最後の行が「判定: 募集開始・追加 / 募集終了 / 条件・内容の変更 / 採用と無関係 / 変更なし / 判断できない」)と、元の差分のファイル `diff_年月日_時分秒_会社名.txt`(日本時間。例: `diff_20261122_192830_CloverWorks.txt`)。
- **対象**: サイト監視の変更だけ。エラー通知と、SNS(X / YouTube)は要約しません。エラーは今までどおり、そのままエラー用チャンネルへ送ります。
- **送り先**: AIが3行目に書いた「職種:」で決まります(`summary.route_by_ai: true`。2026-12〜)。職種リストは `common.yaml` の `job_roles`(名前・キーワード・除外語)から自動で作ってAIに渡すので、別に書く必要はありません。
  - AIの職種があれば、キーワード(差分に含まれる職種の単語)による判定より優先します。リストにない名前は無視します。
  - 「職種: なし」のときは、職種専用でないページは種別のチャンネル → fallback(未分類)へ送ります。職種専用のページ(監視URLに `roles` あり)は、AIの選択肢をその職種に絞り、「なし」ならその職種の全部へ送ります。
  - AIが使えないとき(キーなし・上限・失敗)、職種の行がないとき、書かれた名前がどれもリストにないときは、今までどおりキーワードで決めます(ログに `[職種判定]` と出ます)。
  - AIの判定が「採用と無関係」「変更なし」のときは、職種より先に、関係ない通知用のチャンネルへ送ります。
  - 誤判定は、`examples` に正しい例を足すと直ります。`route_by_ai: false` にすると、従来のキーワードだけに戻ります(AIは職種の行を書き、通知には出ますが、送り先には使いません)。
- **準備**:
  1. [Google AI Studio](https://aistudio.google.com/) で API キーを作ります。
  2. GitHub の Settings → Secrets and variables → Actions → New repository secret で、`GEMINI_API_KEY` として登録します。
- **設定**(`config/ai.yaml`。プロンプト=AIへの指示と見本もここ): `enabled`(false で今までどおりの差分表示に戻る)、`model`、`max_per_run`(1回の実行での上限。既定40件)、`route_by_ai`(AIの職種で送り先を決めるか)、`instructions`(指示)、`examples`(見本)など。エラー以外の変更は、長さに関係なく全部要約します。
- **要約しないとき**: キーがない、上限に達した、無料枠の上限(429)、AIのエラー、のどれでも、通知は止めずに、要約なしで差分のファイルだけを送ります。理由は通知とログに書きます。
- **注意**: 無料枠の上限は変わりやすく、公開されていません。上限は AI Studio のレート制限ページで、自分のプロジェクトのものを確認してください。モデル名も入れ替わるので、使えなくなったら公式のモデル一覧で `model` を変えます。要約は誤ることがあるので、重要なものは添付の差分を確認してください。
- **ログ**: `[要約]` の行で、要約した件数・要約なしの理由・失敗を確認できます。APIキーは出しません。

## RSSHub を2つ以上使う

X の取得は、1つの RSSHub だと要求の制限(タイムアウト)に当たりやすいので、RSSHub を複数用意して使い分けられます。

- **登録**: GitHub の Secrets に、2つ目の `RSSHUB_BASE_URL_2` と(必要なら)`RSSHUB_ACCESS_KEY_2` を足します。アクセスキーを省略すると、1つ目と同じキーを使います。`_3` 〜 `_5` も同じ形で足せます。登録しなければ、今までどおり1つだけです。
- **失敗が続いたら切り替える**: 1つ目を使い、連続3回(`sns.fetch.switch_after_failures`)失敗したら2つ目へ、2つ目でも失敗が続いたら1つ目へ、と切り替えます。次回の実行は、前回最後に使ったものとは別のものから始めます。
- **失敗したら取り直す**: エラー(タイムアウト・HTTPエラー)になったら、すぐに残りの RSSHub で取り直します。どれか1つで取れれば、エラーにはなりません。全部で失敗したときだけ、「RSSHub 1つ目: …/ RSSHub 2つ目: …」の形でエラー通知します。
- **ログ**: 切り替えて取れたときは `[切替]`、最後に `[RSSHub]` の行で、インスタンスごとの要求数・失敗数・切り替えて成功した数が分かります。URLとアクセスキーは出しません。
- **要求の制限の検知**(`sns.fetch.rate_limit`)は、すべての RSSHub がタイムアウトしたときだけ「制限の疑い」とします。

## 就活に関係ない通知を、別のチャンネルに送る(AI判定)

- **SNS**: 投稿ごとに Gemini が「就活(採用・応募)に関係あるか」だけを判定します(要約はしません)。「関係なし」は、`config/discord.yaml` の `channels.irrelevant.sns` のチャンネルに、投稿の本文をそのまま送り、続けて別のメッセージで「🤖 AI判定: 就活に関係なし / 理由: …」を送ります(投稿を手動で転送するとき、余計なものが付かないため)。
- **サイト監視**: 別の判定はせず、AI要約の最後の行「判定: 採用と無関係」「判定: 変更なし」を使います(`config/ai.yaml` の `summary.irrelevant_judgements`)。該当するものは `channels.irrelevant.web` に送ります(要約と差分ファイルつき)。
  - 「変更なし」は、改行・空白・並び順など表記だけが変わった場合です。改行・空白だけの違いは、AIに聞かず(APIキーも上限も使わず)この判定にします。
- チャンネルを作って、`config/discord.yaml` に次を足してください(IDは `"…"` で囲む)。未設定なら、AI判定は行わず、今までどおり送ります。

  ```yaml
      irrelevant:
        sns: "チャンネルID"
        web: "チャンネルID"
  ```
- 判定できなかったとき(キー未設定・上限・失敗・読めない応答)は、「関係あり」として今までどおりの送り先に送ります(通知を隠しません)。
- **就活ポータル(`db/portals/`)のSNS**: 単語での絞り込み(含める語・弾く語)をせず、リポスト以外の全投稿をそのままAIに渡して判定します。この動作は `config/common.yaml` の `sns.no_word_filter_types`(既定 `[portal]`)で決まります。アニメ会社(studio)は、従来どおり単語で絞ってからAIが判定します。ポータルのサイト監視と送り先は、アニメ会社と同じです(職種の語があれば職種のチャンネル、なければ fallback。AIの要約と判定も同じ)。
- **リツイート**: `sns.exclude_retweets: false`(既定)なので、リツイートも取得して、ふつうの投稿と同じように判定します(単語の絞り込みはポータル以外、職種の判定、AIの関連判定)。除きたいときは `true` にします。検索系のクエリの `-filter:retweets` は別の設定です。
- **職種もAIが選びます**(`relevance.route_by_ai: true`。2026-12〜。サイト監視の `summary.route_by_ai` と同じ考え方です)。関連判定と同じ1回の呼び出しで、3行目の「職種: 原画、動画」(`common.yaml` の `job_roles` の名前。なければ「職種: なし」)も書かせます。
  - 関係ありの投稿は、AIの職種があれば、キーワードによる判定より優先して、その職種のチャンネルへ送ります。リストにない名前は無視します。
  - 「職種: なし」のときは、種別のチャンネル → fallback(未分類)へ送ります。AIが使えない・職種の行がない・名前がリストにないときは、今までどおりキーワードで決めます(ログに `[職種判定]` と出ます)。
  - 関係なしは、今までどおり `irrelevant.sns` へ。関係なしのチャンネルを設定していなくても、職種の判定だけを行えます。
  - `false` にすると、従来のキーワードだけに戻ります。
- **Wayback Machine への保存**(`--wayback`): AIが「採用と無関係」「変更なし」(`summary.irrelevant_judgements`)と判定した変更は、保存しません(通知にも Wayback の行は出ません。ログに `[Wayback] …保存しません` と出ます)。保存は要約のあとに行います。AIが使えない・判定できない・それ以外の判定のときは、今までどおり保存します。
- 設定と指示・見本は `config/ai.yaml` の `relevance`(SNS)と `summary`(サイト)です。1回の実行の上限は `relevance.max_per_run`(既定120件)。誤判定は、`examples` に足すと直ります。
- ログには `[関連判定]` の行が出ます(関係なしの投稿、判定できなかった理由、件数のまとめ)。

## 通常の取得で断られるサイトを、ブラウザで取得する

- urlwatch の通常の取得(requests)が、403・「bot対策の確認ページ」で断られるサイトは、会社ファイルの monitor に次を書くと、ブラウザ(Playwright の Chromium)で開いた後のHTMLを使います。

  ```yaml
      fetch:
        mode: browser        # 省略できる設定: timeout / retries / sleep / wait_selector
  ```
- 実在のブラウザと同じ User-Agent・日本語・日本時間で開き、確認ページが出たら数秒待って読み直します(`scripts/fetch_browser.py`)。
- ブラウザ本体は、`mode: browser` の monitor が1つでもあるときだけ、Actions が自動で入れます(1〜2分かかります)。
- **効かないもの**: サイトがGitHub(クラウド)のIPからの接続を断っている場合(接続タイムアウト)は、ブラウザにしても直りません。
- 通常の取得に戻すときは、`fetch:` の3行を消してください。ページの中身(HTML)の形が変わるので、戻す前後で1回だけ変更の通知が出ることがあります(`baseline` で防げます)。

## RSSHub(Vercel の無料枠)を守る: 同じアカウントは約2時間あけて取得する

- Vercel の Hobby は、Active CPU が月4時間までで、超えると約30日止まります。SNSの各アカウントは、前回の取得から `sns.fetch.min_interval_minutes` 分がたつまで、取得しません(取得は、前回から長いものから順に)。実行を3時間おきにしたので、既定は0(毎回取得=約3時間おき)です。1時間おきに戻すときは120にしてください。
- サイト監視(urlwatch)は、この設定に関係なく、実行のたびに(3時間ごとに)確認します。
- 会社ごとに変えるときは、会社ファイルの `sns:` に `min_interval_minutes: 180` のように書きます(応募の少ない会社は長く、すぐ知りたい会社は短く)。0なら、毎回取得します。
- 実行の時刻が少しずれても飛ばされないように、`min_interval_grace_minutes`(既定10分)を引いて比べます。
- ログに `[間隔] …がたっていない○件は、今回は取得しません` と出ます。
- 投稿を知るのが、最大で約2時間遅れます。Vercel の Usage で Active CPU に余裕があれば、60に下げられます。

## 同じ内容を行き来するページの通知を省く(戻りの抑制)

- サイトによっては、リクエストごとに違う版(古いキャッシュなど)を返し、同じ2つの内容を数時間おきに行き来します(例: 白組の採用ページ)。
- 各監視URLについて、直近4種類の内容(のハッシュ)を覚えておき、**そのどれかに戻っただけの変更は通知しません**(`web.revert_suppression.history`、既定4。0で無効)。
- はじめて見る内容への変更は、これまでどおり通知します。A→B の最初の変化は通知され、そのあとの B→A、A→B は通知されません。
- ただし、**離れる状態が12時間以上続いていたなら、戻りも通知します**(`web.revert_suppression.stable_hours`、既定12)。数日続いた募集が終わって前の内容に戻ったときは、ふつうの変更として通知されます。0にすると、戻りを必ず通知します。
- 行き来が12時間以上同じ状態で止まったあとの切り替えは、通知されます(1回だけ)。
- 通知しないのは、短い状態(12時間未満)からの戻りだけです。
- ログに `[戻りのため通知しない] 名前: …` / `[戻りを通知] 名前: …` と出ます。記録は `.urlwatch/error-state.json` の `contents` に入ります。
- 機能を入れた直後は記録が空なので、最初の1回は記録だけ行います。

## サイト監視のエラーは、続けて失敗してから通知する(既定は1回)

- 同じ監視URLが、**実行を続けて** `web.error_min_failures` 回失敗したときに、はじめてエラーを通知します。実行を3時間おきにしたので、既定は1(失敗した実行ですぐ通知)です。1時間おきのときは3(約3時間)でした。2にすると約6時間です。その後は、失敗が続く限り毎回通知します。
- GitHub の実行環境のネットワークが一時的に悪いとき、何十件もの接続タイムアウトが通知されるのを防ぐためです(2026-11-15 に55件出ました)。
- 1回の実行の中の再試行(`web.retry`)は、回数に数えません。1回成功すると、回数は0に戻ります。
- ログには `[エラー保留] 名前: 実行を続けて○回目の失敗です(3回続いたら通知します)` と出ます。
- すぐ通知したいときは、`error_min_failures: 1` にしてください(従来どおり)。
- 404 や 403 のように、永続的なエラーも、最初の3回は保留されます(最大で約3時間遅れます)。
