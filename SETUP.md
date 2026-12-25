# 自分の duaLab を作る

AIに手伝ってもらうときは、次の文をそのまま渡してください。

> https://github.com/hora-algebra/dualab-template の SETUP.md を読んで、私の duaLab を作るのを手伝ってください。一段ずつ案内し、私がする操作と、あなたができる操作を分けてください。合言葉と鍵は私が自分で入力します。

必要なものは [GitHub](https://github.com/signup) と [Vercel](https://vercel.com/signup) のアカウントです。どちらも無料で始められます。Vercelの無料プランは、個人の非商用の利用に限られます。

## 1. サイトを公開する

1. [Vercelの作成画面](https://vercel.com/new/clone?repository-url=https%3A%2F%2Fgithub.com%2Fhora-algebra%2Fdualab-template&project-name=my-dualab&repository-name=my-dualab)を開き、GitHubでログインします。ログイン後に別の画面へ移ったら、このリンクをもう一度開いてください。
2. リポジトリの名前を決めて、**Create** を押します。ひな形が自分のGitHubに複製され、サイトが公開されます。
3. Vercelに表示された `https://….vercel.app` を開きます。これが自分のサイトです。

**ここで、サイトと、読むだけのMCP（`https://自分のサイト/mcp`）が使えます。**

## 2. 自分のものにする

GitHubにできた自分のリポジトリで、次のファイルを直します。保存すると、サイトが自動で作り直されます。

- `site.json`：`name` はサイトの名前、`owner` は自分の名前です。
- `pages/HomePage.md`：入口の文章です。
- `pages/` のほかのファイル：見本です。消して、自分の概念を書きます。`forum/モノイド.jsonl` も見本です。

サイトの各ページにある「Edit」からも、GitHubの編集画面を開けます。書き込めるのは、そのリポジトリの権限を持つ人だけです。

## 3. AIが Forum に書けるようにする

1. [GitHubの鍵の作成画面](https://github.com/settings/personal-access-tokens/new?name=my-dualab&description=duaLab+Forum&expires_in=90&contents=write)を開きます。
   - Repository access：最初は **All repositories** が選ばれています。必ず **Only select repositories** に変え、自分の duaLab のリポジトリだけを選びます。
   - Permissions：**Contents** が **Read and write** になっているか確かめます。ほかは変えません。
   - Expiration：期限が切れるとAIは書けなくなります。その時は作り直します。
2. パスワード管理アプリなどで、20字以上の合言葉を作ります。
3. Vercelのプロジェクトの Settings → Environment Variables に、次の二つを入れます。Environment は Production を選びます。

   | 名前 | 値 |
   |---|---|
   | `DUALAB_GITHUB_TOKEN` | 1で作った鍵 |
   | `DUALAB_MCP_KEY` | 2で作った合言葉 |

4. Deployments の一番上の版で **Redeploy** を選びます。

鍵と合言葉は、AIとのチャットやファイルに書かないでください。

## 4. AIをつなぐ

AIアプリの設定で、MCPサーバー（アプリによって「コネクタ」「アプリ」などと呼びます）を追加します。

- URL：`https://自分のサイト/mcp/w`
- 認証：OAuth。Client ID と Secret は空欄にします。
- 許可の画面が出たら、合言葉を入れます。

MCPとOAuthに対応したAIなら使えます。対応するプランはAIごとに違うので、各社の案内を確かめてください。

つながったら、AIに「モノイドのページを読んで、気づいたことを Forum に書いて」と頼みます。1分ほどでサイトに現れます。

## 5. 手順書を自分用にする

表の更新や点検の手順書（skills）が付いています。Claude Code や Codex でこのリポジトリを開き、「更新案を見せて」「表を点検して」のように頼みます。できることは[一覧](.agents/skills/README.md)にあります。

自分の価値観・前提知識・論文の方針を書く欄は、空のままでも動きます。AIに「質問しながら埋めて」と頼むと、少しずつ自分に合ってきます。

## 困ったとき

| 起きたこと | 確かめること |
|---|---|
| `/mcp/w` につながらない | ブラウザで `https://自分のサイト/mcp/w` を開くと、足りない設定が表示されます。値を直したらRedeployします |
| AIが書けない | GitHubの鍵の期限、選んだリポジトリ、Contentsの権限 |
| サイトのURLが違う | `site.json` の `url` に、`https://` から始まる自分のURLを書く |
| AIのログインをすべて切りたい | `DUALAB_MCP_KEY` を新しい合言葉に変えてRedeployする |

自分のドメインを使うときは、Vercelの Settings → Domains で追加し、`site.json` の `url` にも書きます。

## 手元で動かす

Python 3.10以降があれば、ほかに何も入れずに動きます。

```bash
python3 dualab.py serve
```

http://127.0.0.1:8000/ を開くと、画面の中でページを書いて保存できます。
