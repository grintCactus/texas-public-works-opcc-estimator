"""Date-limited parameter tables for the eligible-unit estimator.

Read two scoped build artifacts only. Reference prices, indexes, quantity curves,
bidder counts and comparable contracts all have the same eligible price scope.
"""
import bisect
import calendar
import csv
import datetime as dt
import math
import hashlib
import statistics
import sys
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

try:
    from . import estimate_low_bid as E, eligible_corpus
except ImportError:
    import estimate_low_bid as E
    import eligible_corpus

C = E.comparables
Q = E.qty_shape


def known_by(date, precision):
    """Last possible date for an imprecise opening, never its first day."""
    try:
        day = dt.date.fromisoformat(date)
    except (ValueError, TypeError):
        return E.NEVER
    if precision in ('precise', 'day', 'exact'):
        return day.isoformat()
    if precision in ('month', 'month_only'):
        return day.replace(day=calendar.monthrange(day.year, day.month)[1]).isoformat()
    if precision in ('approx', 'year', 'year_only'):
        return day.replace(month=12, day=31).isoformat()
    return E.NEVER


def number(value):
    try:
        value = float(value)
    except (ValueError, TypeError):
        return None
    return value if math.isfinite(value) else None


def flag(value):
    return str(value).strip().lower() in {'true', '1', 'yes'}


class Discount(E._ForwardDiscount):
    def __init__(self, jobs):
        self.np = np
        self.LD = pd.DataFrame([
            (j.market, j.date, j.n, j.low / j.median)
            for j in jobs if j.n >= 2 and j.low > 0 and j.median > 0
        ], columns=['src', 'D', 'n_bidders', 'lom']).sort_values('D')
        self.LDD = self.LD.D.to_numpy(dtype=str)
        self._k = self._res = None


class Index(E._ForwardIndex):
    def __init__(self, obs):
        self.np = np
        self.S1, self.SD = {}, {}
        for arm in self.ARMS:
            data = [(key, year, pk, statistics.median(values), date)
                    for (date, mk, key, year, pk), values in obs.items()
                    if mk == arm]
            df = pd.DataFrame(data, columns=['item_key', 'year', 'project_key', 'p', 'D'])
            self.S1[arm] = df.sort_values('D').reset_index(drop=True)
            self.SD[arm] = self.S1[arm].D.to_numpy(dtype=str)
        self._sig = self._res = None


class ShapeHistory:
    def __init__(self, obs):
        self.by_type = defaultdict(list)
        for (date, family, unit, pk, identity, band), values in obs.items():
            self.by_type[family, unit].append((date, identity, band, statistics.median(values)))
        for vals in self.by_type.values():
            vals.sort()
        self.levels = lru_cache(maxsize=768)(self._levels)

    def _levels(self, family, unit, end):
        if family in E._UNCLASSIFIED:
            return {}
        grouped = defaultdict(list)
        for _, item, band, p in self.by_type[family, unit][:end]:
            grouped[item, band].append(p)
        levels = Q.fit_shape((item, band, statistics.median(vals))
                             for (item, band), vals in grouped.items() if len(vals) >= 2)
        return levels['levels'] if levels else {}

    def at(self, date):
        history = self

        class AtDate:
            def get(self, key, default=None):
                family, unit, band = key
                vals = history.by_type.get((family, unit), ())
                end = bisect.bisect_left(vals, (date,))
                v = history.levels(family, unit, end).get(band) if end else None
                return {'shape_multiplier': v} if v is not None else default

        return AtDate()


