# PSLog 1.29 r1 検証記録 — 2026-12-20

ベース：PSLog_1.28_CANONICAL_SOURCE_r1.zip。Python 3.12.16、PySide6 6.8.3、Linux、offscreen。

全1315件のテスト結果はOK（89.829秒）。 Python 422ファイルの構文検査を完了。

- 交信確認：左端の提出対象、複数ページの全解除・再選択、送受信番号、確認済みと未確認の区別。ALL JA0の既存回帰試験を含む。
- 国内QTH：GLの前置と保持、海外・詳細住所の除外、総務省DBの模擬応答。メニューの移動、ヘルプの区切りを確認。
- 富山：従来のPDFと第50回のExcel出力を確認。単帯51局で6シートを再読込し、先頭・最終交信、得点、合計数式と重複確認表を確認。
- 熊本：R1.0、R2.0を出力。R2.0の再読込で形式を確認。
- 愛媛：個人局38部門のTXTを生成。別表57番号、県内外、東京区番号、同一バンド重複、日数、ジュニアの年齢境界を検証。運用日数は有効交信があるJST日数として集計。
- Windows配布ZIPの模擬ビルドツリー試験を実施。Windows実機のビルド、署名、Excelでの印刷、主催者への送信は未実施。

## 参照資料

- [埼玉県支部コンテスト委員会](https://www.jarl.com/allst/)：第45回の公式規約は未確認。
- [富山県支部 第50回Excel原本](https://www.jarl.com/toyama/26ham/50OSOLOG.xlsx)：SHA-256 194ad735cbccb0934782c1e1bc29dce82738c2221e4922ba8e8948bf955672bc。記入用に印刷設定とセル書式を調整。
- [熊本県支部](https://www.jarl.com/kmtest/2027kiyaku.pdf)・[JARL電子ログ](https://www.jarl.org/Japanese/1_Tanoshimo/1-1_Contest/e-log.html)
- [愛媛県支部 第53回](https://newsletter.jarl.org/article/show/347)
