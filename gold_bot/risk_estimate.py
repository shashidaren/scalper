"""Indicative broker-volume arithmetic; not an order or a risk verification.

The caller must authenticate access and ensure all inputs come from the same
fresh snapshot. MT5 one-tick estimates may not scale linearly to the stop.
"""
from decimal import Decimal, InvalidOperation, ROUND_FLOOR

# Conservative ceiling, independent of the broker maximum and risk budget.
MAX_LOTS = Decimal("0.01")


def estimate(snapshot: dict, side: str, quote: float, stop: float, percent: float) -> dict:
    """Estimate volume at an executable-side quote using an explicit equity %.

    No minimum lot is rounded up, and failure never returns a suggested size.
    Does not cover margin, commission, slippage, gaps or changing conversion.
    """
    try:
        d = lambda x: Decimal(str(x))
        equity, pct = d(snapshot['equity']), d(percent)
        minimum, maximum, step = (d(snapshot[k]) for k in ('volume_min', 'volume_max', 'volume_step'))
        tick = d(snapshot['tick_size'])
        loss = d(snapshot['buy_loss_per_tick_min_lot' if side == 'long' else 'sell_loss_per_tick_min_lot'])
        quote, stop = d(quote), d(stop)
        vals = (equity, pct, minimum, maximum, step, tick, loss, quote, stop)
        if side not in ('long', 'short') or any(not x.is_finite() or x <= 0 for x in vals):
            raise ValueError
        if pct > 5 or minimum > maximum or step > minimum or minimum % step:
            raise ValueError
        if minimum > MAX_LOTS:
            return {'ok': False, 'reason': 'Broker minimum lot exceeds the 0.01-lot cap. Stand aside.'}
        distance = quote - stop if side == 'long' else stop - quote
        if distance <= 0:
            raise ValueError
        budget = equity * pct / 100
        loss_per_lot = distance / tick * loss / minimum
        steps = (min(maximum, MAX_LOTS, budget / loss_per_lot) / step).to_integral_value(rounding=ROUND_FLOOR)
        lots = steps * step
        if lots < minimum or lots > maximum or lots * loss_per_lot > budget:
            return {'ok': False, 'reason': 'Broker minimum lot exceeds the estimated risk budget.'}
        return {'ok': True, 'lots': str(lots), 'estimated_loss': str(lots * loss_per_lot),
                'budget': str(budget), 'currency': snapshot['currency'], 'basis': 'equity',
                'risk_percent': str(pct), 'max_lots': str(MAX_LOTS), 'entry_quote': str(quote), 'stop': str(stop)}
    except (KeyError, TypeError, ValueError, InvalidOperation, ZeroDivisionError, ArithmeticError):
        return {'ok': False, 'reason': 'Account, broker, quote, stop or risk settings are invalid.'}
