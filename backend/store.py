"""Persistência em SQLite (deals, trades, equity, eventos)."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from pathlib import Path

from .models import Deal, StatsSnapshot, TradeRecord

log = logging.getLogger("robodca.store")

SCHEMA = """
CREATE TABLE IF NOT EXISTS deals (
    id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    status TEXT NOT NULL,
    mode TEXT,
    payload TEXT NOT NULL,
    opened_at TEXT,
    closed_at TEXT,
    pnl REAL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_deals_status ON deals(status);
CREATE INDEX IF NOT EXISTS idx_deals_symbol ON deals(symbol);

CREATE TABLE IF NOT EXISTS trades (
    id TEXT PRIMARY KEY,
    deal_id TEXT,
    symbol TEXT,
    side TEXT,
    mode TEXT,
    kind TEXT,
    price REAL,
    qty REAL,
    usd REAL,
    fee REAL,
    pnl REAL,
    ts TEXT
);
CREATE INDEX IF NOT EXISTS idx_trades_ts ON trades(ts);

CREATE TABLE IF NOT EXISTS equity (
    ts TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'paper',
    equity REAL,
    balance REAL,
    unrealized REAL,
    realized REAL,
    exposure REAL,
    PRIMARY KEY (ts, mode)
);

CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT
);
"""

class Store:
    def __init__(self, db_path: str):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=10)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._migrate()
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.commit()

    def _migrate(self) -> None:
        """Adiciona colunas novas em bancos criados por versões anteriores."""
        for table, column in (("deals", "mode"), ("trades", "mode"), ("equity", "mode")):
            cols = {row[1] for row in self._conn.execute(f"PRAGMA table_info({table})")}
            if column not in cols:
                self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} TEXT")
                log.info("Migração: coluna %s.%s criada", table, column)
        # equity precisa de chave composta (ts, mode) para não colidir entre modos
        info = {row[1]: row[5] for row in self._conn.execute("PRAGMA table_info(equity)")}
        if info and info.get("mode", 0) == 0:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS equity_new (
                    ts TEXT NOT NULL,
                    mode TEXT NOT NULL DEFAULT 'legacy',
                    equity REAL, balance REAL, unrealized REAL, realized REAL, exposure REAL,
                    PRIMARY KEY (ts, mode)
                );
                INSERT OR REPLACE INTO equity_new (ts, mode, equity, balance, unrealized, realized, exposure)
                    SELECT ts, COALESCE(mode, 'legacy'), equity, balance, unrealized, realized, exposure
                    FROM equity;
                DROP TABLE equity;
                ALTER TABLE equity_new RENAME TO equity;
                """
            )
            log.info("Migração: equity com chave composta (ts, mode)")
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------ deals
    def save_deal(self, deal: Deal) -> None:
        payload = deal.model_dump_json()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO deals (id, symbol, side, status, mode, payload, opened_at, closed_at, pnl)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    status=excluded.status, payload=excluded.payload,
                    closed_at=excluded.closed_at, pnl=excluded.pnl
                """,
                (
                    deal.id,
                    deal.symbol,
                    deal.side,
                    deal.status,
                    deal.mode,
                    payload,
                    deal.opened_at,
                    deal.closed_at,
                    deal.realized_pnl,
                ),
            )
            self._conn.commit()

    def load_open_deals(self, mode: str | None = None) -> list[Deal]:
        with self._lock:
            if mode:
                rows = self._conn.execute(
                    "SELECT payload FROM deals WHERE status='open' AND mode=?", (mode,)
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT payload FROM deals WHERE status='open' AND mode IS NULL"
                ).fetchall()
        out: list[Deal] = []
        for r in rows:
            try:
                out.append(Deal.model_validate_json(r["payload"]))
            except Exception as exc:  # noqa: BLE001
                log.warning("Deal corrompido ignorado: %s", exc)
                continue
        return out

    def list_deals(self, limit: int = 50, status: str | None = None, mode: str | None = None) -> list[Deal]:
        with self._lock:
            if status and mode:
                rows = self._conn.execute(
                    "SELECT payload FROM deals WHERE status=? AND mode=? ORDER BY opened_at DESC LIMIT ?",
                    (status, mode, limit),
                ).fetchall()
            elif status:
                rows = self._conn.execute(
                    "SELECT payload FROM deals WHERE status=? ORDER BY opened_at DESC LIMIT ?",
                    (status, limit),
                ).fetchall()
            elif mode:
                rows = self._conn.execute(
                    "SELECT payload FROM deals WHERE mode=? ORDER BY opened_at DESC LIMIT ?",
                    (mode, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT payload FROM deals ORDER BY opened_at DESC LIMIT ?", (limit,)
                ).fetchall()
        out: list[Deal] = []
        for r in rows:
            try:
                out.append(Deal.model_validate_json(r["payload"]))
            except Exception as exc:  # noqa: BLE001
                log.warning("Deal corrompido ignorado: %s", exc)
                continue
        return out

    # ----------------------------------------------------------------- trades
    def add_trade(self, trade: TradeRecord) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO trades (id, deal_id, symbol, side, mode, kind, price, qty, usd, fee, pnl, ts)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    trade.id,
                    trade.deal_id,
                    trade.symbol,
                    trade.side,
                    trade.mode,
                    trade.kind,
                    trade.price,
                    trade.qty,
                    trade.usd,
                    trade.fee,
                    trade.pnl,
                    trade.ts,
                ),
            )
            self._conn.commit()

    def list_trades(self, limit: int = 100, symbol: str | None = None, mode: str | None = None) -> list[dict]:
        with self._lock:
            if symbol and mode:
                rows = self._conn.execute(
                    "SELECT * FROM trades WHERE symbol=? AND mode=? ORDER BY ts DESC LIMIT ?",
                    (symbol, mode, limit),
                ).fetchall()
            elif symbol:
                rows = self._conn.execute(
                    "SELECT * FROM trades WHERE symbol=? ORDER BY ts DESC LIMIT ?",
                    (symbol, limit),
                ).fetchall()
            elif mode:
                rows = self._conn.execute(
                    "SELECT * FROM trades WHERE mode=? ORDER BY ts DESC LIMIT ?",
                    (mode, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM trades ORDER BY ts DESC LIMIT ?", (limit,)
                ).fetchall()
        return [dict(r) for r in rows]

    # ----------------------------------------------------------------- equity
    def add_equity(
        self,
        equity: float,
        balance: float,
        unrealized: float,
        realized: float,
        exposure: float,
        ts: str | None = None,
        mode: str = "paper",
    ) -> None:
        ts = ts or time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO equity (ts, mode, equity, balance, unrealized, realized, exposure)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (ts, mode, equity, balance, unrealized, realized, exposure),
            )
            self._conn.commit()

    def equity_history(self, limit: int = 2000, mode: str | None = None) -> list[dict]:
        with self._lock:
            if mode:
                rows = self._conn.execute(
                    "SELECT * FROM equity WHERE mode=? ORDER BY ts DESC LIMIT ?", (mode, limit)
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM equity ORDER BY ts DESC LIMIT ?", (limit,)
                ).fetchall()
        return [dict(r) for r in reversed(rows)]

    # -------------------------------------------------------------------- kv
    def set_kv(self, key: str, value: dict) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)", (key, json.dumps(value))
            )
            self._conn.commit()

    def get_kv(self, key: str) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        if not row:
            return None
        try:
            return json.loads(row["value"])
        except json.JSONDecodeError:
            return None

    # ----------------------------------------------------------------- stats
    def stats(self, mode: str | None = None) -> StatsSnapshot:
        with self._lock:
            if mode:
                rows = self._conn.execute(
                    "SELECT symbol, status, pnl, closed_at, opened_at FROM deals WHERE status='closed' AND mode=?",
                    (mode,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT symbol, status, pnl, closed_at, opened_at FROM deals WHERE status='closed'"
                ).fetchall()
        wins = losses = 0
        gross_win = gross_loss = 0.0
        durations: list[float] = []
        best = worst = 0.0
        for r in rows:
            pnl = float(r["pnl"] or 0)
            if pnl > 0:
                wins += 1
                gross_win += pnl
            elif pnl < 0:
                losses += 1
                gross_loss += abs(pnl)
            best = max(best, pnl)
            worst = min(worst, pnl)
            if r["opened_at"] and r["closed_at"]:
                try:
                    from datetime import datetime

                    a = datetime.fromisoformat(str(r["opened_at"]))
                    b = datetime.fromisoformat(str(r["closed_at"]))
                    durations.append(max(0.0, (b - a).total_seconds()))
                except ValueError:
                    pass
        closed = wins + losses
        return StatsSnapshot(
            total_deals=closed,
            closed_deals=closed,
            wins=wins,
            losses=losses,
            win_rate=(wins / closed * 100) if closed else 0.0,
            profit_factor=(gross_win / gross_loss) if gross_loss > 0 else (gross_win if gross_win else 0.0),
            total_pnl=round(gross_win - gross_loss, 4),
            best_deal=round(best, 4),
            worst_deal=round(worst, 4),
            avg_duration_sec=round(sum(durations) / len(durations), 1) if durations else 0.0,
        )
