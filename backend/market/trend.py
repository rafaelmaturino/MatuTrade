"""Filtros de tendência: EMA, MACD, ADX/DI, Supertrend, Ichimoku e Donchian."""

from __future__ import annotations

from dataclasses import dataclass

from .indicators import adx, donchian, ema, ichimoku, macd, supertrend

TREND_INDICATORS = ("ema", "macd", "adx", "supertrend", "ichimoku", "donchian")


@dataclass
class TrendData:
    closes: list[float]
    ema_fast: list[float]
    ema_slow: list[float]
    macd_line: list[float]
    macd_signal: list[float]
    macd_hist: list[float]
    adx: list[float]
    plus_di: list[float]
    minus_di: list[float]
    st_dir: list[int]
    tenkan: list[float]
    kijun: list[float]
    span_a: list[float]
    span_b: list[float]
    don_hi: list[float]
    don_lo: list[float]


def prepare(highs: list[float], lows: list[float], closes: list[float]) -> TrendData:
    m_line, m_sig, m_hist = macd(closes)
    adx_vals, pdi, mdi = adx(highs, lows, closes)
    st_dir = supertrend(highs, lows, closes)
    tenkan, kijun, span_a, span_b = ichimoku(highs, lows)
    don_hi, don_lo = donchian(highs, lows)
    slow = ema(closes, 200) if len(closes) >= 200 else ema(closes, 100)
    return TrendData(
        closes=closes,
        ema_fast=ema(closes, 50),
        ema_slow=slow,
        macd_line=m_line,
        macd_signal=m_sig,
        macd_hist=m_hist,
        adx=adx_vals,
        plus_di=pdi,
        minus_di=mdi,
        st_dir=st_dir,
        tenkan=tenkan,
        kijun=kijun,
        span_a=span_a,
        span_b=span_b,
        don_hi=don_hi,
        don_lo=don_lo,
    )


def signal(td: TrendData, i: int, name: str = "ema", adx_min: float = 25.0) -> int:
    """Retorna 1 (comprado), -1 (vendido) ou 0 (sem tendência definida)."""
    if i < 1 or i >= len(td.closes):
        return 0
    close = td.closes[i]

    if name == "ema":
        fast, slow = td.ema_fast[i], td.ema_slow[i]
        if fast > slow and close > fast:
            return 1
        if fast < slow and close < fast:
            return -1
        return 0

    if name == "macd":
        if td.macd_line[i] > td.macd_signal[i] and td.macd_hist[i] > 0:
            return 1
        if td.macd_line[i] < td.macd_signal[i] and td.macd_hist[i] < 0:
            return -1
        return 0

    if name == "adx":
        if td.adx[i] >= adx_min and td.plus_di[i] > td.minus_di[i]:
            return 1
        if td.adx[i] >= adx_min and td.minus_di[i] > td.plus_di[i]:
            return -1
        return 0

    if name == "supertrend":
        return td.st_dir[i] if i < len(td.st_dir) else 0

    if name == "ichimoku":
        a, b = td.span_a[i], td.span_b[i]
        if a <= 0 or b <= 0:
            return 0
        top, bottom = max(a, b), min(a, b)
        if close > top and td.tenkan[i] > td.kijun[i]:
            return 1
        if close < bottom and td.tenkan[i] < td.kijun[i]:
            return -1
        return 0

    if name == "donchian":
        if td.don_hi[i] > 0 and close > td.don_hi[i]:
            return 1
        if td.don_lo[i] > 0 and close < td.don_lo[i]:
            return -1
        return 0

    return 0
