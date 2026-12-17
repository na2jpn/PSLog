# PSLog 1.28 r1 検証記録 — 2026-12-17

ベース：PSLog_1.27_CANONICAL_SOURCE_r15.zip（全収録ファイルを旧マニフェストと照合）。
Python 3.12.16、PySide6 6.8.3、Linux、offscreen。windows.ps1 と同じ tools/run_tests.py で全1308件の判定がOK（54.240秒）。一括実行では判定後のプロセス終了時にSIGSEGV（-11）が発生。全テストを25グループに分けて実行し、合計1308件の成功と全グループの正常終了を確認。Python 420ファイルの構文解析に成功。

- NYP：同一局の144 FM、144 SSB、430 FM、翌日144 FM 2件は、NYP 1局・100周年4交信。開始・終了分、日付、送受信名とRST、符号付きFT8、CW、DV、RTTY、バンド別判定を確認。
- コンテストタブでREC後の表示を確認。確認一覧で選択と名前を変更し、提出用テキストと申告用集計の双方に反映し、元ログが変わらないことを確認。
- eQSL：/1と基本コールの候補限定、別アカウントの受信ファイル拒否、手動確認、返信元の分離、混在送信の拒否、送信成功後のeQSL.Rと元アカウントでのArchive照合をテスト。送信・照合は模擬応答。
- 総務省DB：同一住所の3免許、和暦、期限不明、期限切れの表示と一括処理の選択を模擬応答で確認。
- ADIF：GLを前置し重複を防止。検索結果からの出力：7行中チェックした6行だけが出力対象になることを確認。
- Windowsのビルド・署名、実アカウントでの操作、JARLへの提出は対象外。windows.ps1 は1.27 r15と同一。

## 参照資料
- [第80回QSOパーティ](https://www.jarl.org/Japanese/1_Tanoshimo/1-1_Contest/qso_party_rules.html)
- [電子ログの形式](https://www.jarl.org/Japanese/1_Tanoshimo/1-1_Contest/logformat.html)
- [100周年記念アクティビティコンテスト](https://www.jarl.org/Japanese/1_Tanoshimo/1-1_Contest/activity.html)
- [同Q&A](https://www.jarl.org/Japanese/1_Tanoshimo/1-1_Contest/activity_qanda.html)
