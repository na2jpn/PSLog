"""Read incoming eQSL ADIF and match existing QSOs without importing new QSOs.

The InBox fields describe the SENDER's station, reports and QSL-sent state.
Only receipt markers are changed; no RST/QTH/number/own-call conversions occur.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
import csv
import gzip
import io
import uuid
import zlib
from bisect import bisect_left, bisect_right
import re

from adif_import import read_adi
from adif_modes import MODES, mapping, check_pair
from exporting import BANDS
from model import validate_station
from qsl_batch import Entry, Plan, scope_files
from qsl_marks import tokens
from search import Criteria, search
from storage import Snapshot, StorageError, ExternalChange, InvalidLog, replace_bytes

MAX_ADIF_BYTES = 32*1024*1024


def fallback_call(own):
    match = re.fullmatch(r'([A-Z0-9]+)/(?:[0-9]|P)', own.strip().upper())
    return match[1] if match else ''


@dataclass
class ReceiptPlan(Plan):
    base: str = ''

    def watched_files(self, repo):
        from search import file_identity
        if not self.base:
            return super().watched_files(repo)
        return [p for p in scope_files(repo, self.base)
                if file_identity(p)[1] in (self.own, self.base)]

    def permits(self, hit):
        return hit.path in self.snapshots and (hit.own == self.own or
            (self.base and self.base == fallback_call(self.own) and hit.own == self.base))


@dataclass
class ReceiptEntry(Entry):
    band: str = ''
    mode: str = ''
    ag: str = ''
    reply_confirmed: tuple | None = None
    outbox_confirmed: tuple | None = None
    read_confirmed: bool = False
    server_confirmed: bool = False
    archive_selected: bool = False
    archive_verified: bool = False
    archive_manual: bool = False
    reply_hit: object = None
    card_key: tuple = ()
    prop_mode: str = ''
    inbox_own: str = ''


    @property
    def no_log(self):
        return self.stamp is not None and not self.candidates

    def minutes(self, hit):
        when = datetime.strptime(hit.qso.date+' '+hit.qso.time, '%Y-%m-%d %H:%M')
        return int((when-self.stamp).total_seconds()/60)

    def auto_selectable(self):
        return (len(self.candidates) == 1 and self.candidates[0].own == self.inbox_own
                and not self.needs_reply(self.candidates[0])
                and abs(self.minutes(self.candidates[0])) <= 5)

    def suggest_archive(self):
        """Select a card only after its chosen QSO actually contains the receipt."""
        if not self.archive_manual and not self.archive_verified:
            self.archive_selected = (len(self.selected) == 1 and
                                     'eqsl.r' in tokens(self.selected[0].qso.remarks))

    def unselected_state(self):
        if self.no_log:
            return 'ノーログ・既読確認済' if self.read_confirmed else 'ノーログ'
        if len(self.candidates) == 1 and abs(self.minutes(self.candidates[0])) > 5:
            return '時刻差・要確認'
        return super().unselected_state()

    def needs_reply(self, hit):
        return self.outbox_confirmed != (hit.path, hit.line) and not (self.server_confirmed and hit.own == self.inbox_own) and not (tokens(hit.qso.remarks) & {'eqsl', 'eqsl.r'})

    def can_apply(self, hit):
        return not self.needs_reply(hit) or (
            valid_rst(hit.qso.sent) and self.reply_confirmed == (hit.path, hit.line))


def valid_rst(value):
    text = (value or '').strip()
    return bool(re.fullmatch(r'[+-]?[0-9]{1,3}[A-Za-z]*', text))


def card_identity(fields):
    keys = ('CALL','QSO_DATE','TIME_ON','BAND','MODE','SUBMODE','PROP_MODE','RST_SENT')
    return tuple(fields.get(key,'').strip().upper() for key in keys)



def no_log_report(plan, folder):
    """Report only valid incoming cards without any corresponding PSLog QSO."""
    entries = [entry for entry in plan.entries if entry.no_log]
    if not entries:
        raise StorageError('ノーログの交信はありません。')
    out = io.StringIO(newline='')
    rows = csv.writer(out)
    rows.writerow(['自局', '入力行', '相手コール', '交信日時UTC', '交信日時JST', 'BAND',
                   'MODE', '照合結果', 'Archive照合状態', '処理'])
    for entry in entries:
        mode = entry.mode
        if mode.startswith(('=', '+', '-', '@')):
            mode = "'"+mode
        rows.writerow([plan.own, entry.number, entry.call,
                       (entry.stamp-timedelta(hours=9)).strftime('%Y-%m-%d %H:%M'),
                       entry.stamp.strftime('%Y-%m-%d %H:%M'), entry.band, mode,
                       'ノーログ（±10分）', 'Archive確認済' if entry.archive_verified else '確認待ち' if entry.archive_selected else '未確認',
                       '返信なし・ログ変更なし'])
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder/f'eqsl_nolog_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:8]}.csv'
    replace_bytes(path, out.getvalue().encode('utf-8-sig'), Snapshot(None, None))
    return path


def date_limit(value):
    value = str(value or '').strip()
    if not value:
        return None
    if not re.fullmatch(r'[0-9]{8}', value):
        raise StorageError('日付はYYYYMMDDの8桁で入力してください（UTC、空欄は制限なし）。')
    try:
        return datetime.strptime(value, '%Y%m%d')
    except ValueError as ex:
        raise StorageError('存在する日付をYYYYMMDDで入力してください。') from ex


def limits(start='', end=''):
    lo, hi = date_limit(start), date_limit(end)
    if lo and hi and lo > hi:
        raise StorageError('開始日は終了日以前にしてください。')
    return lo, hi


def unpack_inbox(data):
    """Handle a compressed download without exceeding the ADIF size limit."""
    if data.startswith(b'\x1f\x8b'):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
                data = stream.read(MAX_ADIF_BYTES + 1)
        except (OSError, EOFError, zlib.error) as ex:
            raise StorageError('eQSL.ccの圧縮データが破損しています。再取得してください。') from ex
    if len(data) > MAX_ADIF_BYTES:
        raise StorageError('受信ADIFが32MBを超えています。期間を分けて取得してください。')
    return data


def _check_header(text, own):
    if re.match(r'\s*(?:<!doctype\s+html|<html\b)', text, re.I):
        raise StorageError('受信ADIFの代わりにWebページが返されました。再取得してください。')
    boundary = re.search(r'<EOH\s*>', text, re.I)
    if not boundary:
        raise StorageError('eQSL.ccの受信ADIFヘッダーがありません。InBox/Archiveの受信データを選択してください。')
    header = text[:boundary.start()]
    program = re.search(r'<PROGRAMID:([0-9]+)(?::[A-Za-z])?>', header, re.I)
    if not program or header[program.end():program.end()+int(program[1])].strip().casefold() != 'eqsl.cc downloadinbox':
        raise StorageError('eQSL.cc DownloadInBoxの受信ADIFを選択してください。送信ログ（OutBox）は使用できません。')
    owners = re.findall(r'(?im)^[ \t]*Received[ \t]+eQSLs[ \t]+for[ \t]+(\S+)', header)
    if len(owners) != 1:
        raise StorageError('受信ADIFの対象自局を確認できません。eQSL.ccから受信データを再取得してください。')
    owner = owners[0].upper()
    if owner != own:
        raise StorageError(f'受信ADIFの自局 {owner} と指定自局 {own} が異なります。移動表記を含めて選択してください。')


def _check_outbox_header(text, own):
    boundary = re.search(r'<EOH\s*>', text, re.I)
    header = text[:boundary.start()] if boundary else ''
    owners = re.findall(r'(?im)^[ \t]*For[ \t]+(\S+)', header)
    program = re.findall(r'<PROGRAMID:20(?::[A-Za-z])?>eQSL\.cc DownloadADIF(?=\s|<|$)', header, re.I)
    if len(owners) != 1 or owners[0].upper() != own or len(program) != 1:
        raise StorageError('OutBoxの取得元・自局が一致しません。移動表記とQTHを確認してください。')


def inbox_records(data, own):
    return _read_records(data, own, _check_header)


def outbox_records(data, own):
    return _read_records(data, own, _check_outbox_header)


def _read_records(data, own, check_header):
    """Decode eQSL exports only; keep the generic ADI reader strict."""
    own = validate_station(own, '')
    data = unpack_inbox(data)
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        encodings = ('utf-16',)
    elif data.startswith(b'A\x00D\x00'):
        encodings = ('utf-16-le',)
    elif data.startswith(b'\x00A\x00D'):
        encodings = ('utf-16-be',)
    else:
        data = data.removeprefix(b'\xef\xbb\xbf')
        # Latin-1 is a one-byte view for legacy files with byte-counted
        # messages. Never drop bytes and shift an ADIF field boundary.
        encodings = ('utf-8', 'cp932', 'cp1252', 'latin-1', 'mixed')
    first_error = None
    for encoding in encodings:
        try:
            # Some files combine UTF-8 comments and stray legacy bytes.
            # Allow replacement only inside message fields we never import.
            text = data.decode('utf-8', errors='replace') if encoding == 'mixed' else data.decode(encoding)
        except UnicodeDecodeError:
            continue
        check_header(text, own)
        try:
            records = read_adi(text.encode('utf-8'), allow_unicode=True, allow_empty=True)
        except InvalidLog as ex:
            if first_error is None:
                first_error = str(ex)
            if text.isascii():
                break
            continue
        if encoding == 'mixed' and any(
                '\ufffd' in value for record in records for key, value in record.items()
                if key not in ('QSLMSG', 'QSLMSG_INTL')):
            break
        return records
    raise StorageError('eQSL ADIFの読込エラー：' + (first_error or '文字コードを判別できません。'))


def mode_key(mode, submode=''):
    mode, submode = mode.strip().upper(), submode.strip().upper()
    if not mode:
        raise ValueError('MODEがありません。')
    check_pair(mode, submode)
    # The loose substring matching in mapping() is for local labels only.
    # Never match a malformed ADIF mode or an unknown parent by its child.
    if mode not in MODES or (submode and submode not in MODES):
        return mode, submode
    pair = MODES[submode or mode]
    return ('SSB', '') if pair[0] == 'SSB' else pair


def local_mode_key(mode):
    pair = mapping(mode)
    if pair:
        return ('SSB', '') if pair[0] == 'SSB' else pair
    return mode.strip().upper(), ''


def prepare(repo, source, own, start='', end='', *, include_base=False):
    own = validate_station(own, '')
    lo, hi = limits(start, end)
    source = Path(source).resolve()
    if not source.is_file():
        raise StorageError('受信ADIFファイルを選択してください。')
    if source.stat().st_size > MAX_ADIF_BYTES:
        raise StorageError('受信ADIFが32MBを超えています。期間を分けて取得してください。')
    snapshot = Snapshot.read(source)
    if snapshot.data is None:
        raise StorageError('受信ADIFが見つかりません。')
    records = inbox_records(snapshot.data, own)
    base = fallback_call(own) if include_base else ''
    plan = ReceiptPlan(source, snapshot, own, 'UTC', 'eQSL.R', 'utf-8-sig', [], {}, base=base)
    snapshots = plan.snapshots
    snapshots.update({path: Snapshot.read(path) for path in plan.watched_files(repo)})
    hits = []
    for station in ([own, base] if base else [own]):
        results = search(repo, Criteria(station, portable=False))
        if results.problems:
            raise StorageError('対象ログに読めない行があります。\n' + '\n'.join(results.problems))
        hits.extend(results.hits)
    index = {}
    for hit in hits:
        if hit.snapshot != snapshots.get(hit.path):
            raise ExternalChange('照合中にログが変更されました。再照合してください。')
        band = BANDS.get(hit.qso.band, '')
        group = (hit.qso.call.upper(), band, local_mode_key(hit.qso.mode))
        stamp = datetime.strptime(hit.qso.date+' '+hit.qso.time, '%Y-%m-%d %H:%M')
        index.setdefault(group, []).append((stamp, hit))
    for values in index.values():
        values.sort(key=lambda item: (item[0], str(item[1].path), item[1].line))
    stamps = {key: [stamp for stamp, _ in values] for key, values in index.items()}
    entries = []
    for number, fields in enumerate(records, 1):
        call = fields.get('CALL', '').strip().upper()
        date = fields.get('QSO_DATE', '').strip()
        time = fields.get('TIME_ON', '').strip()
        band = fields.get('BAND', '').strip().lower()
        mode = fields.get('MODE', '').strip().upper()
        submode = fields.get('SUBMODE', '').strip().upper()
        row = ReceiptEntry(number, f'{call} {date} {time} {band} {mode}/{submode}'.rstrip('/'),
                           call=call, band=band, mode=submode or mode, inbox_own=own,
                           server_confirmed=fields.get('EQSL_AG','').strip().upper() in ('Y','N'),
                           card_key=card_identity(fields), prop_mode=fields.get('PROP_MODE','').strip().upper(),
                           ag=fields.get('EQSL_AG', fields.get('APP_EQSL_AG', '')).strip().upper())
        entries.append(row)
        try:
            if fields.get('APP_EQSL_SWL', '').strip().upper() == 'Y':
                raise ValueError('SWL受信報告は対象外です。')
            if not re.fullmatch(r'[A-Z0-9]+(?:/[A-Z0-9]+)*', call) or not re.search('[A-Z]', call) or not re.search('[0-9]', call):
                raise ValueError('相手CALLが不正です。')
            if not re.fullmatch('[0-9]{8}', date) or not re.fullmatch(r'[0-9]{4}(?:[0-9]{2})?', time):
                raise ValueError('QSO_DATE/TIME_ONが不正です。')
            utc = datetime.strptime(date+time, '%Y%m%d%H%M%S' if len(time) == 6 else '%Y%m%d%H%M')
            if (lo and utc.date() < lo.date()) or (hi and utc.date() > hi.date()):
                raise ValueError('指定したQSO期間（UTC）の対象外です。')
            if band not in set(BANDS.values()):
                raise ValueError('BANDが未対応または空欄です。')
            station = fields.get('STATION_CALLSIGN', '').strip().upper()
            if station and station not in (own, base):
                raise ValueError('レコードの自局が指定自局と異なります。')
            for status in ('QSL_SENT', 'EQSL_QSL_RCVD'):
                if status in fields and fields[status].strip().upper() != 'Y':
                    raise ValueError(status+'がYではありません。受信情報を確認してください。')
            if 'QSL_SENT_VIA' in fields and fields['QSL_SENT_VIA'].strip().upper() != 'E':
                raise ValueError('電子QSLの受信データではありません。')
            mode_value = mode_key(mode, submode)
            row.stamp = (utc+timedelta(hours=9)).replace(second=0, microsecond=0)
            group = (call, band, mode_value)
            values, times = index.get(group, []), stamps.get(group, [])
            left = bisect_left(times, row.stamp-timedelta(minutes=10))
            right = bisect_right(times, row.stamp+timedelta(minutes=10))
            row.candidates = [hit for _, hit in values[left:right]]
            row.candidates.sort(key=lambda h: (h.own != own, abs(row.minutes(h))))
            if row.auto_selectable():
                row.pick = 0
                row.selected = [row.candidates[0]]
                row.suggest_archive()
                row.reason = '自局・相手コール・バンド・モード一致、時刻差±5分以内'
            elif len(row.candidates) == 1:
                hit = row.candidates[0]
                row.reason = f'時刻差 {row.minutes(hit):+d}分。交信内容を確認してください。'
                if row.needs_reply(hit):
                    row.reason += '自局のeQSL記録なし。送信RSTを確認して返信してください。'
            elif row.candidates:
                row.reason = f'複数候補：{len(row.candidates)}件。反映する1件を選択してください。'
            else:
                row.reason = '±10分以内に該当QSOなし。「既読」でArchiveへ移動できます。返信・ログ登録はしません。'
            if any(h.own != own for h in row.candidates):
                row.reason += f' 移動表記違い：受信 {own} ／ 元ログ {base}。内容を確認して選択してください。'
            if row.server_confirmed and any(h.own == own for h in row.candidates):
                row.reason += ' eQSL.ccで双方の記録を確認済み。'
        except (ValueError, OverflowError) as ex:
            row.stamp = None
            row.reason = str(ex)
    plan.entries = entries
    return plan
