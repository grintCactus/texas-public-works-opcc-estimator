"""Price only eligible units from the two files produced by eligible_corpus.

CLI: python src/eligible_estimator.py DATA_DIR REQUEST.json [--output RESULT.json]
Request fields: items, bid_date, n_bidders, market, project_key, owner, work_type.
Instantiate once and reuse for a chronological run. All fitted state lives in
memory, with no dependency on a production price table or saved calibration.
"""
import argparse
import bisect
import contextlib
import datetime
import json
import statistics
import threading
from pathlib import Path

try:
    from . import eligible_parameters as P, opcc_accuracy
except ImportError:
    import eligible_parameters as P
    import opcc_accuracy

E = P.E
_LOCK = threading.RLock()  # The unchanged production-B rule temporarily sets module switches.
LEVELS = ('p50', 'p70', 'p80')
P80_MISS_TARGET = 0.20  # The nominal 80 percent coverage, fixed by definition.
ASSUMED_BIDDERS = 5  # A declared pre-opening assumption when no forecast was recorded.


class Calibration:
    """Forward raw estimates / scoped observations. One observation per complete job."""
    def __init__(self, market):
        self.market = market
        self.dates = []
        self.ratios = []
        self.steps = []
        self.alpha = []

    def at(self, date):
        end = bisect.bisect_left(self.dates, date)
        if end < E.FORWARD_MIN_PRIOR:
            return None
        ratios = sorted(self.ratios[:end])
        # With no owner-specified funding, this is _centre's exact solution.
        centre = min(20.0, max(0.05, 1.0 / statistics.median(ratios)))
        idx = bisect.bisect_left(self.steps, date)
        guard = self.alpha[idx - 1] if idx else P80_MISS_TARGET
        return dict(n=end, centre=centre, p30=ratios[int(.30 * (end - 1))] * centre,
                    divisor=ratios[int(guard * (end - 1))] * centre, alpha=guard)

    def add_day(self, date, batch):
        if not batch:
            return
        prior = self.at(date)
        alpha = self.alpha[-1] if self.alpha else P80_MISS_TARGET
        if prior:
            misses = sum(r * prior['centre'] / prior['divisor'] < 1 for r in batch)
            start = (datetime.date.fromisoformat(date) - datetime.timedelta(days=365)).isoformat()
            count = bisect.bisect_left(self.dates, date) - bisect.bisect_left(self.dates, start)
            step = 1.0 / max(E.FORWARD_MIN_PRIOR, count)
            alpha += step * (P80_MISS_TARGET * len(batch) - misses)
            # Rank zero selects the smallest residual. Never pass the nominal
            # twentieth-percentile rank, including when a date has many jobs.
            alpha = min(P80_MISS_TARGET, max(0.0, alpha))
        self.steps.append(date)
        self.alpha.append(alpha)
        self.dates.extend([date] * len(batch))
        self.ratios.extend(batch)


def public_item(row, i):
    # Copy schedule information only. Engineer's prices, quotations, and winner
    # information are never passed into either branch of the estimator.
    description = str(row.get('description') or row.get('desc_norm') or '')
    return dict(row_id=row.get('row_id', i), item_no=row.get('item_no', ''),
                description=description, family=row.get('family') or row.get('item_family') or 'other',
                size_bucket=row.get('size_bucket') or '', size_in=P.number(row.get('size_in')),
                quantity=P.number(row.get('quantity')), unit=(P.eligible_corpus._canonical_unit(row.get('unit'))
                    or str(row.get('unit') or '').strip().upper()))


