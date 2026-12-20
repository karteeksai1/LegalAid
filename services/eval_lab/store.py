import json
import sqlite3
from pathlib import Path

class Store:
    def __init__(self, path):
        self.path = Path(path); self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS records (id TEXT PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL)')
    def connect(self):
        db=sqlite3.connect(self.path, timeout=10); db.execute('PRAGMA journal_mode=WAL'); return db
    def save(self, kind, item):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO records VALUES (?,?,?)',(item['id'],kind,json.dumps(item)))
    def get(self, key):
        with self.connect() as db: r=db.execute('SELECT payload FROM records WHERE id=?',(key,)).fetchone()
        return json.loads(r[0]) if r else None
    def list(self, kind):
        with self.connect() as db: rows=db.execute('SELECT payload FROM records WHERE kind=? ORDER BY rowid DESC',(kind,)).fetchall()
        return [json.loads(r[0]) for r in rows]
    def recover(self):
        for kind in ('run','index'):
            for item in self.list(kind):
                if item['status'] in ('running','queued'):
                    item.update(status='interrupted',error='Service restarted before completion'); self.save(kind,item)
