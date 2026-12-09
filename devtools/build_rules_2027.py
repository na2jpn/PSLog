"""Add published 2027 editions without replacing the 2025/2026 definitions.

Source URLs and exact fetched-byte hashes are in sources_2027.json. This script
uses only the reviewed dates/tables below; it does not project unpublished years.
Run from the repository root: python devtools/build_rules_2027.py
"""
from copy import deepcopy
from pathlib import Path
import hashlib
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from contest_rules import loads, dumps
from rule_pack import build

SOURCES = ROOT / 'docs/contest-research/sources'
RECEIPTS = json.loads((SOURCES.parent / 'sources_2027.json').read_text(encoding='utf-8'))


def edition(ident, source, name=None):
    r = loads((ROOT / f'config/rules/{ident}_2026.txt').read_text(encoding='utf-8-sig'))
    r = deepcopy(r)
    r['year'] = 2027
    r['url'] = RECEIPTS[source]['url']
    if name:
        r['name'] = name
        r['sort_name'] = name
        r['event']['submission']['contest'] = name
    return r


def window(r, index, start, end):
    r['event']['windows'][index].update(start=start, end=end)


def save(r, source, *, inside=None):
    raw = dumps(r)
    (ROOT / f"config/rules/{r['id']}_2027.txt").write_text(raw, encoding='utf-8')
    db = json.loads((ROOT / f"config/db/contest/{r['id']}_2026.json").read_text(encoding='utf-8'))
    db.update(year=2027, source=source, url=r['url'], checked='2026-12-10',
              sha256=hashlib.sha256((SOURCES / source).read_bytes()).hexdigest())
    if inside is not None:
        db['inside'] = inside
    (ROOT / f"config/db/contest/{r['id']}_2027.json").write_text(
        json.dumps(db, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    return r


def build_rules():
    rules = []
    r = edition('qso_party', 'qso_party_2027.html', '第80回QSOパーティ')
    window(r, 0, '2027-01-02 09:00', '2027-01-07 21:01')
    r['event']['submission']['instructions'] = (
        '2027年1月2日09:00～7日21:00 JST。交換はRS(T)＋運用者名。異なる20局以上との完全な交信で提出。'
        'JARL電子ログを https://contest.jarl.org/upload から提出、または nyp@jarl.org へテキストメール。'
        '締切は2027年1月31日。電子ステッカー希望時はEMAIL欄を記入。'
        '紙ログでシール希望時は返信用封筒を同封。')
    r['event']['rule_view']['submission_deadline'] = '2027年1月31日'
    rules.append(save(r, 'qso_party_2027.html'))

    r = edition('all_hyogo', 'all_hyogo_2027.pdf')
    window(r, 0, '2027-01-04 09:00', '2027-01-04 21:00')
    for c in r['event']['categories']:
        if c['id'].endswith('-QRP'):
            c.pop('required_mode_families', None)
        elif '-MS-' in c['id'] or '-MM-' in c['id']:
            c['required_mode_families'] = ['phone']
    r['event']['submission']['instructions'] = (
        '2027年1月4日09:00～21:00 JST。対象帯域が重ならない組合せで最大2部門。'
        '電信電話部門は電話のみ又は電信・電話の交信。QRP部門は5W以下で、CWのみも可。'
        'JARL電子ログを hyogo_hgtest@yahoo.co.jp へテキストメールで提出。'
        '2部門目はサマリーの基本コール直後に-2（例JX1XXX-2/3）。'
        '締切は2027年1月18日23:59。国外局との交信は1点・マルチなし。神戸市2701のみはマルチなし。')
    r['event']['rule_view']['submission_deadline'] = '2027年1月18日23:59 JST'
    rules.append(save(r, 'all_hyogo_2027.pdf'))

    r = edition('toyama_emergency', 'toyama_emergency_2027.pdf', '第50回富山県非常無線通信訓練コンテスト')
    window(r, 0, '2027-01-09 19:00', '2027-01-09 23:00')
    places = ('富山市 大山町 大沢野町 八尾町 婦中町 細入村 山田村 高岡市 福岡町 魚津市 氷見市 '
              '滑川市 黒部市 宇奈月町 砺波市 庄川町 小矢部市 福野町 福光町 城端町 井波町 '
              '井口村 利賀村 平村 上平村 新湊市 小杉町 大島町 大門町 下村 朝日町 入善町 上市町 立山町 舟橋村').split()
    assert len(places) == 35
    e = r['event']
    e['regional']['local_a'] = places
    e['regional']['declarations']['own_region'] = '自局集計所在地（県内は1978年当時の35市町村名、県外は都道府県名）'
    e['submission']['instructions'] = (
        '2027年1月9日19:00～23:00 JST。第50回記念大会の県内所在地・マルチは1978年当時の35市町村を使用。'
        '南砺市・射水市はカウントせず、該当する旧町村名を使用します。実際に交換した所在地と苗字は送受信番号欄、集計用所在地は地域欄へ入力。'
        '指定支部様式PDFで出力。単帯参加は参加帯に赤枠、他帯サマリーとログも添付。1バンド50局超は重複確認表を添付。'
        '提出先 jh9feh@jarl.com、締切は2027年1月25日到着分。')
    e['rule_view']['exchange'] = '県内：RS(T)＋1978年当時の市町村名＋苗字。県外：RS(T)＋都道府県名＋苗字。'
    e['rule_view']['submission_deadline'] = '2027年1月25日到着分'
    rules.append(save(r, 'toyama_emergency_2027.pdf', inside=places))

    r = edition('all_kumamoto', 'all_kumamoto_2027.pdf', '2027オール熊本コンテスト')
    window(r, 0, '2027-01-10 09:00', '2027-01-10 18:00')
    r['event']['submission']['instructions'] = (
        '全局100W以下、QRPは5W以下。電信電話部門は電話のみ又は電信・電話の交信。対象外バンド・モードはチェックログとして残す。'
        'JARL R1.0のサマリーとログをテキストメール本文に記載し kumamoto2027@jarl.com へ提出。件名は大文字の運用コール。'
        '締切は2027年1月17日（紙は消印有効）。受理返信なし。QRPは機種名・自作時はファイナルを記載。'
        '社団局は全運用者と従事者資格、SO2R・RBN・国内クラスタの利用有無を意見欄に記載。')
    r['event']['rule_view']['submission_deadline'] = '2027年1月17日（紙は消印有効）'
    rules.append(save(r, 'all_kumamoto_2027.pdf'))

    r = edition('all_miyagi', 'all_miyagi_2027.html', '第48回オール宮城コンテスト')
    window(r, 0, '2027-01-16 18:00', '2027-01-17 12:00')
    window(r, 1, '2027-01-16 18:00', '2027-01-17 13:00')
    r['event']['submission']['instructions'] = (
        '1.8～430MHzは2027年1月16日18:00～17日11:59、1200MHz以上は同日12:59まで。'
        'JARL R1.0/R2.1、mg-test@jarl-miyagi.org、件名はコールサイン。締切は2027年2月1日（紙は消印有効）。'
        '通常は1部門。シングルバンド1種目と1200UPのみ例外で2部門へ提出可。Jr部門は開始時22歳以下で、意見欄にも記入。')
    r['event']['rule_view']['submission_deadline'] = '2027年2月1日（紙は消印有効）'
    r['event']['rule_view']['points_display'] = '1.8～50MHzは1点、144・430MHzは2点、1200MHz以上は3点。同一バンドの電信・電話はそれぞれ得点可。'
    rules.append(save(r, 'all_miyagi_2027.html'))

    r = edition('kcj-topband', 'kcj_topband_2027.pdf', '第43回KCJトップバンドコンテスト')
    window(r, 0, '2027-02-13 21:00', '2027-02-14 21:00')
    r['event']['submission']['instructions'] = (
        '2027年2月13日21:00～14日21:00 JST。CPは5W以下、CLは5W超50W以下、CMは50W超100W以下、CHは100W超。'
        'RST＋国内KCJ略称／国外CQ Zone番号を交換。全行とDUPを残し、JARL形式はJSTで記載。'
        'https://kcj-cw.com/contest/ からWeb提出を推奨。メールは 2027toptest@kcj-cw.com、件名はコールサイン。'
        '締切は2027年3月1日必着。シングルオペは出力、マルチオペは全運用者を記載。相手ログとの照合により得点・マルチが確定します。')
    r['event']['rule_view']['submission_deadline'] = '2027年3月1日必着'
    rules.append(save(r, 'kcj_topband_2027.pdf'))

    r = edition('hiroshima_was', 'hiroshima_was_2027.html', '第35回 広島WASコンテスト')
    dates = [('2027-02-27 21:00', '2027-02-28 00:00'), ('2027-02-28 13:00', '2027-02-28 17:00'),
             ('2027-02-28 09:00', '2027-02-28 12:00'), ('2027-02-28 09:00', '2027-02-28 11:00'),
             ('2027-02-28 08:00', '2027-02-28 10:00'), ('2027-02-28 10:00', '2027-02-28 12:00')]
    for i, (start, end) in enumerate(dates):
        window(r, i, start, end)
    r['event']['submission']['instructions'] = (
        '2027年2月27日～28日、バンド別の開催時間に従います。県内は市郡区番号、県外はGL上位4文字を交換。県内相手5点、県外相手1点。'
        '単帯は2種目まで。マルチバンドと単帯の同時提出は不可。JARL R1.0 JST、バンド・時刻順に出力。'
        '2種目は「提出セット」で結合して1通の本文へ記載し log-2027@HS-contest.org へ提出。添付不可、件名は運用コール。'
        '締切は2027年3月31日。県内局はその旨、マルチオペは全運用者と従事者資格を意見欄へ記載。')
    r['event']['rule_view']['submission_deadline'] = '2027年3月31日（メールのタイムスタンプ）'
    rules.append(save(r, 'hiroshima_was_2027.html'))

    r = edition('kyoto', 'kyoto_2027.pdf', '第71回京都コンテスト')
    dates = [('2027-02-06 20:00', '2027-02-06 22:00'), ('2027-02-06 22:00', '2027-02-07 00:00'),
             ('2027-02-07 08:00', '2027-02-07 09:00'), ('2027-02-07 09:00', '2027-02-07 10:00'),
             ('2027-02-07 10:00', '2027-02-07 11:00'), ('2027-02-07 11:00', '2027-02-07 12:00'),
             ('2027-02-07 13:00', '2027-02-07 14:00'), ('2027-02-07 14:00', '2027-02-07 16:00')]
    for i, (start, end) in enumerate(dates):
        window(r, i, start, end)
    r['event']['windows'][4]['bands'] = ['28', '1200', '2400', '5600']
    r['event']['windows'][5]['bands'] = ['50']
    r['event']['regional']['kyoto_newcomer'] = {
        'date': '2027-02-07',
        'boundaries': [{'start': '2026-02-09', 'factor': 2.5},
                       {'start': '2025-02-03', 'factor': 1.5},
                       {'start': '2024-02-06', 'factor': 1.2}]}
    r['event']['submission']['instructions'] = (
        '2027年2月6日～7日。バンド別時間に注意：7日10～11時は28・1200・2400・5600MHz、11～12時は50MHz。'
        '単帯は最大2部門、マルチバンドは1部門のみ。各部門を1通ずつ、JARL R1.0のサマリーとログを本文に記載し '
        'kt-test@ja3yaq.ampr.org へ提出。件名は運用コール:部門コード。締切は2027年2月28日（紙は消印有効）。'
        '地域と3桁番号のマルチは独立加算。ニューカマー係数を掛け、最後に切上げ。ゲスト・マルチオペは運用者名と資格を記載。')
    r['event']['rule_view']['submission_deadline'] = '2027年2月28日（紙は消印有効）'
    rules.append(save(r, 'kyoto_2027.pdf'))

    r = edition('iwate_winter', 'iwate_winter_2027.pdf', '第5回いわてWINTERコンテスト')
    window(r, 0, '2027-02-11 09:00', '2027-02-11 15:00')
    r['event']['submission']['instructions'] = (
        '2027年2月11日09:00～15:00 JST。個人局のシングルオペのみ、ゲスト不可。7MHz・144MHzの両部門へ別サマリーで提出可。'
        '移動局は50W以下、固定局は免許範囲内。県外同士は1点、マルチなし。'
        'JARL R1.0のサマリーとログを contest@jarl-iwate.com へ本文又は添付で提出。件名は運用コール＋部門コード。'
        '締切は2027年2月20日必着。紙は全項目手書きで20交信まで。')
    r['event']['rule_view']['submission_deadline'] = '2027年2月20日必着'
    rules.append(save(r, 'iwate_winter_2027.pdf'))

    r = edition('tokai_qso', 'tokai_qso_2027.html', '第67回東海QSOコンテスト')
    window(r, 0, '2027-03-21 09:00', '2027-03-21 15:00')
    r['event']['submission']['instructions'] = (
        '2027年3月21日09:00～15:00 JST。国内陸上、1局1種目。JARL R1.0のログをバンド・時刻順で出力し '
        'https://www.tokai-jarl.jp/tkitest/tokai-log.html からWeb提出。Webを使えない場合は郵送、メール提出不可。'
        '締切は2027年4月5日（紙は消印有効）。ジュニアは年齢、マルチオペ・ジュニアは各担当者の年齢と交信数を記載。'
        'SPAは4アマ局のみ、SPDVは20W以下のD-STAR直接通信。電信電話種目はCWだけでも参加可。')
    r['event']['rule_view']['submission_deadline'] = '2027年4月5日（紙は消印有効）'
    rules.append(save(r, 'tokai_qso_2027.html'))
    return rules


if __name__ == '__main__':
    rules = build_rules()
    pack_path = ROOT / 'distribution/rules/pslog_126_rules_2027_r1.zip'
    pack_path.unlink(missing_ok=True)
    build(pack_path, [(r, 1, '1.26') for r in rules], 'pslog_126_rules_2027_r1')
    print(f'{len(rules)} rules: '+', '.join(r['id'] for r in rules))
