"""SQLite archive. Ingestion uses milliseconds; query bounds use epoch seconds.

Mutations commit automatically unless inside ``with store.transaction():`` or
``with store:``. Those contexts commit/rollback but leave the connection open;
call close() explicitly. Source observations are append-only (including edits).
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import time
from urllib.parse import quote


def normalize_jid(value: str) -> str:
    """Normalize known equivalent address syntax; never infer phone/LID matches."""
    value = str(value or "").strip()
    if not value or "\x00" in value:
        raise ValueError("A nonempty WhatsApp identifier is required")
    if "@" not in value:
        return value
    local, domain = value.rsplit("@", 1)
    domain = domain.lower()
    if domain in {"c.us", "s.whatsapp.net"}:
        # Device suffixes refer to the same phone identity.
        local = re.sub(r":\d+$", "", local)
        domain = "s.whatsapp.net"
    if not local:
        raise ValueError("Invalid WhatsApp identifier")
    return f"{local}@{domain}"


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _bounds(limit, offset=0):
    limit, offset = int(limit), int(offset)
    if not 1 <= limit <= 500 or not 0 <= offset <= 10_000_000:
        raise ValueError("limit must be 1..500 and offset 0..10000000")
    return limit, offset


class ArchiveStore:
    def __init__(self, path, readonly=False, *, read_only=None):
        if read_only is not None:
            readonly = read_only
        self.path = str(path)
        self.readonly = bool(readonly)
        self._depth = 0
        self._source_authorities = {}
        if readonly:
            uri = f"file:{quote(str(Path(path).resolve()), safe='/')}?mode=ro"
            self.connection = sqlite3.connect(uri, uri=True, timeout=30)
            self.connection.execute("PRAGMA query_only=ON")
        else:
            if self.path != ":memory:":
                Path(path).parent.mkdir(parents=True, exist_ok=True)
            self.connection = sqlite3.connect(self.path, timeout=30)
        self.conn = self.connection
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.execute("PRAGMA busy_timeout=30000")

    def __enter__(self):
        if self._depth == 0 and not self.connection.in_transaction:
            self.connection.execute("BEGIN")
        self._depth += 1
        return self

    def __exit__(self, exc_type, exc, tb):
        self._depth -= 1
        if exc_type is not None:
            self.connection.rollback()
            self._source_authorities.clear()
        elif self._depth == 0:
            self.connection.commit()
        return False

    @contextmanager
    def transaction(self):
        # SAVEPOINT makes nested transaction failure independent and atomic.
        name = f"archive_batch_{self._depth}"
        self.connection.execute(f"SAVEPOINT {name}")
        self._depth += 1
        try:
            yield self
        except BaseException:
            self.connection.execute(f"ROLLBACK TO {name}")
            self._source_authorities.clear()
            self.connection.execute(f"RELEASE {name}")
            raise
        else:
            self.connection.execute(f"RELEASE {name}")
        finally:
            self._depth -= 1

    def commit(self):
        self.connection.commit()

    def close(self):
        self.connection.close()

    def _commit(self):
        if not self._depth:
            self.connection.commit()

    def init_schema(self):
        if self.readonly:
            raise ValueError("Cannot initialize a readonly archive")
        self.connection.executescript('''
        CREATE TABLE IF NOT EXISTS sources (
            id INTEGER PRIMARY KEY, kind TEXT NOT NULL, label TEXT NOT NULL,
            metadata_json TEXT NOT NULL DEFAULT '{}', created_at INTEGER NOT NULL,
            updated_at INTEGER NOT NULL, UNIQUE(kind,label));
        CREATE TABLE IF NOT EXISTS chats (
            account_id TEXT NOT NULL, chat_id TEXT NOT NULL, title TEXT,
            raw_json TEXT NOT NULL DEFAULT '{}', PRIMARY KEY(account_id,chat_id));
        CREATE TABLE IF NOT EXISTS aliases (
            account_id TEXT NOT NULL, alias TEXT NOT NULL, canonical TEXT NOT NULL,
            PRIMARY KEY(account_id,alias));
        CREATE TABLE IF NOT EXISTS participants (
            account_id TEXT NOT NULL, participant_id TEXT NOT NULL,
            PRIMARY KEY(account_id,participant_id));
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY, account_id TEXT NOT NULL, chat_id TEXT NOT NULL,
            identity_key TEXT NOT NULL, wa_id TEXT, from_me INTEGER NOT NULL,
            sender_id TEXT, timestamp_ms INTEGER NOT NULL, text TEXT NOT NULL DEFAULT '',
            message_type TEXT, quote_id TEXT, quote_text TEXT,
            media_json TEXT NOT NULL DEFAULT '{}', deleted INTEGER NOT NULL DEFAULT 0,
            first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL,
            UNIQUE(account_id,chat_id,from_me,identity_key));
        CREATE INDEX IF NOT EXISTS messages_chat_time ON messages(account_id,chat_id,timestamp_ms,id);
        CREATE INDEX IF NOT EXISTS messages_time ON messages(timestamp_ms,id);
        CREATE TABLE IF NOT EXISTS occurrences (
            id INTEGER PRIMARY KEY, message_id INTEGER NOT NULL REFERENCES messages(id),
            source_id INTEGER NOT NULL REFERENCES sources(id), source_row_id TEXT NOT NULL,
            raw_chat_id TEXT, raw_sender_id TEXT, record_json TEXT NOT NULL,
            content_hash TEXT NOT NULL, observed_at INTEGER NOT NULL,
            UNIQUE(message_id,source_id,source_row_id,content_hash));
        CREATE INDEX IF NOT EXISTS occurrences_message ON occurrences(message_id);
        CREATE INDEX IF NOT EXISTS occurrences_source_message ON occurrences(source_id,message_id);
        CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
            text, quote_text, content='messages', content_rowid='id', tokenize='unicode61');
        CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
            INSERT INTO messages_fts(rowid,text,quote_text) VALUES(new.id,new.text,new.quote_text);
        END;
        CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
            INSERT INTO messages_fts(messages_fts,rowid,text,quote_text)
            VALUES('delete',old.id,old.text,old.quote_text);
        END;
        CREATE TRIGGER IF NOT EXISTS messages_au AFTER UPDATE OF text,quote_text ON messages BEGIN
            INSERT INTO messages_fts(messages_fts,rowid,text,quote_text)
            VALUES('delete',old.id,old.text,old.quote_text);
            INSERT INTO messages_fts(rowid,text,quote_text) VALUES(new.id,new.text,new.quote_text);
        END;
        ''')
        columns = {r[1] for r in self.connection.execute('PRAGMA table_info(messages)')}
        for name in ('content_rank', 'content_version_ms', 'content_edited_ms'):
            if name not in columns:
                self.connection.execute(f'ALTER TABLE messages ADD COLUMN {name} INTEGER NOT NULL DEFAULT 0')
        self.connection.execute('PRAGMA user_version=2')
        self._commit()

    def register_source(self, kind, label, metadata=None):
        now = int(time.time())
        existing = self.connection.execute("SELECT id,metadata_json FROM sources WHERE kind=? AND label=?", (str(kind),str(label))).fetchone()
        merged = json.loads(existing['metadata_json']) if existing else {}
        merged.update(metadata or {})
        self.connection.execute('''INSERT INTO sources(kind,label,metadata_json,created_at,updated_at)
            VALUES(?,?,?,?,?) ON CONFLICT(kind,label) DO UPDATE SET
            metadata_json=excluded.metadata_json,updated_at=excluded.updated_at''', (str(kind),str(label),_json(merged),now,now))
        row = self.connection.execute("SELECT id FROM sources WHERE kind=? AND label=?",(str(kind),str(label))).fetchone()
        self._source_authorities.pop(row['id'],None)
        self._commit()
        return row['id']

    def canonicalize(self, account_id, jid):
        current = normalize_jid(jid)
        seen = set()
        while current not in seen:
            seen.add(current)
            row = self.connection.execute("SELECT canonical FROM aliases WHERE account_id=? AND alias=?", (str(account_id),current)).fetchone()
            if row is None:
                return current
            current = row['canonical']
        raise ValueError("Alias cycle")

    def upsert_chat(self, account_id, chat_id, title=None, raw=None):
        canonical = self.canonicalize(account_id,chat_id)
        self.connection.execute('''INSERT INTO chats(account_id,chat_id,title,raw_json) VALUES(?,?,?,?)
            ON CONFLICT(account_id,chat_id) DO UPDATE SET
            title=COALESCE(NULLIF(excluded.title,''),chats.title),
            raw_json=CASE WHEN excluded.raw_json='{}' THEN chats.raw_json ELSE excluded.raw_json END''',
            (str(account_id),canonical,title,_json(raw or {})))
        self._commit()
        return canonical

    def add_alias(self, account_id, alias, canonical):
        account_id = str(account_id)
        alias = normalize_jid(alias)
        canonical = self.canonicalize(account_id,canonical)
        if alias == canonical:
            return canonical
        old = self.connection.execute("SELECT canonical FROM aliases WHERE account_id=? AND alias=?",(account_id,alias)).fetchone()
        if old and self.canonicalize(account_id,old['canonical']) != canonical:
            raise ValueError("Refusing conflicting alias mapping")
        # Rekey existing observations as well, merging only equal message identities.
        with self.transaction():
            self.connection.execute("INSERT OR IGNORE INTO aliases VALUES(?,?,?)",(account_id,alias,canonical))
            self.connection.execute("UPDATE aliases SET canonical=? WHERE account_id=? AND canonical=?",(canonical,account_id,alias))
            oldchat = self.connection.execute("SELECT * FROM chats WHERE account_id=? AND chat_id=?",(account_id,alias)).fetchone()
            if oldchat:
                self.upsert_chat(account_id,canonical,oldchat['title'],json.loads(oldchat['raw_json']))
                self.connection.execute("DELETE FROM chats WHERE account_id=? AND chat_id=?",(account_id,alias))
            rows = self.connection.execute("SELECT * FROM messages WHERE account_id=? AND chat_id=?",(account_id,alias)).fetchall()
            for row in rows:
                target = self.connection.execute("SELECT * FROM messages WHERE account_id=? AND chat_id=? AND from_me=? AND identity_key=?",(account_id,canonical,row['from_me'],row['identity_key'])).fetchone()
                if target:
                    self._write_merged(target, dict(row), observation=False)
                    self.connection.execute('''UPDATE OR IGNORE occurrences SET message_id=? WHERE message_id=?''',(target['id'],row['id']))
                    self.connection.execute("DELETE FROM occurrences WHERE message_id=?",(row['id'],))
                    self.connection.execute("DELETE FROM messages WHERE id=?",(row['id'],))
                else:
                    self.connection.execute("UPDATE messages SET chat_id=? WHERE id=?",(canonical,row['id']))
            self.connection.execute("UPDATE messages SET sender_id=? WHERE account_id=? AND sender_id=?",(canonical,account_id,alias))
        return canonical

    def upsert_message(self, record, source_id):
        with self.transaction():
            return self._upsert_message(record, source_id)

    def _upsert_message(self, record, source_id):
        account = str(record.get('account_id') or '')
        if not account:
            raise ValueError("account_id is required")
        chat = self.canonicalize(account, record['chat_id'])
        wa_id = str(record.get('wa_id') or '').strip()
        source_row_value = record.get('source_row_id')
        source_row = '' if source_row_value is None else str(source_row_value)
        if not wa_id and not source_row:
            raise ValueError("A wa_id or stable source_row_id is required")
        identity = f"wa:{wa_id}" if wa_id else f"source:{int(source_id)}:{source_row}"
        timestamp = int(record.get('timestamp_ms') or 0)
        if timestamp < 0 or timestamp > 253402300799999:
            raise ValueError("timestamp_ms outside supported range")
        sender = self.canonicalize(account,record['sender_id']) if record.get('sender_id') else None
        now = int(time.time())
        self.upsert_chat(account,chat)
        if sender:
            self.connection.execute("INSERT OR IGNORE INTO participants VALUES(?,?)",(account,sender))
        rank, snapshot = self._source_authority(source_id)
        edited = int(record.get('edited_timestamp_ms') or 0)
        if edited < 0 or edited > 253402300799999:
            raise ValueError('edited_timestamp_ms outside supported range')
        incoming = dict(account_id=account,chat_id=chat,identity_key=identity,wa_id=wa_id or None,
            from_me=int(bool(record.get('from_me'))),sender_id=sender,timestamp_ms=timestamp,
            text=str(record.get('text') or ''),message_type=record.get('message_type'),
            quote_id=record.get('quote_id'),quote_text=record.get('quote_text'),
            media_json=_json(record.get('media') or {}),deleted=int(bool(record.get('deleted'))),
            first_seen=now,last_seen=now,content_rank=rank,content_version_ms=max(snapshot,edited),content_edited_ms=edited)
        existing = self.connection.execute('SELECT * FROM messages WHERE account_id=? AND chat_id=? AND from_me=? AND identity_key=?',
            (account,chat,incoming['from_me'],identity)).fetchone()
        if existing:
            self._write_merged(existing,incoming)
            mid = existing['id']
        else:
            columns = ','.join(incoming)
            placeholders = ','.join('?' for _ in incoming)
            cursor = self.connection.execute(f'INSERT INTO messages({columns}) VALUES({placeholders})',list(incoming.values()))
            mid = cursor.lastrowid
        payload = _json(record)
        self.connection.execute('''INSERT OR IGNORE INTO occurrences(message_id,source_id,source_row_id,
            raw_chat_id,raw_sender_id,record_json,content_hash,observed_at) VALUES(?,?,?,?,?,?,?,?)''',
            (mid,int(source_id),source_row,record.get('raw_chat_id') or record['chat_id'],record.get('raw_sender_id') or record.get('sender_id'),payload,hashlib.sha256(payload.encode()).hexdigest(),now))
        self._commit()
        return mid

    def _source_authority(self, source_id):
        source_id = int(source_id)
        if source_id not in self._source_authorities:
            source = self.connection.execute('SELECT kind,created_at,metadata_json FROM sources WHERE id=?',(source_id,)).fetchone()
            if source is None:
                raise sqlite3.IntegrityError('Unknown archive source')
            kind = source['kind'].lower()
            rank = 100 if kind.startswith(('android','phone','pixel')) else 20 if kind == 'waha' else 10
            metadata = json.loads(source['metadata_json'])
            snapshot = int(metadata.get('snapshot_timestamp_ms') or source['created_at']*1000) if rank == 100 else 0
            self._source_authorities[source_id] = (rank,snapshot)
        return self._source_authorities[source_id]

    @staticmethod
    def _merge_metadata(existing, incoming, prefer_incoming):
        """Union nested attachment metadata; empty/partial observations never erase it."""
        result = dict(existing)
        for key, value in incoming.items():
            if isinstance(value, dict) and isinstance(result.get(key), dict):
                result[key] = ArchiveStore._merge_metadata(result[key],value,prefer_incoming)
            elif value not in (None, '', [], {}):
                if key not in result or result[key] in (None, '', [], {}) or prefer_incoming:
                    result[key] = value
        return result

    def _write_merged(self, existing, incoming, *, observation=True):
        """Use source authority unless a proven edit is newer than the phone snapshot.

        A receipt/ingestion time is never evidence of a newer message edit. Phone
        imports supply snapshot_timestamp_ms; linked collectors must only supply
        edited_timestamp_ms for a timestamp verified to describe an edit event.
        """
        old = dict(existing)
        if incoming['content_edited_ms'] > old['content_version_ms']:
            preferred = True
        elif old['content_edited_ms'] > incoming['content_version_ms']:
            preferred = False
        else:
            preferred = (incoming['content_rank'],incoming['content_version_ms']) >= (old['content_rank'],old['content_version_ms'])
        merged = dict(old)
        # Deletion flags are sticky; a deletion placeholder cannot replace content.
        if incoming['text'] and (not old['text'] or (preferred and (not incoming['deleted'] or not observation))):
            merged['text'] = incoming['text']
        for field in ('sender_id','message_type','quote_id'):
            if incoming[field] not in (None,'') and (not old[field] or preferred):
                merged[field] = incoming[field]
        if not old['timestamp_ms']:
            merged['timestamp_ms'] = incoming['timestamp_ms']
        # Quotes are contextual excerpts, so keep the fuller observation when IDs agree.
        if incoming['quote_id'] and old['quote_id'] and incoming['quote_id'] != old['quote_id']:
            if preferred:
                merged['quote_text'] = incoming['quote_text']
        elif len(incoming['quote_text'] or '') > len(old['quote_text'] or ''):
            merged['quote_text'] = incoming['quote_text']
        merged['media_json'] = _json(self._merge_metadata(json.loads(old['media_json']),json.loads(incoming['media_json']),preferred))
        merged['deleted'] = max(old['deleted'],incoming['deleted'])
        merged['first_seen'] = min(old['first_seen'],incoming['first_seen'])
        merged['last_seen'] = max(old['last_seen'],incoming['last_seen'])
        if preferred and (not incoming['deleted'] or not observation):
            for field in ('content_rank','content_version_ms','content_edited_ms'):
                merged[field] = incoming[field]
        fields = ('text','sender_id','message_type','quote_id','quote_text','timestamp_ms','media_json',
                  'deleted','first_seen','last_seen','content_rank','content_version_ms','content_edited_ms')
        self.connection.execute('UPDATE messages SET '+','.join(f'{field}=?' for field in fields)+' WHERE id=?',
            [merged[field] for field in fields]+[old['id']])

    @staticmethod
    def _public_media(value):
        """Remove attachment decryption material from read APIs, not stored evidence."""
        if isinstance(value, dict):
            result = {}
            for key, item in value.items():
                normalized = re.sub(r'[^a-z0-9]', '', str(key).lower())
                if normalized.endswith('mediakey') or normalized in {'encryptionkey','decryptionkey','cipherkey'}:
                    continue
                result[key] = ArchiveStore._public_media(item)
            return result
        if isinstance(value, list):
            return [ArchiveStore._public_media(item) for item in value]
        return value

    @staticmethod
    def _message(row):
        data = dict(row)
        data['archive_id'] = data['id']
        data['timestamp'] = data['timestamp_ms'] / 1000
        data['from_me'] = bool(data['from_me'])
        data['deleted'] = bool(data['deleted'])
        data['media'] = ArchiveStore._public_media(json.loads(data.pop('media_json')))
        data.pop('identity_key',None)
        for field in ('content_rank','content_version_ms','content_edited_ms'):
            data.pop(field,None)
        return data

    def get_message(self, message_id):
        row = self.connection.execute("SELECT m.*,c.title AS chat_title FROM messages m LEFT JOIN chats c USING(account_id,chat_id) WHERE m.id=?",(int(message_id),)).fetchone()
        if row is None:
            raise KeyError(f"Archive message {message_id} not found")
        data = self._message(row)
        data['sources'] = [dict(r) for r in self.connection.execute('''SELECT o.id AS occurrence_id,o.source_id,s.kind,s.label,o.source_row_id,o.raw_chat_id,o.raw_sender_id,o.observed_at
            FROM occurrences o JOIN sources s ON s.id=o.source_id WHERE o.message_id=? ORDER BY o.id''',(int(message_id),))]
        return data

    def search(self, query, chat_id=None, since_timestamp=None, until_timestamp=None, from_me=None, limit=50, offset=0):
        limit, offset = _bounds(limit,offset)
        words = re.findall(r'\w+', str(query or ''),flags=re.UNICODE)
        if len(str(query or '')) > 4000 or len(words) > 100:
            raise ValueError("Query is too long")
        where, params = [], []
        join = ''
        if words:
            join = 'JOIN messages_fts ON messages_fts.rowid=m.id'
            where.append('messages_fts MATCH ?')
            params.append(' AND '.join('"'+w.replace('"','""')+'"' for w in words))
        elif str(query or '').strip():
            # Punctuation-only input has no searchable tokens; do not return everything.
            return {'items': [], 'total': 0, 'limit': limit, 'offset': offset}
        if chat_id:
            normalized = normalize_jid(chat_id)
            where.append('''(m.chat_id=? OR EXISTS(SELECT 1 FROM aliases a WHERE a.account_id=m.account_id AND a.alias=? AND a.canonical=m.chat_id))''')
            params.extend([normalized,normalized])
        for value, op in ((since_timestamp,'>='),(until_timestamp,'<=')):
            if value is not None:
                seconds = float(value)
                if not math.isfinite(seconds):
                    raise ValueError("Timestamp must be finite epoch seconds")
                where.append(f'm.timestamp_ms {op} ?')
                params.append(int(seconds*1000))
        if from_me is not None:
            where.append('m.from_me=?')
            params.append(int(bool(from_me)))
        condition = ' AND '.join(where) or '1'
        base = f'FROM messages m {join} WHERE {condition}'
        total = self.connection.execute('SELECT COUNT(*) '+base,params).fetchone()[0]
        rows = self.connection.execute(f'''SELECT m.*,(SELECT title FROM chats c WHERE c.account_id=m.account_id AND c.chat_id=m.chat_id) AS chat_title {base}
            ORDER BY m.timestamp_ms DESC,m.id DESC LIMIT ? OFFSET ?''',params+[limit,offset])
        return {'items':[self._message(r) for r in rows], 'total':total,'limit':limit,'offset':offset}

    def get_context(self, message_id, before=10, after=10):
        before, after = int(before), int(after)
        if not 0 <= before <= 100 or not 0 <= after <= 100:
            raise ValueError("Context sizes must be 0..100")
        message = self.get_message(message_id)
        params = (message['account_id'],message['chat_id'],message['timestamp_ms'],message['id'])
        earlier = self.connection.execute('''SELECT * FROM messages WHERE account_id=? AND chat_id=?
            AND (timestamp_ms,id)<(?,?) ORDER BY timestamp_ms DESC,id DESC LIMIT ?''',params+(before,)).fetchall()
        later = self.connection.execute('''SELECT * FROM messages WHERE account_id=? AND chat_id=?
            AND (timestamp_ms,id)>(?,?) ORDER BY timestamp_ms,id LIMIT ?''',params+(after,)).fetchall()
        return {'message':message,'before':[self._message(r) for r in reversed(earlier)],'after':[self._message(r) for r in later]}

    def list_chats(self, query=None, limit=50, offset=0):
        limit, offset = _bounds(limit,offset)
        clause, params = '1', []
        if query:
            term = str(query).replace('\\','\\\\').replace('%','\\%').replace('_','\\_')
            clause = "(c.chat_id LIKE ? ESCAPE '\\' OR c.title LIKE ? ESCAPE '\\')"
            params = ['%'+term+'%']*2
        total = self.connection.execute(f'SELECT COUNT(*) FROM chats c WHERE {clause}',params).fetchone()[0]
        rows = self.connection.execute(f'''SELECT c.account_id,c.chat_id,c.title,COUNT(m.id) AS message_count,
            MIN(NULLIF(m.timestamp_ms,0)) AS first_timestamp_ms,MAX(NULLIF(m.timestamp_ms,0)) AS last_timestamp_ms
            FROM chats c LEFT JOIN messages m USING(account_id,chat_id) WHERE {clause}
            GROUP BY c.account_id,c.chat_id ORDER BY last_timestamp_ms DESC,c.account_id,c.chat_id LIMIT ? OFFSET ?''',params+[limit,offset])
        return {'items':[dict(r) for r in rows],'total':total,'limit':limit,'offset':offset}

    def changes(self, after=None, limit=50):
        """Read bounded new observations. Omitted cursor starts at the current head.

        This is an observation feed, not an event log of intermediate message
        bodies. Repeated observations of a message in a page collapse to its
        current retained state. A restored database requires cursor reset.
        """
        limit, _ = _bounds(limit, 0)
        if after is not None and (isinstance(after, bool) or int(after) != after or after < 0):
            raise ValueError("after must be a nonnegative integer")
        self.connection.execute('BEGIN')
        try:
            high = self.connection.execute('SELECT COALESCE(MAX(id),0) FROM occurrences').fetchone()[0]
            if after is None:
                return {'items': [], 'next_cursor': high, 'high_watermark': high, 'has_more': False}
            after = int(after)
            if after > high:
                raise ValueError("Cursor exceeds archive head; reinitialize after restore")
            rows = self.connection.execute('SELECT id,message_id FROM occurrences WHERE id>? AND id<=? ORDER BY id LIMIT ?',
                                           (after, high, limit)).fetchall()
            revisions = {}
            for row in rows:
                revisions[row['message_id']] = row['id']
            items = []
            for message_id, revision in sorted(revisions.items(), key=lambda pair: pair[1]):
                row = self.connection.execute('SELECT m.*,c.title AS chat_title FROM messages m LEFT JOIN chats c USING(account_id,chat_id) WHERE m.id=?', (message_id,)).fetchone()
                if row is not None:
                    message = self._message(row)
                    message['revision_cursor'] = revision
                    items.append(message)
            cursor = rows[-1]['id'] if rows else after
            return {'items': items, 'next_cursor': cursor, 'high_watermark': high, 'has_more': cursor < high}
        finally:
            self.connection.rollback()

    def coverage(self):
        counts = dict(self.connection.execute('''SELECT COUNT(*) AS message_count,
            COALESCE(SUM(text!=''),0) AS text_message_count,COALESCE(SUM(media_json!='{}'),0) AS media_message_count,
            COALESCE(SUM(deleted),0) AS deleted_message_count,
            COALESCE(SUM(timestamp_ms=0),0) AS unknown_timestamp_count,
            MIN(NULLIF(timestamp_ms,0)) AS first_timestamp_ms,
            MAX(NULLIF(timestamp_ms,0)) AS last_timestamp_ms FROM messages''').fetchone())
        counts['chat_count'] = self.connection.execute('SELECT COUNT(*) FROM chats').fetchone()[0]
        counts['participant_count'] = self.connection.execute('SELECT COUNT(*) FROM participants').fetchone()[0]
        counts['occurrence_count'] = self.connection.execute('SELECT COUNT(*) FROM occurrences').fetchone()[0]
        counts['accounts'] = [r[0] for r in self.connection.execute('SELECT DISTINCT account_id FROM messages ORDER BY account_id')]
        counts['years'] = [dict(r) for r in self.connection.execute('''SELECT strftime('%Y',NULLIF(timestamp_ms,0)/1000,'unixepoch') AS year,COUNT(*) AS message_count
            FROM messages GROUP BY year ORDER BY year''')]
        counts['sources'] = []
        # Read source metadata once, separately from the million-row occurrence
        # aggregation. Ordered covering-index scans avoid autoindexes/temp DISTINCT.
        for row in self.connection.execute('SELECT * FROM sources ORDER BY id').fetchall():
            source = dict(row)
            source['occurrence_count'] = self.connection.execute(
                'SELECT COUNT(*) FROM occurrences WHERE source_id=?',(source['id'],)).fetchone()[0]
            source['message_count'] = self.connection.execute(
                'SELECT COUNT(*) FROM (SELECT message_id FROM occurrences WHERE source_id=? GROUP BY message_id)',
                (source['id'],)).fetchone()[0]
            source['metadata'] = json.loads(source.pop('metadata_json'))
            source['metadata'].pop('schema',None)
            counts['sources'].append(source)
        counts['retention_policy'] = 'Keep archived text and source observations after deletion or expiry.'
        return counts
