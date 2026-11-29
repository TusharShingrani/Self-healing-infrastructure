"""Durable outcome memory: which repair actually fixed which fault here.

This is procedural learning from verified outcomes, not model training. The
planner uses it to stop leading with a repair that keeps failing in this
environment, and the dashboard shows the record that justified each choice.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time


class Memory:
    def __init__(self, path=':memory:'):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=10)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS outcomes(
                fault TEXT, action TEXT, attempts INTEGER, successes INTEGER,
                recovery_seconds REAL, PRIMARY KEY(fault, action));
            CREATE TABLE IF NOT EXISTS incidents(
                id INTEGER PRIMARY KEY, fault TEXT, subject TEXT, opened REAL,
                closed REAL, outcome TEXT, record TEXT);
        """)
        self.db.commit()

    def close(self):
        with self.lock:
            self.db.close()

    def record(self, fault, action, success, recovery_seconds=0.0):
        with self.lock:
            self.db.execute(
                'INSERT INTO outcomes VALUES(?,?,1,?,?) ON CONFLICT(fault,action) DO UPDATE SET '
                'attempts=attempts+1, successes=successes+excluded.successes, '
                'recovery_seconds=recovery_seconds+excluded.recovery_seconds',
                (fault, action, int(bool(success)), recovery_seconds if success else 0.0))
            self.db.commit()

    def stats(self, fault, action):
        with self.lock:
            row = self.db.execute('SELECT * FROM outcomes WHERE fault=? AND action=?', (fault, action)).fetchone()
        if not row:
            return {'attempts': 0, 'successes': 0, 'mean_recovery_s': None}
        mean = row['recovery_seconds'] / row['successes'] if row['successes'] else None
        return {'attempts': row['attempts'], 'successes': row['successes'],
                'mean_recovery_s': round(mean, 1) if mean is not None else None}

    def unreliable(self, fault, action):
        """At least two attempts and fewer than half verified."""
        s = self.stats(fault, action)
        return s['attempts'] >= 2 and s['successes'] * 2 < s['attempts']

    def close_incident(self, incident):
        with self.lock:
            self.db.execute('INSERT OR REPLACE INTO incidents VALUES(?,?,?,?,?,?,?)', (
                incident['id'], incident['fault'], incident['subject'], incident['opened'],
                time.time(), incident['state'], json.dumps(incident, default=str)))
            self.db.commit()

    def next_incident_id(self):
        with self.lock:
            return (self.db.execute('SELECT COALESCE(MAX(id),0) FROM incidents').fetchone()[0] or 0) + 1

    def table(self):
        with self.lock:
            rows = self.db.execute('SELECT * FROM outcomes ORDER BY fault, action').fetchall()
        return [dict(r) for r in rows]

    def history(self, limit=50):
        with self.lock:
            rows = self.db.execute('SELECT id,fault,subject,opened,closed,outcome FROM incidents '
                                   'ORDER BY closed DESC LIMIT ?', (limit,)).fetchall()
        return [dict(r) for r in rows]
