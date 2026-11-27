"""PostgreSQL market inputs for the Intraday2 simulator."""
from core.research import postgres_store as pg, store
from fastapi import HTTPException


def require_database():
    if not store.database_enabled():
        raise HTTPException(503, 'Intraday2 requires the Trader PostgreSQL database.')


def universe():
    return {item['symbol']: item for item in store.read('universes/nifty50', {}).get('instruments', [])}


@pg.session
def coverage(items):
    rows = pg.connection().execute(
        """SELECT isin,min(session),max(session) FROM trader.intraday_sessions
           WHERE namespace=%s AND interval_minutes=1 AND isin=ANY(%s) AND candle_count>0
           GROUP BY isin""",
        (pg.namespace(), [item['isin'] for item in items.values()]),
    ).fetchall()
    return {isin: (start, end) for isin, start, end in rows}


@pg.session
def sessions(isin, start, end):
    return pg.connection().execute(
        """SELECT session,bars FROM trader.intraday_sessions
           WHERE namespace=%s AND interval_minutes=1 AND isin=%s AND session BETWEEN %s AND %s AND candle_count>0
           ORDER BY session""", (pg.namespace(), isin, start, end),
    ).fetchall()
