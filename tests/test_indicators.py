"""Testes dos indicadores de tendência e do filtro de direção."""

from __future__ import annotations

import pytest

from backend.market import trend
from backend.market.indicators import adx, donchian, ichimoku, macd, supertrend, supertrend_line


def series(direction: int, n: int = 300) -> tuple[list[float], list[float], list[float]]:
    base = 300.0 if direction < 0 else 100.0  # mantém preços positivos
    closes = [base + direction * i * 0.5 for i in range(n)]
    highs = [c + 0.2 for c in closes]
    lows = [c - 0.2 for c in closes]
    return highs, lows, closes


def test_macd_uptrend_positive():
    _h, _l, closes = series(1)
    line, sig, hist = macd(closes)
    assert line[-1] > sig[-1]
    assert hist[-1] > 0


def test_macd_downtrend_negative():
    _h, _l, closes = series(-1)
    line, sig, hist = macd(closes)
    assert line[-1] < sig[-1]
    assert hist[-1] < 0


def test_adx_di_direction():
    highs, lows, closes = series(1)
    a, pdi, mdi = adx(highs, lows, closes)
    assert a[-1] > 20
    assert pdi[-1] > mdi[-1]

    highs, lows, closes = series(-1)
    a, pdi, mdi = adx(highs, lows, closes)
    assert a[-1] > 20
    assert mdi[-1] > pdi[-1]


def test_supertrend_direction():
    highs, lows, closes = series(1)
    assert supertrend(highs, lows, closes)[-1] == 1
    highs, lows, closes = series(-1)
    assert supertrend(highs, lows, closes)[-1] == -1


def test_donchian_channel_bounds():
    highs = [10.0] * 30
    lows = [5.0] * 30
    hi, lo = donchian(highs, lows, 20)
    assert hi[-1] == pytest.approx(10.0)
    assert lo[-1] == pytest.approx(5.0)


def test_ichimoku_shifted_values():
    highs, lows, closes = series(1, 200)
    tenkan, kijun, span_a, span_b = ichimoku(highs, lows)
    assert tenkan[-1] > 0 and kijun[-1] > 0
    assert span_a[-1] > 0 and span_b[-1] > 0


@pytest.mark.parametrize("indicator", list(trend.TREND_INDICATORS))
def test_trend_signal_matches_direction(indicator: str):
    for direction, expected in ((1, 1), (-1, -1)):
        highs, lows, closes = series(direction)
        td = trend.prepare(highs, lows, closes)
        assert trend.signal(td, len(closes) - 1, indicator) == expected


def test_trend_signal_flat_is_neutral():
    closes = [100.0] * 300
    highs = [100.2] * 300
    lows = [99.8] * 300
    td = trend.prepare(highs, lows, closes)
    for indicator in ("ema", "macd", "adx", "donchian"):
        assert trend.signal(td, 299, indicator) == 0


def test_supertrend_line_bands():
    highs, lows, closes = series(1)
    direction, line = supertrend_line(highs, lows, closes)
    assert direction[-1] == 1
    assert line[-1] < closes[-1]  # stop abaixo do preço em tendência de alta

    highs, lows, closes = series(-1)
    direction, line = supertrend_line(highs, lows, closes)
    assert direction[-1] == -1
    assert line[-1] > closes[-1]  # stop acima do preço em tendência de baixa
