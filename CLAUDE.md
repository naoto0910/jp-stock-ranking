# jp-stock-ranking

日本株（東証プライム・スタンダード・グロース）を指標ごとの配点で100点満点に点数化するランキング。「長期」（プライム・スタンダードで利回り2%以上）と「短期」（全銘柄）の2つ。ユーザーは日本語（関西弁）で話す個人投資家。返答は日本語で、専門用語を避けて分かりやすく。

## 仕組み
- 計算は **GitHub Actions**（`.github/workflows/daily.yml`）が平日 5:47 JST に実行し（GitHub側で1〜2時間遅れることがある）、`docs/data/latest.json` を更新して commit・push する（Claudeのトークンは使わない）。
- 表示は **Artifact**（`config.json` の artifact_slug / artifact_url）。ファイルは `index.html`（= `docs/index.html`）と `data/latest.json`（= `docs/data/latest.json`）の2つ。
- Artifact への反映だけを、専用セッション（`config.json` の worker_session_id）が毎朝 8:20 JST の定期実行（publish_trigger_id）で行う。

## 毎朝の反映（「反映して」も同じ）
できるだけ短く済ませる（トークン節約）。ファイルの中身は読まない。
1. `git pull -q`
2. `python3 -c "import json;print(json.load(open('docs/data/latest.json'))['updated_at'])"` が今日（日本時間）の日付か確認。
   - 違えば `gh api "repos/naoto0910/jp-stock-ranking/actions/runs?per_page=1" --jq '.workflow_runs[0]|.status+" "+(.conclusion//"")'` で状況を見る。今日の実行が「まだ始まっていない」か「実行中」なら、終わるまで待って（Monitor の until ループで5分おきに確認、最大90分）もう一度 1 から。失敗した場合や90分待っても終わらない場合は反映せず、その旨を一言で報告して終了。
   - 土日祝で更新が無い日は何もしない。
3. `list_files`（slug は config.json）→ `get_artifact` で version と read を確認 → `publish_files` で `index.html` と `data/latest.json` を同じ slug に公開（base_version = その version、read が owner 以外なら shared_live に同じ値）。
4. 「反映しました（株価 YYYY-MM-DD 時点）」と一言だけ返す。commit は不要。

## よくある依頼
- 配点・判定の境目・長期ランキングの対象（利回り2%以上）を変える → `config.yaml`。画面上でも配点は変えられる（その人のブラウザだけ）。
- 指標の点のつけ方 → `src/score.py`、指標の計算 → `src/indicators.py`、データ取得 → `src/fetch.py`。
- 手元で試す: `python3 src/run.py --limit 50`。変えたら commit・push して、上の「毎朝の反映」の 3 を行う。

## 注意
- 接続先 `query1/query2.finance.yahoo.com`, `fc.yahoo.com`, `www.jpx.co.jp` が環境の許可リストに必要（Claude側で計算を動かすときだけ）。
- 財務データは `cache/fundamentals.json` に保存し、各銘柄7日ごとに取り直す。Yahooに弾かれやすいので workers は増やさない。
- 売買を勧める表現はしない。
