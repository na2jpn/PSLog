"""NYP station count and anniversary declaration: two views of one QSO list."""
from collections import Counter
from datetime import datetime
import math
from activity_values import norm, band_value
from contest_regional import base_call
from remarks_sections import split_for_ui
from party import cleaned

KINDS = ('nyp', 'nyp_activity')
UPLOAD = 'https://contest.jarl.org/upload/'
REPORT = 'https://contest.jarl.org/activity/report'
GROUPS = ('電信', '電話', 'デジタル')


def sent_name(remarks, common=''):
    return cleaned(split_for_ui(remarks)[1]) or common.strip()


def entry(q):
    return dict(date=q.date, time=q.time, band=q.band, mode=q.mode, call=q.call,
                rst_sent=q.sent, rst_received=q.received,
                sent=sent_name(q.remarks), received=cleaned(q.remarks))


def key(call, day, band, mode):
    station = base_call(call)
    freq = band_value(band)
    if not freq or not math.isfinite(freq) or freq <= 0:
        raise ValueError('バンドを確認')
    mode = norm(mode)
    mode = {'USB':'SSB','LSB':'SSB','DSTAR':'DV','D-STAR':'DV','D-STAR DV':'DV'}.get(mode, mode)
    return station, day, {1.8:1.9, 3.8:3.5, 29:28, 433:430}.get(freq, freq), mode


def category(mode):
    if mode in ('CW','A1A'):
        return '電信'
    if mode in ('SSB','FM','AM','DV','DMR','C4FM','FREEDV','DIGITALVOICE','F3E','J3E'):
        return '電話'
    if mode.startswith(('FT','JT','PSK','QPSK','BPSK','MFSK','JS8','Q65','FST4','MSK','RTTY','FSK','OLIVIA','VARA','SSTV','ATV','FAX','DATA','DIGITAL','PACKET')):
        return 'デジタル'
    raise ValueError('モードを確認')


class Count:
    def __init__(self, rows, year='2027'):
        self.calls, self.keys = set(), set()
        self.counts = Counter()
        self.notes, self.errors, self.valid = [], [], []
        for r in rows:
            try:
                stamp = datetime.strptime(r['date']+' '+r['time'][:5], '%Y-%m-%d %H:%M')
                if not year.isdigit() or stamp.year != int(year) or not '01020900' <= stamp.strftime('%m%d%H%M') <= '01072100':
                    raise ValueError('開催期間外')
                k = key(r['call'], r['date'], r['band'], r['mode'])
                group = category(k[-1])
                if (any(r[f].strip() in ('', '-') for f in ('sent','received','rst_sent','rst_received'))
                        or any('ADIF_' in norm(r[f]) for f in ('sent','received'))):
                    raise ValueError('送受信のレポート・名前を確認')
            except ValueError as exc:
                note = str(exc) if not str(exc).isascii() else '日付・時刻を確認'
                self.errors.append(r['call']+'：'+note)
                self.notes.append(note)
                continue
            self.calls.add(k[0])
            if k in self.keys:
                self.notes.append('同日・同バンド・同モード重複')
                continue
            self.keys.add(k)
            self.valid.append(r)
            self.counts[group] += 1
            self.notes.append(group)

    def summary(self):
        detail = ' / '.join(f'{g} {self.counts[g]}' for g in GROUPS)
        return (f'NYP {len(self.calls)}局 / 20局　100周年 {len(self.keys)}交信'
                + f'（{detail}）' + (f'　要確認 {len(self.errors)}件' if self.errors else ''))

    def ensure(self):
        if self.errors:
            raise ValueError('修正するか対象から外してください：'+'、'.join(self.errors[:4]))
        if len(self.calls) < 20:
            raise ValueError(f'NYPの提出には異なる20局が必要です。現在{len(self.calls)}局です。')

    def declaration(self, own):
        self.ensure()
        return '\r\n'.join(['100周年記念アクティビティコンテスト　Web申告用集計（ログ提出不要）',
            '第80回QSOパーティ　'+own, self.summary(),
            'NYPへ提出した交信のみを申告してください。シングルオペ／マルチオペは申告画面で選択します。',
            '申告期限：2027年2月6日　'+REPORT, ''])
