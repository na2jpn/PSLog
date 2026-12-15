"""2026 ALL JA0 160 m: distinguish call district from operating district."""
import re


def applies(rule):
    return (rule.get('id') == 'all_ja0_160m' and rule.get('year') == 2026
            and rule.get('event', {}).get('regional', {}).get('profile') == 'ja0_serial')


def station(call):
    parts = str(call).strip().upper().split('/')
    # The district is the digit immediately following the Japanese prefix.
    # Commemorative calls may contain more digits in the suffix.
    m = re.fullmatch(r'((?:J[A-S]|[78][J-N])([0-9]))([A-Z0-9]*[A-Z])', parts[0])
    if not m or any(not re.fullmatch(r'[0-9]|P|M|QRP|QRO|JD1', p) for p in parts[1:]):
        return None
    return m[1], m[3][-1], m[2] == '0' or '0' in parts[1:]


def domestic(call, country):
    from contest_final9 import domestic as ja_country
    country = str(country or '').strip()
    return station(call) is not None and (not country or country == '日本' or ja_country(country))


def validate_numbers(row):
    cw = row['mode'] == 'CW'
    for label, rst, serial in (('送信', 'rst_sent', 'sent'), ('受信', 'rst_received', 'exchange')):
        number = str(row.get(serial) or '').strip()
        if not re.fullmatch('[0-9]{3}', number) or number == '000':
            raise ValueError(label+'番号は実際に交換した3桁の連番（001～999）を入力してください。例：009')
        if not re.fullmatch('[1-5][1-9][1-9]' if cw else '[1-5][1-9]', str(row.get(rst) or '').strip()):
            raise ValueError(label+('RSTは電信の3桁（例：599）' if cw else 'RSは電話の2桁（例：59）')+'を入力してください。')


def score_row(row, context):
    own = station(row.get('own', ''))
    if not own:
        raise ValueError('自局の国内コールサインと移動表記を確認してください。')
    prefix, last, local = station(row['call'])
    row['_computed_points'] = 3 if local else 1
    inside = own[2] or context.get('ja0_operating_inside', False)
    row['_regional_multi'] = inside or local
    row['area'] = prefix if inside else prefix[1]+'_'+last


def submission(info, context, own, logged):
    if own != logged:
        raise ValueError('管内・管外の判定に使った自局と提出コールサインが異なります。移動表記を含めて確認してください。')
    operating_inside = context.get('ja0_operating_inside', False)
    if operating_inside and re.search(r'/[1-9](?:/|$)', own):
        raise ValueError('0エリア内での運用指定と自局の移動表記が異なります。')
    if (info.get('portable') or re.search(r'/(?:[0-9]|P|M|JD1)(?:/|$)', own)) and not info.get('opplace','').strip():
        raise ValueError('移動運用の場合は「運用地」に移動先の県名を入力してください。')
    license_pref = context.get('declarations', {}).get('ja0_license_pref', '').strip()
    if re.match(r'(?:J[A-S]|[78][J-N])0', own):
        from jccjcg_award_check import _PREF_NAMES
        address = str(info.get('address',''))
        prefs = [p for p in _PREF_NAMES.values() if p in address]
        if len(prefs)==1 and prefs[0] not in ('長野県','新潟県') and not license_pref:
            raise ValueError('0エリアコールで住所が管外です。「参加部門・運用条件」の「免許を受けた県」を入力してください。')
    if license_pref:
        note = '免許を受けた県:'+license_pref
        text = info.get('comments', '').strip()
        if note not in text:
            info = dict(info, comments=(text+' '+note).strip())
    return info
