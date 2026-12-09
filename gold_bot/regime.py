"""Experimental, fail-closed market regime evaluation; no order execution.

Uses completed contiguous M5-derived buckets. Thresholds are heuristics,
not a tested edge or safety guarantee.
"""
from datetime import datetime, timedelta, timezone
from math import isfinite
from statistics import median, mean

from . import consensus, entries


def _check(ok, detail, **values):
    return {'ok': bool(ok), 'detail': detail, **values}


def _recent_buckets(bars, minutes, count, clock=None):
    """Latest complete buckets; without broker sessions strict contiguity wins."""
    if clock is not None:
        return _session_buckets(bars, minutes, count, clock)
    grouped = consensus._aggregate(bars, minutes)
    if len(grouped) < count:
        return None
    recent = grouped[-count:]
    asof = bars[-1]['time'] + timedelta(minutes=5)
    minute = (asof.hour * 60 + asof.minute) // minutes * minutes
    latest_end = asof.replace(hour=minute // 60, minute=minute % 60, second=0, microsecond=0)
    if recent[-1]['time'] != latest_end - timedelta(minutes=minutes):
        return None
    if any(b['time'] - a['time'] != timedelta(minutes=minutes) for a, b in zip(recent, recent[1:])):
        return None
    return recent


def _norm_sessions(rows):
    """Validate broker weekly quote sessions (MQL day numbers); None if unusable."""
    windows = {}
    for entry in rows:
        if not isinstance(entry, dict):
            return None
        day, start, end = entry.get('day_of_week'), entry.get('from_seconds'), entry.get('to_seconds')
        if any(isinstance(x, bool) or not isinstance(x, int) for x in (day, start, end)):
            return None
        if not 0 <= day <= 6 or not 0 <= start < 86400 or not 0 <= end <= 86400 or start == end:
            return None
        spans = [(start, end)] if start < end else [(start, 86400), (0, end)]
        weekday = (day - 1) % 7  # MQL Sunday=0, Python Monday=0
        for a, b in spans:
            a, b = a // 300 * 300, min(86400, -(-b // 300) * 300)
            if a < b:
                windows.setdefault(weekday, []).append((a, b))
    return windows or None


def _session_clock(sessions):
    """Return (windows, offset) only when broker metadata is complete and sane."""
    if not isinstance(sessions, dict):
        return None
    offset, rows = sessions.get('utc_offset_minutes'), sessions.get('sessions')
    if isinstance(offset, bool) or not isinstance(offset, int) or not -840 <= offset <= 840:
        return None
    if not isinstance(rows, list) or not 1 <= len(rows) <= 50:
        return None
    windows = _norm_sessions(rows)
    return None if windows is None else (windows, offset)


def _slot_open(clock, start):
    """True only when the broker reports quotes for this UTC 5-minute slot."""
    windows, offset = clock
    server = start + timedelta(minutes=offset)
    seconds = server.hour * 3600 + server.minute * 60 + server.second
    if server.second or seconds % 300:
        return False
    return any(a <= seconds and seconds + 300 <= b
               for a, b in windows.get(server.weekday(), ()))


def _bucket_open(clock, start, minutes):
    return all(_slot_open(clock, start + timedelta(minutes=step))
               for step in range(0, minutes, 5))


def _slot_explained(clock, slot, minutes):
    """A gap slot is acceptable if the broker closed it or its bucket is partial."""
    if not _slot_open(clock, slot):
        return True
    minute = (slot.hour * 60 + slot.minute) // minutes * minutes
    start = slot.replace(hour=minute // 60, minute=minute % 60)
    return not _bucket_open(clock, start, minutes)


def _session_buckets(bars, minutes, count, clock):
    """Latest buckets where every gap is a broker-reported market closure."""
    grouped = consensus._aggregate(bars, minutes)
    if len(grouped) < count:
        return None
    recent = grouped[-count:]
    asof = bars[-1]['time'] + timedelta(minutes=5)
    minute = (asof.hour * 60 + asof.minute) // minutes * minutes
    end = asof.replace(hour=minute // 60, minute=minute % 60, second=0, microsecond=0)
    for _ in range(200):
        if _bucket_open(clock, end - timedelta(minutes=minutes), minutes):
            break
        end -= timedelta(minutes=minutes)
    else:
        return None
    if recent[-1]['time'] != end - timedelta(minutes=minutes):
        return None
    for earlier, later in zip(recent, recent[1:]):
        slot = earlier['time'] + timedelta(minutes=minutes)
        while slot < later['time']:
            if not _slot_explained(clock, slot, minutes):
                return None
            slot += timedelta(minutes=5)
    return recent


def history_diagnostics(bars, clock=None):
    """Report recent UTC gaps and complete-bucket runs; diagnostics only."""
    gaps = []
    for previous, current in zip(bars, bars[1:]):
        delta = current['time'] - previous['time']
        if delta != timedelta(minutes=5):
            gaps.append({'after_utc': previous['time'].isoformat(),
                         'next_utc': current['time'].isoformat(),
                         'missing_minutes': int((delta - timedelta(minutes=5)).total_seconds() / 60)})
    runs = {}
    for minutes, label in ((15, 'M15'), (60, 'H1'), (240, 'H4')):
        grouped = consensus._aggregate(bars, minutes) if bars else []
        run = 0
        if grouped:
            asof = bars[-1]['time'] + timedelta(minutes=5)
            minute = (asof.hour * 60 + asof.minute) // minutes * minutes
            end = asof.replace(hour=minute // 60, minute=minute % 60, second=0, microsecond=0)
            for _ in range(200):
                if clock is None or _bucket_open(clock, end - timedelta(minutes=minutes), minutes):
                    break
                end -= timedelta(minutes=minutes)
            expected = end - timedelta(minutes=minutes)
            for b in reversed(grouped):
                if b['time'] != expected:
                    break
                run += 1
                expected -= timedelta(minutes=minutes)
                if clock is not None:
                    while not _bucket_open(clock, expected, minutes) and run < 200:
                        expected -= timedelta(minutes=minutes)
        closed = 0
        if clock is not None and grouped:
            closed = sum(1 for b in grouped if _bucket_open(clock, b['time'], minutes))
        runs[label] = {'complete_buckets': len(grouped), 'broker_open_buckets': closed,
                       'latest_contiguous': run}
    return {'m5_bars': len(bars), 'broker_sessions': clock is not None,
            'recent_gaps': gaps[-8:], 'timeframes': runs}


def _atr_ratio(bars):
    # Match the existing system's simple ATR(14) convention; include current
    # closed ATR in its 20-value average, requiring 34 contiguous candles.
    atrs = [entries._atr(bars[i-14:i+1], 14) for i in range(14, 34)]
    if any(a is None or not isfinite(a) or a <= 0 for a in atrs):
        return None
    average = mean(atrs)
    return atrs[-1], average, atrs[-1] / average


def _adx(bars, period=14):
    """Wilder ADX; needs 2*period candles, returns None for flat markets."""
    if len(bars) < 2 * period:
        return None
    trs, plus, minus = [], [], []
    for prev, curr in zip(bars, bars[1:]):
        up, down = curr['high'] - prev['high'], prev['low'] - curr['low']
        plus.append(up if up > down and up > 0 else 0.0)
        minus.append(down if down > up and down > 0 else 0.0)
        trs.append(max(curr['high'] - curr['low'], abs(curr['high'] - prev['close']), abs(curr['low'] - prev['close'])))
    tr, p, m = sum(trs[:period]), sum(plus[:period]), sum(minus[:period])
    dx = []
    for i in range(period - 1, len(trs)):
        if i >= period:
            tr, p, m = tr - tr / period + trs[i], p - p / period + plus[i], m - m / period + minus[i]
        if tr <= 0:
            return None
        pi, mi = 100 * p / tr, 100 * m / tr
        dx.append(100 * abs(pi - mi) / (pi + mi) if pi + mi else 0.0)
    if len(dx) < period:
        return None
    adx = mean(dx[:period])
    for value in dx[period:]:
        adx = (adx * (period - 1) + value) / period
    return adx


def evaluate(bars, status, news, mode, now=None, max_spread_points=75.0,
             spread_median_multiple=1.5, sessions=None):
    """Return five explicit checks, defaulting to UNFAVORABLE on uncertainty.

    news is a separately validated calendar snapshot with UTC-aware timestamps
    and declared coverage; it is never assumed clear merely because absent.
    sessions is optional broker weekly quote metadata; when absent or malformed
    the strict contiguous-history rules apply instead of any guessed closure.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError('now must be timezone-aware')
    now = now.astimezone(timezone.utc)
    clock = _session_clock(sessions)
    checks = {}
    live = bool(bars and status.get('active') and status.get('connected') and
                status.get('quote_fresh') and not status.get('market_data_stale') and
                isinstance(status.get('received_age_seconds'), (int, float)) and
                isinstance(status.get('quote_age_seconds'), (int, float)) and
                0 <= status['received_age_seconds'] <= 45 and 0 <= status['quote_age_seconds'] <= 45)
    point, bid, ask = status.get('point_size'), status.get('bid'), status.get('ask')
    try:
        if not live or not all(isfinite(float(x)) for x in
                               (point, bid, ask, max_spread_points, spread_median_multiple)):
            raise ValueError
        if (point <= 0 or bid <= 0 or ask < bid or max_spread_points <= 0
                or spread_median_multiple < 1 or len(bars) < 21):
            raise ValueError
        historical = [float(b['spread']) / point for b in bars[-21:-1]]
        if any(not isfinite(x) or x < 0 for x in historical):
            raise ValueError
        med = median(historical)
        if med <= 0:
            raise ValueError
        points = (ask - bid) / point
        allowance = min(max_spread_points, spread_median_multiple * med)
        checks['spread'] = _check(points <= allowance,
            f'Spread {points:.2f} points; absolute cap {max_spread_points:.2f}; '
            f'20-bar median {med:.2f}; median limit {spread_median_multiple:.2f}x',
            points=points, median_points=med, limit_points=max_spread_points,
            median_multiple=spread_median_multiple, allowance_points=allowance)
    except (ValueError, TypeError, KeyError, OverflowError):
        checks['spread'] = _check(False, 'Fresh quote, broker point size or rolling spread history unavailable.')

    checks['news'] = _news_check(news, now)
    window = now.weekday() < 5 and 7 <= now.hour < 17
    checks['session'] = _check(window, f'{now:%a %H:%M} UTC; permitted Monday–Friday 07:00–17:00 UTC (fixed, not DST-adjusted).')
    values = []
    for minutes in (15, 60):
        bucket = _recent_buckets(bars, minutes, 34, clock) if live else None
        ratio = _atr_ratio(bucket) if bucket else None
        values.append(ratio)
    if all(v is not None for v in values):
        checks['volatility'] = _check(all(.6 <= v[2] <= 2.2 for v in values),
            f'M15 ATR {values[0][0]:.3f}, ratio {values[0][2]:.2f}; H1 ATR {values[1][0]:.3f}, ratio {values[1][2]:.2f}; allowed 0.60–2.20.',
            m15_atr=values[0][0], m15_ratio=values[0][2], h1_atr=values[1][0], h1_ratio=values[1][2])
    else:
        reason = ('Need 34 current closed M15 and H1 candles with nonzero ATR; '
                  + ('broker gaps were not all reported as closures.' if clock else
                     'broker session metadata is unavailable, so history must be strictly contiguous.'))
        checks['volatility'] = _check(False, reason)

    h1 = _recent_buckets(bars, 60, 50, clock) if live else None
    h4 = _recent_buckets(bars, 240, 20, clock) if live else None
    if h1 and h4:
        adx = _adx(h1)
        h1c, h4c = [b['close'] for b in h1], [b['close'] for b in h4]
        f1, s1 = consensus._ema(h1c, 20), consensus._ema(h1c, 50)
        f4, s4 = consensus._ema(h4c, 8), consensus._ema(h4c, 20)
        trend1 = 'bullish' if h1c[-1] > f1 > s1 else 'bearish' if h1c[-1] < f1 < s1 else 'neutral'
        trend4 = 'bullish' if h4c[-1] > f4 > s4 else 'bearish' if h4c[-1] < f4 < s4 else 'neutral'
        # Trend and range styles are distinct; unknown and transition modes wait.
        trend_ok = adx is not None and adx > 20 and ((mode == 'trend-long' and trend1 == trend4 == 'bullish') or (mode == 'trend-short' and trend1 == trend4 == 'bearish'))
        range_ok = adx is not None and adx <= 20 and mode == 'mean-reversion' and trend1 == 'neutral'
        checks['regime'] = _check(trend_ok or range_ok, f'Mode {mode or "unknown"}; H1 {trend1}, H4 {trend4}; H1 ADX {adx:.1f}.' if adx is not None else 'H1 ADX unavailable.',
                                  h1_bias=trend1, h4_bias=trend4, h1_adx=adx, mode=mode)
    else:
        checks['regime'] = _check(False, 'Need 50 current H1 and 20 current H4 candles; '
                                  + ('history contains gaps the broker did not report as closures.' if clock else
                                     'missing or gapped history and no broker session metadata.'))
    return {'state': 'FAVORABLE' if all(c['ok'] for c in checks.values()) else 'UNFAVORABLE',
            'live': live,
            'checks': checks, 'broker_sessions': clock is not None,
            'data_quality': history_diagnostics(bars, clock), 'asof_utc': now.isoformat(),
            'disclaimer': 'Heuristic filters only; not trade approval, risk verification or a profitability guarantee.'}


NAMED_EVENTS = ('cpi', 'consumer price', 'non-farm', 'nonfarm', 'nfp', 'fomc',
                'federal funds rate', 'interest rate decision', 'ppi',
                'producer price', 'retail sales', 'fed chair', 'powell')


def _event_blocks(event):
    """Block only the named major USD releases, by provider event name.

    Provider importance labels and names are not guaranteed consistent, so a
    renamed release can be missed; this is a heuristic filter, not a guarantee.
    """
    name = event['name'].lower()
    return any(term in name for term in NAMED_EVENTS)


def _news_check(news, now):
    try:
        if not isinstance(news, dict) or news.get('complete') is not True:
            raise ValueError
        fetched, start, end = (datetime.fromisoformat(news[k]) for k in ('fetched_at', 'coverage_start', 'coverage_end'))
        if any(t.tzinfo is None or t.utcoffset() is None for t in (fetched, start, end)):
            raise ValueError
        if not 0 <= (now - fetched).total_seconds() <= 300 or start > now - timedelta(minutes=20) or end < now + timedelta(minutes=30):
            raise ValueError
        events = news['events']
        if not isinstance(events, list):
            raise ValueError
        blocked = []
        # Importance labels are recorded but not used: only names are matched.
        for event in events:
            if not isinstance(event, dict) or not isinstance(event.get('name'), str) or not event['name'].strip():
                raise ValueError
            if not _event_blocks(event):
                continue
            t = datetime.fromisoformat(event['time'])
            if t.tzinfo is None or t.utcoffset() is None or not start <= t <= end:
                raise ValueError
            if event.get('exact') is not True:
                # Unknown event time cannot safely establish a blackout window.
                if abs((t.astimezone(timezone.utc).date() - now.date()).days) <= 1:
                    blocked.append(f"{event['name']} (time uncertain)")
            elif t - timedelta(minutes=30) <= now <= t + timedelta(minutes=20):
                blocked.append(f"{event['name']} at {t.astimezone(timezone.utc):%H:%M UTC}")
        if blocked:
            return _check(False, 'USD news blackout: ' + '; '.join(blocked))
        return _check(True, 'No named major USD event in the blackout window; '
                            'other releases are ignored and coverage is not guaranteed.')
    except (KeyError, TypeError, ValueError, OverflowError):
        return _check(False, 'Automatic USD calendar unavailable, stale or incomplete.')