class EligibleEstimator:
    def __init__(self, data_dir):
        self.inputs = P.ScopedInputs(data_dir)
        with _LOCK:
            self.rules = P.Rules(self.inputs)
            with E.production_b():
                self.guard_rules = P.Rules(self.inputs, self.rules)
        # Every required map has reduced the panel to per-letting records.
        self.inputs.rows.clear()
        self.inputs.sizes.clear()
        self.jobs = {mk: [j for j in self.inputs.history if j.market == mk]
                     for mk in ('municipal', 'txdot')}
        self.next_job = dict.fromkeys(self.jobs, 0)
        self.cal = {mk: Calibration(mk) for mk in self.jobs}
        self.guard_cal = {mk: Calibration(mk) for mk in self.jobs}
        self.calibration_cache = {}
        self.last_tables = {}

    def provenance(self):
        """Describe learned quantities separately from frozen method choices."""
        return dict(
            inputs_sha256=self.inputs.snapshot(),
            availability="Only sources with an availability date before the opening; approximate "
                         "years use December 31, months use the last day, unknown dates are held.",
            fitted={
                "unit_references": "Filtered public competitive unit rates grouped within then across earlier projects.",
                "size_and_quantity": "Filtered size-price observations; quantity band levels refitted "
                                     "from earlier within-item observations only.",
                "escalation": "Municipal, TxDOT and pooled matched-item annual indexes rebuilt on eligible lines.",
                "competition": "Low/median of reconstructed bidder subtotals for the identical eligible basket, "
                               "by bidder count; TxDOT size cells from earlier eligible predictions.",
                "comparables": "Eligible winner unit rates, basket size, dates, and frequency of observed "
                               "work labels. Quantity slope learned from prior eligible winner observations "
                               "through the original development cutoff. No lump-sum scale is fitted.",
                "calibration": "Chronological eligible predictions divided by their observed scoped lows; "
                               "separate current-rule and guard-rule histories; guard starts at the protocol target.",
            },
            fixed_rules=[
                "Original text matching, size fallback, price and quantity bands, and data sufficiency thresholds.",
                "Original comparable overlap, top-k, similarity weights, clipping, and geometric blend.",
                "Original centering bounds, percentile ranks and minimum history.",
                "Nominal P80 miss target of 20 percent; annual step from prior eligible calibration counts, "
                "floored at 40; guard rank bounded by the smallest and nominal twentieth-percentile residuals.",
                "Five assumed bidders for a historical forecast without a dated pre-bid count; observed counts "
                "enter historical discount tables only after the opening.",
                "Current and guard rule switches fixed before this run; no search for new policy constants.",
            ],
            limits=[
                "Archive date and normalized-unit labels cannot independently prove publication date or the printed unit.",
                "A future project requires a prospective bidder count and any owner/work labels supplied at estimate time.",
                "Missing time-index paths carry the original neutral/flat treatment. No outside indexes, erosion shape "
                "tables, historical full-bid discounts, low-bid ranks or previous guard states enter the fit.",
                "These are covered unit basket totals. Excluded allowances and items are absent from all percentiles.",
                "Method structure was developed previously. Refitting isolates monetary inputs; it does not establish "
                "that the choice of the historical method was developed in isolation from all excluded work.",
            ],
        )

    def _tables(self, rules, date):
        pair = self.last_tables.get(rules)
        if not pair or pair[0] != date:
            pair = self.last_tables[rules] = (date, rules.at(self.inputs, date))
        return pair[1]

    def _raw(self, rules, items, date, n, market, key, owner, work_type):
        tab = self._tables(rules, date)
        # Pass prospective metadata. A matching archive key would let
        # comparables read the observed target's work type from its own pool.
        # Training happens at its opening so the target is already date-excluded.
        target = dict(date=date, key=None, owner=owner, work_type=work_type)
        return E.estimate(tab, items, n, market, date[:4], target=target)

    def _advance(self, market, before):
        jobs = self.jobs[market]
        ix = self.next_job[market]
        while ix < len(jobs) and jobs[ix].date < before:
            date = jobs[ix].date
            end = ix
            while end < len(jobs) and jobs[end].date == date:
                end += 1
            for rules, calibration, mode in ((self.rules, self.cal[market], contextlib.nullcontext),
                                             (self.guard_rules, self.guard_cal[market], E.production_b)):
                batch, updates = [], []
                with mode():
                    for job in jobs[ix:end]:
                        if job.n < 2:
                            continue
                        schedule = [public_item(row, i) for i, row in enumerate(job.schedule)
                                    if row['quantity'] > 0]
                        if len(schedule) < E.MIN_SCHEDULE_ITEMS:
                            continue
                        raw = self._raw(rules, schedule, date, ASSUMED_BIDDERS, market,
                                        job.key, job.owner, job.work_type)
                        part = raw.get('bid_part')
                        # A missing line cannot be paired with the full eligible outcome.
                        if not part or not all(x.get('price') is not None
                                               and x.get('quantity') is not None
                                               for x in raw.get('trace', [])):
                            continue
                        batch.append(part / job.low)
                        if market == 'txdot' and rules.t1 is not None:
                            updates.append((job, raw['market_total']))
                    # No other job opening on this date may learn today's outcome.
                    for job, total in updates:
                        rules.t1.note_priced(job.key, total)
                        rules.t1.note_scored(date, job.n, total, job.low, job.median)
                calibration.add_day(date, batch)
            ix = end
            self.next_job[market] = ix

    def _factors(self, market, date):
        key = market, date
        if key not in self.calibration_cache:
            self._advance(market, date)
            current = self.cal[market].at(date)
            guard = self.guard_cal[market].at(date)
            self.calibration_cache[key] = current, guard
        return self.calibration_cache[key]

    def estimate(self, items, bid_date, n_bidders=ASSUMED_BIDDERS, market='municipal',
                 project_key=None, owner=None, work_type=None):
        """Return row-preserving eligible forecasts. Missing values stay null."""
        date = datetime.date.fromisoformat(bid_date).isoformat()
        if market not in self.jobs:
            raise ValueError('market must be municipal or txdot')
        if not isinstance(n_bidders, int) or isinstance(n_bidders, bool) or n_bidders < 1:
            raise ValueError('n_bidders must be a positive integer')
        previous = self.inputs.avail.get(project_key)
        if previous is not None and previous < date:
            raise ValueError('A historical project cannot use a cutoff after its own availability date')
        lines, priced_items, positions = [], [], []
        invalid_reason = None
        zero_count = 0
        for i, row in enumerate(items):
            item = public_item(row, i)
            reason = P.eligible_corpus.exclusion_reason(row)
            quantity = item['quantity']
            if reason in ('unknown_payment_unit', 'unit_conflict', 'missing_or_invalid_quantity',
                          'unknown_bid_scope', 'ambiguous_original_payment_unit'):
                status = 'unpriced'
                invalid_reason = invalid_reason or reason
            elif not reason and (quantity is None or quantity < 0):
                status = 'unpriced'
                reason = 'missing_or_invalid_quantity'
                invalid_reason = invalid_reason or reason
            elif not reason and quantity == 0:
                status = 'zero_quantity'
                zero_count += 1
            elif reason:
                status = 'excluded_ls' if opcc_accuracy.lump_sum(row) else 'not_covered'
            else:
                status = 'unpriced'
                priced_items.append(item)
                positions.append(i)
            amount = 0.0 if status == 'zero_quantity' else None
            lines.append(dict(row_id=item['row_id'], item_no=item['item_no'],
                              unit=str(row.get('unit') or '').strip().upper(),
                              quantity=quantity, status=status, scope_reason=reason or None,
                              market_unit=None, market_amount=amount,
                              unit_price_p50=None, unit_price_p70=None, unit_price_p80=None,
                              amount_p50=amount, amount_p70=amount, amount_p80=amount))
        headline = dict.fromkeys(LEVELS)
        out = dict(headline=headline, lines=lines, market=market, bid_date=date,
                   n_bidders=n_bidders, hold_reason=invalid_reason, calibration=None,
                   comparables=None, discount=None, market_total=None, bid_part=None)
        if not priced_items:
            if invalid_reason is None and zero_count:
                headline.update(dict.fromkeys(LEVELS, 0.0))
                out.update(hold_reason='only_zero_quantity_lines', market_total=0.0, bid_part=0.0)
            elif invalid_reason is None:
                out['hold_reason'] = 'no_eligible_lines'
            return out
        with _LOCK:
            current, guard = self._factors(market, date)
            raw = self._raw(self.rules, priced_items, date, n_bidders, market,
                            project_key, owner, work_type)
        total, part = raw.get('market_total'), raw.get('bid_part')
        out.update(discount=raw.get('discount'), comparables=raw.get('comparables'),
                   market_total=total, bid_part=part)
        if current:
            out['calibration'] = dict(prior_jobs=current['n'], centre=current['centre'],
                                       p30=current['p30'], p80_guard=guard)
        for i, t in zip(positions, raw.get('trace') or [], strict=True):
            q, p = lines[i]['quantity'], t.get('price')
            if p is None or q is None or q < 0:
                continue
            lines[i].update(status='priced', market_unit=p, market_amount=p*q,
                            reference_projects=t.get('n_projects'), price_basis=t.get('price_key'))
        complete = not invalid_reason and all(lines[i]['status'] == 'priced' for i in positions)
        if invalid_reason:
            out['hold_reason'] = invalid_reason
        elif not complete:
            out['hold_reason'] = 'missing_eligible_price_or_quantity'
        elif not part or not total:
            out['hold_reason'] = 'missing_raw_estimate'
        elif current is None:
            out['hold_reason'] = 'insufficient_prior_calibration'
        elif guard is None:
            out['hold_reason'] = 'insufficient_prior_p80_calibration'
        if not part or not total or current is None:
            return out
        p50 = part * current['centre']
        amounts = dict(p50=p50, p70=p50/current['p30'],
                       p80=p50/guard['divisor'] if guard else None)
        if complete:
            headline.update(amounts)
        for i in positions:
            line = lines[i]
            if line['market_unit'] is not None:
                for level, amount in amounts.items():
                    if amount is not None:
                        rate = line['market_unit'] * (amount / total)
                        line['unit_price_' + level] = rate
                        line['amount_' + level] = rate * line['quantity']
        return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('data_dir', type=Path)
    parser.add_argument('request', type=Path)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    req = json.loads(args.request.read_text())
    result = EligibleEstimator(args.data_dir).estimate(**req)
    data = json.dumps(result, indent=2, allow_nan=False) + '\n'
    if args.output:
        with args.output.open('x') as f:
            f.write(data)
    else:
        print(data, end='')


if __name__ == '__main__':
    main()