def scoped_comparables(jobs, market):
    """Supply Pool.price with scoped winners; no production totals or owner tables."""
    ident, lets = {}, []
    token_cache = {}
    for j in jobs:
        if j.market != market or j.n < 2:
            continue
        lines = []
        for item in j.schedule:
            q, price = item['quantity'], item['historical_unit']
            if q <= 0 or price <= 0:
                continue
            desc = item['description']
            if desc not in token_cache:
                token_cache[desc] = C.tokens(desc, market)
            tokens = token_cache[desc]
            unit = item['unit']
            iid = ident.setdefault((tokens, unit), len(ident)) if tokens else -1
            lines.append(dict(iid=iid, unit=unit, q=q, u=price,
                              rm=C.removal_only(item['description']), ls=False))
        if len(lines) >= E.MIN_SCHEDULE_ITEMS:
            lets.append(dict(pk=j.key, date=j.date, year=j.date[:4],
                             n=j.n, low=j.low, nonls=j.low, owner=j.owner,
                             wtype=j.work_type, lines=lines))
    postings = defaultdict(set)
    for idx, j in enumerate(lets):
        by_id = defaultdict(list)
        for seq, row in enumerate(j['lines']):
            iid = row['iid']
            if iid >= 0:
                postings[iid].add(idx)
                by_id[iid].append(seq)
        j['by_iid'] = dict(by_id)
    id_list = list(ident)
    inv = defaultdict(lambda: defaultdict(list))
    for iid, (tokens, un) in enumerate(id_list):
        for token in tokens:
            inv[un][token].append(iid)
    pool = object.__new__(C.Pool)
    pool.ctx = C.Ctx(dict(market=market, L=lets, inv=inv, id_list=id_list,
                          postings={iid: np.array(sorted(ids), dtype=np.int32)
                                    for iid, ids in postings.items()}))
    pool.market, pool.bg, pool.E = market, C.BetaGamma(lets), E
    return pool


class ScopedInputs:
    def __init__(self, directory):
        folder = Path(directory)
        self.directory = folder
        bids = defaultdict(list)
        with (folder / 'eligible_bids.csv').open(encoding='utf-8-sig', newline='') as f:
            for r in csv.DictReader(f):
                date = known_by(r['bid_date'], r['date_precision'])
                if date != E.NEVER:
                    bids[r['project_key']].append((r['bidder'], float(r['subtotal']),
                                                   flag(r['is_scoped_low']), date, r['market']))
        self.jobs, self.avail = {}, {}
        for key, rows in bids.items():
            winners = [v for v in rows if v[2]]
            if len(winners) != 1 or len({v[0] for v in rows}) != len(rows):
                continue
            winner = winners[0]
            if (len({r[3:] for r in rows}) != 1 or winner[4] not in ('municipal', 'txdot')
                    or not all(math.isfinite(r[1]) for r in rows)
                    or winner[1] <= 0 or any(r[1] <= winner[1] for r in rows if not r[2])):
                raise ValueError('Invalid scoped bidder subtotals or market: ' + key)
            self.jobs[key] = SimpleNamespace(key=key, n=len(rows), median=statistics.median(
                r[1] for r in rows), low=winner[1], winner=winner[0], date=winner[3],
                market=winner[4], owner='', schedule=[], work_type='', works=Counter())
            self.avail[key] = winner[3]

        self.rows, self.sizes = [], []
        index, shape = defaultdict(list), defaultdict(list)
        intern = sys.intern
        with (folder / 'master_panel.csv').open(encoding='utf-8-sig', newline='') as f:
            for r in csv.DictReader(f):
                j = self.jobs.get(r['project_key'])
                if (j is None or r['source_set'] != 'external' or flag(r['is_engineer_estimate'])
                        or not eligible_corpus.eligible_item(r)):
                    continue
                pk = j.key
                if (r['project_kind'] != 'construction' or r['price_basis'] == 'uneven_proposal'
                        or known_by(r['bid_date'], r['date_precision']) > j.date):
                    continue
                q, p = number(r['quantity']), number(r['unit_price'])
                if q is None or q < 0 or (q > 0 and (p is None or p < 0)):
                    raise ValueError('Invalid quantity or price in the scoped corpus: ' + pk)
                if q == 0:
                    p = None
                fam, un, sz = map(intern, (r['item_family'], r['unit'], r['size_bucket']))
                desc = intern((r['desc_norm'] or E._fold_desc(r['description'])).strip())
                owner = intern(r['owner'] or '')
                yr = j.date[:4]
                # The input builder recomputes these winner markers and bidder counts
                # on the common eligible lines. The original contract winner is not used.
                win = (r['bidder_norm'] or r['bidder']) == j.winner
                if win != flag(r['is_low_bidder']):
                    raise ValueError('Scoped winner and panel disagree: ' + pk)
                if win:
                    j.schedule.append(dict(row_id=len(j.schedule), item_no=r['item_no'],
                        family=fam, unit=un, size_bucket=sz, quantity=q, size_in=number(r['size_in']),
                        description=desc, historical_unit=p))
                    j.owner = owner
                    if q > 0:
                        j.works[r.get('work_type') or ''] += 1
                if p is None or p <= 0:
                    continue
                if r['date_precision'] == 'precise' and r['price_basis'] == 'all_bids' and r['item_key']:
                    arm = 'Municipal' if j.market == 'municipal' else 'TxDOT'
                    # Municipal archive item keys omit the payment unit.
                    # Match the same work in the same unit across years.
                    k = (intern(r['item_key']), un)
                    index[j.date, arm, k, yr, pk].append(p)
                    if r['competition_class'] == 'competitive':
                        index[j.date, '_default', k, yr, pk].append(p)
                if r['competition_class'] != 'competitive' or r['price_basis'] != 'all_bids':
                    continue
                identity = intern(r['bidder_norm'] or r['bidder'])
                self.rows.append((j.market, pk, fam, un, sz, q, p, win, identity,
                                  desc, owner, yr))
                self.sizes.append(number(r['size_in']))
                if q > 0 and desc:
                    shape[j.date, fam, un, pk, desc, Q.band_of(q)].append(p)
        for j in self.jobs.values():
            j.work_type = j.works.most_common(1)[0][0] if j.works else ''
            del j.works
            extended = math.fsum(item['quantity'] * item['historical_unit'] for item in j.schedule
                                 if item['quantity'] > 0)
            if not math.isclose(extended, j.low, rel_tol=1e-12, abs_tol=0.005):
                raise ValueError('Scoped winner extensions and subtotal disagree: ' + j.key)
        self.history = sorted((j for j in self.jobs.values() if j.schedule),
                              key=lambda j: (j.date, j.key))
        self.index, self.discount, self.shape = Index(index), Discount(self.history), ShapeHistory(shape)


    def snapshot(self):
        result = {}
        for name in ('master_panel.csv', 'eligible_bids.csv'):
            with (self.directory / name).open('rb') as f:
                result[name] = hashlib.file_digest(f, 'sha256').hexdigest()
        return result


