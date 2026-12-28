"""Self-location completion for ADIF and selected PSLog records."""
import re
from dataclasses import replace
from jccjcg_batch import commit, source_rows_for_period
from logbook_sources import amateur_log_files, file_identity
from storage import StorageError

GRID = re.compile(r'[A-R]{2}[0-9]{2}(?:[A-X]{2}(?:[0-9]{2})?)?', re.I | re.ASCII)


def incomplete(value):
    words = value.split()
    if len(words) < 2:
        return not words or words[0].lower() == 'japan' or bool(GRID.fullmatch(words[0]))
    return len(words) == 2 and any(w.lower() == 'japan' for w in words) and any(GRID.fullmatch(w) for w in words)


def complete(old, place):
    if not incomplete(old) or not place.strip():
        return old
    if any(c in place for c in '|\r\n\t\0') or '\\\\' in place:
        raise ValueError('MY QTHに区切り文字や改行は使えません。')
    words = place.split()
    given = next((w for w in words if GRID.fullmatch(w)), '')
    grid = next((w for w in old.split() if GRID.fullmatch(w)), '')
    if grid and given and not (grid.upper().startswith(given.upper()) or given.upper().startswith(grid.upper())):
        raise ValueError(f'GLが一致しません（{grid} / {given}）。運用地を確認してください。')
    locator = grid if len(grid) >= len(given) else given
    return ' '.join(([locator] if locator else []) + [w for w in words if w != given])


def collect(repo, own):
    from his_qth_batch import Candidate
    paths = [p for p in amateur_log_files(repo) if file_identity(p)[1] == own]
    return [Candidate(s, s.snapshot, path, n, s.log.lines[n-1].raw, station, q)
            for _, _, n, s, path, station, q in source_rows_for_period(repo, paths, own, recent_only=False)
            if incomplete(q.my_qth)]


def apply_selected(repo, rows, place):
    if incomplete(place):
        raise ValueError('市区町村などを含むMY QTHを入力してください。')
    proposals = []
    for row in rows:
        if not incomplete(row.qso.my_qth):
            raise StorageError('補完済みの交信があります。再抽出してください。')
        new = replace(row.qso, my_qth=complete(row.qso.my_qth, place))
        proposals.append((replace(row, after=new), ''))
    return commit(repo, proposals)
