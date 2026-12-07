"""Storage: Postgres when DATABASE_URL is set (Supabase), else local SQLite."""
import os, sqlite3, threading

TABLES = [
    "create table if not exists tokens (ts double precision, mint text, symbol text, curve_pct double precision,"
    " top10_pct double precision, dev_pct double precision, passed int, reasons text)",
    "create table if not exists launches (mint text primary key, creator text, born double precision, died int)",
    "create table if not exists trades (id text primary key, mode text, mint text, symbol text,"
    " opened double precision, closed double precision, entry double precision, exit double precision,"
    " size_sol double precision, tokens double precision, proceeds_sol double precision, pnl_sol double precision,"
    " fees_sol double precision, took_half int, reason_in text, reason_out text, rule_broken int,"
    " curve_phase text, narrative_age text)",
    "create table if not exists settings (k text primary key, v text)",
    "create table if not exists narratives (ts double precision, data text)",
]


class DB:
    def __init__(self, url=None, path="zeroloss.db"):
        self.url, self.path, self.lock = url, path, threading.Lock()
        self._connect()
        for t in TABLES:
            self.run(t)

    def _connect(self):
        if self.url:
            import psycopg
            self.con = psycopg.connect(self.url, autocommit=True, prepare_threshold=None)  # None: pooler-safe
        else:
            self.con = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)

    def run(self, sql, args=()):
        if self.url:
            if args:  # with params psycopg reads %: escape literal ones (LIKE 'X%') before adding %s
                sql = sql.replace("%", "%%").replace("?", "%s")
            else:
                args = None  # no params: psycopg sends the SQL untouched
        with self.lock:
            try:
                cur = self.con.execute(sql, args)
            except Exception:
                if not self.url or not self.con.closed:
                    raise
                self._connect()  # Supabase pooler dropped an idle connection
                cur = self.con.execute(sql, args)
            return cur.fetchall() if cur.description else []

    def get(self, k, default=None):
        rows = self.run("select v from settings where k = ?", (k,))
        return rows[0][0] if rows else default

    def set(self, k, v):
        self.run("insert into settings (k, v) values (?, ?) on conflict (k) do update set v = excluded.v", (k, str(v)))


def connect(path):
    return DB(os.environ.get("DATABASE_URL"), path)