class Rules:
    """One set of identity switches, normal or the historic P80 guard arm."""
    def __init__(self, source, normal=None):
        # The registered B arm changes token identities. Family/band and size
        # identities are identical with ABANDON_FAMILY_KEY off in both arms.
        reuse = normal is not None and normal.family_key_mode == (
            E.item_tokens.ABANDON_IDENTITY and E.item_tokens.ABANDON_FAMILY_KEY)
        self.family_key_mode = E.item_tokens.ABANDON_IDENTITY and E.item_tokens.ABANDON_FAMILY_KEY
        cells = E._reference_cells(source.rows, None if reuse else source.sizes, source.avail)
        if reuse:
            self.kinds = dict(normal.kinds, tok=E._FwdKind(cells['tok'], 'tok', 2, source.avail))
            self.size = normal.size
        else:
            self.kinds = E._forward_kinds(cells, source.avail)
            self.size = cells['size']
        self.inv = cells['tok_inv']
        del cells
        self.muni, _ = E.muni_forward_kinds(source.rows, source.avail)
        self.pools = {mk: scoped_comparables(source.history, mk)
                      for mk in {j.market for j in source.history}}
        self.t1 = E.T1State(source.rows, source.avail) if any(j.market == 'txdot' for j in source.history) else None

    def at(self, source, date):
        pooled, municipal = source.discount.at(date)
        return E.ForwardTables(SimpleNamespace(shape=source.shape.at(date)), self.kinds,
                               self.inv, date, source.index.at(date), pooled, municipal,
                               self.size, self.pools, self.t1, self.muni)
