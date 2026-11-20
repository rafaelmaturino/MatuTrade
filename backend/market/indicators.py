"""Indicadores técnicos puros (sem dependências externas)."""

from __future__ import annotations


def ema(values: list[float], period: int) -> list[float]:
    if not values or period <= 0:
        return []
    k = 2.0 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def sma(values: list[float], period: int) -> list[float]:
    if not values or period <= 0:
        return []
    out: list[float] = []
    acc = 0.0
    for i, v in enumerate(values):
        acc += v
        if i >= period:
            acc -= values[i - period]
        out.append(acc / min(i + 1, period))
    return out


def rsi(values: list[float], period: int = 14) -> list[float]:
    """RSI de Wilder. Retorna lista com mesmo tamanho (primeiros = 50)."""
    n = len(values)
    if n < 2 or period <= 0:
        return [50.0] * n
    out = [50.0] * n
    gains = 0.0
    losses = 0.0
    for i in range(1, min(period + 1, n)):
        delta = values[i] - values[i - 1]
        gains += max(delta, 0.0)
        losses += max(-delta, 0.0)
    avg_gain = gains / period
    avg_loss = losses / period
    out[period] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1 + avg_gain / avg_loss)
    for i in range(period + 1, n):
        delta = values[i] - values[i - 1]
        gain = max(delta, 0.0)
        loss = max(-delta, 0.0)
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        out[i] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1 + avg_gain / avg_loss)
    return out


def atr(highs: list[float], lows: list[float], closes: list[float], period: int = 14) -> list[float]:
    n = len(closes)
    if n == 0:
        return []
    trs = [highs[0] - lows[0]]
    for i in range(1, n):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        trs.append(tr)
    return sma(trs, period)


def last(values: list[float], default: float = 0.0) -> float:
    return values[-1] if values else default


def macd(
    values: list[float], fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[list[float], list[float], list[float]]:
    """MACD: (linha, sinal, histograma)."""
    if not values:
        return [], [], []
    ef = ema(values, fast)
    es = ema(values, slow)
    line = [a - b for a, b in zip(ef, es, strict=False)]
    sig = ema(line, signal)
    hist = [a - b for a, b in zip(line, sig, strict=False)]
    return line, sig, hist


def adx(
    highs: list[float], lows: list[float], closes: list[float], period: int = 14
) -> tuple[list[float], list[float], list[float]]:
    """ADX de Wilder com +DI e -DI."""
    n = len(closes)
    out_adx = [0.0] * n
    pdi = [0.0] * n
    mdi = [0.0] * n
    if n < period * 2 + 2:
        return out_adx, pdi, mdi

    plus_dm = [0.0] * n
    minus_dm = [0.0] * n
    tr = [0.0] * n
    for i in range(1, n):
        up = highs[i] - highs[i - 1]
        down = lows[i - 1] - lows[i]
        plus_dm[i] = up if (up > down and up > 0) else 0.0
        minus_dm[i] = down if (down > up and down > 0) else 0.0
        tr[i] = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))

    def wilder(x: list[float]) -> list[float]:
        acc_out = [0.0] * n
        acc = sum(x[1 : period + 1])
        acc_out[period] = acc
        for i in range(period + 1, n):
            acc = acc - acc / period + x[i]
            acc_out[i] = acc
        return acc_out

    tr_s = wilder(tr)
    pdm = wilder(plus_dm)
    mdm = wilder(minus_dm)
    dx = [0.0] * n
    for i in range(n):
        if tr_s[i] > 0:
            pdi[i] = 100.0 * pdm[i] / tr_s[i]
            mdi[i] = 100.0 * mdm[i] / tr_s[i]
        denom = pdi[i] + mdi[i]
        dx[i] = 100.0 * abs(pdi[i] - mdi[i]) / denom if denom > 0 else 0.0

    start = period * 2
    acc = sum(dx[period + 1 : start + 1]) / period
    out_adx[start] = acc
    for i in range(start + 1, n):
        acc = (acc * (period - 1) + dx[i]) / period
        out_adx[i] = acc
    return out_adx, pdi, mdi


def supertrend_line(
    highs: list[float], lows: list[float], closes: list[float], period: int = 10, multiplier: float = 3.0
) -> tuple[list[int], list[float]]:
    """Supertrend: (direções, linha). 1 = alta (linha abaixo do preço),
    -1 = baixa (linha acima do preço)."""
    n = len(closes)
    if n == 0:
        return [], []
    atr_vals = atr(highs, lows, closes, period)
    direction = [1] * n
    support = [0.0] * n      # banda que sustenta a tendência de alta
    resistance = [0.0] * n   # banda que resiste na tendência de baixa
    for i in range(n):
        hl2 = (highs[i] + lows[i]) / 2.0
        basic_support = hl2 - multiplier * atr_vals[i]
        basic_resistance = hl2 + multiplier * atr_vals[i]
        if i == 0:
            support[i], resistance[i] = basic_support, basic_resistance
            direction[i] = 1
            continue
        support[i] = max(basic_support, support[i - 1]) if closes[i - 1] > support[i - 1] else basic_support
        resistance[i] = (
            min(basic_resistance, resistance[i - 1]) if closes[i - 1] < resistance[i - 1] else basic_resistance
        )
        if closes[i] > resistance[i - 1]:
            direction[i] = 1
        elif closes[i] < support[i - 1]:
            direction[i] = -1
        else:
            direction[i] = direction[i - 1]
    line = [support[i] if direction[i] > 0 else resistance[i] for i in range(n)]
    return direction, line


def supertrend(
    highs: list[float], lows: list[float], closes: list[float], period: int = 10, multiplier: float = 3.0
) -> list[int]:
    """Apenas a direção do Supertrend (1 = alta, -1 = baixa)."""
    return supertrend_line(highs, lows, closes, period, multiplier)[0]


def donchian(highs: list[float], lows: list[float], period: int = 20) -> tuple[list[float], list[float]]:
    """Canal de Donchian usando as `period` barras anteriores (sem lookahead)."""
    n = len(highs)
    upper = [0.0] * n
    lower = [0.0] * n
    for i in range(n):
        start = max(0, i - period)
        upper[i] = max(highs[start:i]) if i > start else highs[i]
        lower[i] = min(lows[start:i]) if i > start else lows[i]
    return upper, lower


def ichimoku(
    highs: list[float],
    lows: list[float],
    tenkan_p: int = 9,
    kijun_p: int = 26,
    senkou_b_p: int = 52,
    shift: int = 26,
) -> tuple[list[float], list[float], list[float], list[float]]:
    """Ichimoku: (tenkan, kijun, senkou_a, senkou_b) já deslocados para o gráfico."""
    n = len(highs)

    def mid(p: int) -> list[float]:
        out = [0.0] * n
        for i in range(n):
            start = max(0, i - p + 1)
            out[i] = (max(highs[start : i + 1]) + min(lows[start : i + 1])) / 2.0
        return out

    tenkan = mid(tenkan_p)
    kijun = mid(kijun_p)
    raw_a = [(tenkan[i] + kijun[i]) / 2.0 for i in range(n)]
    raw_b = mid(senkou_b_p)
    span_a = [0.0] * n
    span_b = [0.0] * n
    for i in range(n - shift):
        span_a[i + shift] = raw_a[i]
        span_b[i + shift] = raw_b[i]
    return tenkan, kijun, span_a, span_b
