from __future__ import annotations

import json
import os
import secrets
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator


ACTIVE_STATUSES = ("payment_pending", "queued", "in_progress")
VALID_STATUSES = ACTIVE_STATUSES + ("completed",)


class CapacityError(RuntimeError):
    pass


class PaymentIdConflict(RuntimeError):
    pass


class InvalidTransition(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class OrderRecord:
    order_id: str
    payment_id: str
    request_fingerprint: str
    offer_id: str
    status: str
    marker_nonce: str
    created_at: str
    updated_at: str
    payment_network: str
    payment_amount: str
    payment_asset: str
    pay_to: str
    payer: str | None
    transaction_id: str | None
    settlement_response_json: str | None
    evidence_json: str | None
    receipt_json: str | None
    evidence_path: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ProofPublication:
    order_id: str
    published_at: str
    evidence_public: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class TelemetryEvent:
    event_id: str
    event_type: str
    created_at: str
    order_id: str | None
    payload_json: str
    attempts: int

    def payload(self) -> dict[str, Any]:
        value = json.loads(self.payload_json)
        if not isinstance(value, dict):
            raise ValueError("telemetry payload is not a JSON object")
        return value


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class OrderStore:
    def __init__(self, db_path: Path, evidence_dir: Path) -> None:
        self.db_path = db_path
        self.evidence_dir = evidence_dir

    def initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.evidence_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.db_path.parent, 0o700)
        os.chmod(self.evidence_dir, 0o700)

        with self._connect() as connection:
            connection.executescript(
                """
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=FULL;

                CREATE TABLE IF NOT EXISTS orders (
                    order_id TEXT PRIMARY KEY,
                    payment_id TEXT NOT NULL UNIQUE,
                    request_fingerprint TEXT NOT NULL,
                    offer_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (
                        status IN ('payment_pending', 'queued', 'in_progress', 'completed')
                    ),
                    marker_nonce TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    payment_network TEXT NOT NULL,
                    payment_amount TEXT NOT NULL,
                    payment_asset TEXT NOT NULL,
                    pay_to TEXT NOT NULL,
                    payer TEXT,
                    transaction_id TEXT,
                    settlement_response_json TEXT,
                    evidence_json TEXT,
                    receipt_json TEXT,
                    evidence_path TEXT
                );

                CREATE INDEX IF NOT EXISTS orders_status_idx
                    ON orders(status, created_at);

                CREATE TABLE IF NOT EXISTS proof_publications (
                    order_id TEXT PRIMARY KEY,
                    published_at TEXT NOT NULL,
                    evidence_public INTEGER NOT NULL CHECK (
                        evidence_public IN (0, 1)
                    ),
                    FOREIGN KEY(order_id) REFERENCES orders(order_id)
                );

                CREATE INDEX IF NOT EXISTS proof_publications_published_idx
                    ON proof_publications(published_at, order_id);

                CREATE TABLE IF NOT EXISTS telemetry_events (
                    event_id TEXT PRIMARY KEY,
                    event_type TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    order_id TEXT,
                    dedupe_key TEXT UNIQUE,
                    payload_json TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    published_at TEXT,
                    last_error TEXT
                );

                CREATE INDEX IF NOT EXISTS telemetry_events_pending_idx
                    ON telemetry_events(published_at, created_at);

                CREATE TABLE IF NOT EXISTS discovery_activity (
                    day TEXT NOT NULL,
                    visitor_fingerprint TEXT NOT NULL,
                    path TEXT NOT NULL,
                    agent_family TEXT NOT NULL,
                    first_seen TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    hit_count INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY(day, visitor_fingerprint, path)
                );

                CREATE INDEX IF NOT EXISTS discovery_activity_day_idx
                    ON discovery_activity(day, last_seen);
                """
            )

        os.chmod(self.db_path, 0o600)
        wal_path = Path(f"{self.db_path}-wal")
        shm_path = Path(f"{self.db_path}-shm")
        if wal_path.exists():
            os.chmod(wal_path, 0o600)
        if shm_path.exists():
            os.chmod(shm_path, 0o600)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.db_path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=10000")
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    @staticmethod
    def _row_to_order(row: sqlite3.Row | None) -> OrderRecord | None:
        if row is None:
            return None
        return OrderRecord(**dict(row))

    def active_count(self) -> int:
        placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
        with self._connect() as connection:
            row = connection.execute(
                f"SELECT COUNT(*) AS count FROM orders WHERE status IN ({placeholders})",
                ACTIVE_STATUSES,
            ).fetchone()
        return int(row["count"] if row else 0)

    def get_order(self, order_id: str) -> OrderRecord | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM orders WHERE order_id = ?", (order_id,)
            ).fetchone()
        return self._row_to_order(row)

    def get_by_payment_id(self, payment_id: str) -> OrderRecord | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM orders WHERE payment_id = ?", (payment_id,)
            ).fetchone()
        return self._row_to_order(row)

    @staticmethod
    def _enqueue_event(
        connection: sqlite3.Connection,
        event_type: str,
        payload: dict[str, Any],
        *,
        created_at: str,
        order_id: str | None = None,
        dedupe_key: str | None = None,
    ) -> str | None:
        event_id = f"evt_{uuid.uuid4().hex}"
        document = {
            "event_id": event_id,
            "event_type": event_type,
            "occurred_at": created_at,
            **payload,
        }
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO telemetry_events (
                event_id, event_type, created_at, order_id, dedupe_key, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                event_type,
                created_at,
                order_id,
                dedupe_key,
                json.dumps(document, sort_keys=True, separators=(",", ":")),
            ),
        )
        return event_id if cursor.rowcount == 1 else None

    def record_discovery(
        self,
        *,
        visitor_fingerprint: str,
        path: str,
        agent_family: str,
    ) -> bool:
        now = utc_now()
        day = now[:10]
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing_visitor = connection.execute(
                """
                SELECT 1 FROM discovery_activity
                 WHERE day = ? AND visitor_fingerprint = ?
                 LIMIT 1
                """,
                (day, visitor_fingerprint),
            ).fetchone()
            connection.execute(
                """
                INSERT INTO discovery_activity (
                    day, visitor_fingerprint, path, agent_family,
                    first_seen, last_seen, hit_count
                ) VALUES (?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(day, visitor_fingerprint, path) DO UPDATE SET
                    last_seen = excluded.last_seen,
                    hit_count = discovery_activity.hit_count + 1
                """,
                (day, visitor_fingerprint, path, agent_family, now, now),
            )
            if existing_visitor is not None:
                return False
            event_id = self._enqueue_event(
                connection,
                "discovery_hit",
                {
                    "confidence": "possible",
                    "path": path,
                    "agent_family": agent_family,
                },
                created_at=now,
                dedupe_key=f"discovery:{day}:{visitor_fingerprint}",
            )
        return event_id is not None

    def record_payment_activity(
        self,
        *,
        event_type: str,
        visitor_fingerprint: str,
        agent_family: str,
        http_status: int,
    ) -> bool:
        if event_type not in {"payment_challenge", "payment_failed"}:
            raise ValueError(f"unsupported payment activity: {event_type}")
        now = utc_now()
        # At most one identical signal per visitor per UTC hour. Agents often retry.
        hour = now[:13]
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            event_id = self._enqueue_event(
                connection,
                event_type,
                {
                    "confidence": "strong" if event_type == "payment_challenge" else "attempted",
                    "path": "/v1/orders",
                    "agent_family": agent_family,
                    "http_status": http_status,
                },
                created_at=now,
                dedupe_key=f"{event_type}:{hour}:{visitor_fingerprint}",
            )
        return event_id is not None

    def create_or_get_pending(
        self,
        *,
        payment_id: str,
        request_fingerprint: str,
        offer_id: str,
        payment_network: str,
        payment_amount: str,
        payment_asset: str,
        pay_to: str,
        max_active_orders: int,
    ) -> tuple[OrderRecord, bool]:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing_row = connection.execute(
                "SELECT * FROM orders WHERE payment_id = ?", (payment_id,)
            ).fetchone()
            if existing_row is not None:
                existing = self._row_to_order(existing_row)
                assert existing is not None
                if existing.request_fingerprint != request_fingerprint:
                    raise PaymentIdConflict(
                        "payment identifier was already used for different terms"
                    )
                return existing, False

            placeholders = ",".join("?" for _ in ACTIVE_STATUSES)
            count_row = connection.execute(
                f"SELECT COUNT(*) AS count FROM orders WHERE status IN ({placeholders})",
                ACTIVE_STATUSES,
            ).fetchone()
            active_count = int(count_row["count"] if count_row else 0)
            if active_count >= max_active_orders:
                raise CapacityError("the canary queue is currently full")

            now = utc_now()
            order_id = f"ord_{uuid.uuid4().hex}"
            marker_nonce = f"PC-{secrets.token_hex(12).upper()}"
            connection.execute(
                """
                INSERT INTO orders (
                    order_id, payment_id, request_fingerprint, offer_id, status,
                    marker_nonce, created_at, updated_at, payment_network,
                    payment_amount, payment_asset, pay_to
                ) VALUES (?, ?, ?, ?, 'payment_pending', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    order_id,
                    payment_id,
                    request_fingerprint,
                    offer_id,
                    marker_nonce,
                    now,
                    now,
                    payment_network,
                    payment_amount,
                    payment_asset,
                    pay_to,
                ),
            )
            row = connection.execute(
                "SELECT * FROM orders WHERE order_id = ?", (order_id,)
            ).fetchone()

        order = self._row_to_order(row)
        assert order is not None
        return order, True

    def mark_settled(self, payment_id: str, settlement: dict[str, Any]) -> OrderRecord | None:
        now = utc_now()
        settlement_json = json.dumps(
            settlement, sort_keys=True, separators=(",", ":")
        )
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cursor = connection.execute(
                """
                UPDATE orders
                   SET status = 'queued',
                       updated_at = ?,
                       payer = ?,
                       transaction_id = ?,
                       payment_network = COALESCE(?, payment_network),
                       settlement_response_json = ?
                 WHERE payment_id = ?
                   AND status = 'payment_pending'
                """,
                (
                    now,
                    settlement.get("payer"),
                    settlement.get("transaction"),
                    settlement.get("network"),
                    settlement_json,
                    payment_id,
                ),
            )
            row = connection.execute(
                "SELECT * FROM orders WHERE payment_id = ?", (payment_id,)
            ).fetchone()
            order = self._row_to_order(row)
            if cursor.rowcount == 1 and order is not None:
                self._enqueue_event(
                    connection,
                    "order_queued",
                    {
                        "confidence": "definite",
                        "order_id": order.order_id,
                        "offer_id": order.offer_id,
                        "status": "queued",
                        "amount_atomic": order.payment_amount,
                        "asset_symbol": "USDC",
                        "network": order.payment_network,
                        "transaction": order.transaction_id,
                        "marker_nonce": order.marker_nonce,
                    },
                    created_at=now,
                    order_id=order.order_id,
                    dedupe_key=f"order_queued:{order.order_id}",
                )
        return order

    def discard_pending(self, payment_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM orders WHERE payment_id = ? AND status = 'payment_pending'",
                (payment_id,),
            )

    def cleanup_stale_pending(self, ttl_hours: int) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=ttl_hours)).isoformat()
        with self._connect() as connection:
            cursor = connection.execute(
                "DELETE FROM orders WHERE status = 'payment_pending' AND created_at < ?",
                (cutoff,),
            )
        return int(cursor.rowcount)

    def list_orders(self, status: str | None = None) -> list[OrderRecord]:
        if status is not None and status not in VALID_STATUSES:
            raise ValueError(f"unknown status: {status}")
        with self._connect() as connection:
            if status is None:
                rows = connection.execute(
                    "SELECT * FROM orders ORDER BY created_at ASC"
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM orders WHERE status = ? ORDER BY created_at ASC",
                    (status,),
                ).fetchall()
        return [order for row in rows if (order := self._row_to_order(row))]

    def start_order(self, order_id: str) -> OrderRecord:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM orders WHERE order_id = ?", (order_id,)
            ).fetchone()
            order = self._row_to_order(row)
            if order is None:
                raise KeyError(order_id)
            if order.status != "queued":
                raise InvalidTransition(
                    f"order {order_id} is {order.status}, expected queued"
                )
            now = utc_now()
            connection.execute(
                "UPDATE orders SET status = 'in_progress', updated_at = ? WHERE order_id = ?",
                (now, order_id),
            )
            updated_row = connection.execute(
                "SELECT * FROM orders WHERE order_id = ?", (order_id,)
            ).fetchone()
            self._enqueue_event(
                connection,
                "order_started",
                {
                    "order_id": order_id,
                    "offer_id": order.offer_id,
                    "status": "in_progress",
                    "marker_nonce": order.marker_nonce,
                },
                created_at=now,
                order_id=order_id,
                dedupe_key=f"order_started:{order_id}",
            )
        updated = self._row_to_order(updated_row)
        assert updated is not None
        return updated

    def complete_order(
        self,
        order_id: str,
        *,
        evidence: dict[str, Any],
        receipt: dict[str, Any],
        evidence_path: Path,
    ) -> OrderRecord:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM orders WHERE order_id = ?", (order_id,)
            ).fetchone()
            order = self._row_to_order(row)
            if order is None:
                raise KeyError(order_id)
            if order.status not in {"queued", "in_progress"}:
                raise InvalidTransition(
                    f"order {order_id} is {order.status}, expected queued or in_progress"
                )
            now = utc_now()
            connection.execute(
                """
                UPDATE orders
                   SET status = 'completed',
                       updated_at = ?,
                       evidence_json = ?,
                       receipt_json = ?,
                       evidence_path = ?
                 WHERE order_id = ?
                """,
                (
                    now,
                    json.dumps(evidence, sort_keys=True, separators=(",", ":")),
                    json.dumps(receipt, sort_keys=True, separators=(",", ":")),
                    str(evidence_path),
                    order_id,
                ),
            )
            updated_row = connection.execute(
                "SELECT * FROM orders WHERE order_id = ?", (order_id,)
            ).fetchone()
            self._enqueue_event(
                connection,
                "order_completed",
                {
                    "order_id": order_id,
                    "offer_id": order.offer_id,
                    "status": "completed",
                    "marker_nonce": order.marker_nonce,
                    "transaction": order.transaction_id,
                    "evidence_sha256": evidence.get("sha256"),
                },
                created_at=now,
                order_id=order_id,
                dedupe_key=f"order_completed:{order_id}",
            )
        updated = self._row_to_order(updated_row)
        assert updated is not None
        return updated

    @staticmethod
    def _row_to_publication(
        row: sqlite3.Row | None,
    ) -> ProofPublication | None:
        if row is None:
            return None
        return ProofPublication(
            order_id=str(row["order_id"]),
            published_at=str(row["published_at"]),
            evidence_public=bool(row["evidence_public"]),
        )

    def get_proof_publication(self, order_id: str) -> ProofPublication | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM proof_publications WHERE order_id = ?",
                (order_id,),
            ).fetchone()
        return self._row_to_publication(row)

    def list_published_proofs(
        self,
    ) -> list[tuple[ProofPublication, OrderRecord]]:
        with self._connect() as connection:
            publication_rows = connection.execute(
                """
                SELECT * FROM proof_publications
                 ORDER BY published_at DESC, order_id ASC
                """
            ).fetchall()
            results: list[tuple[ProofPublication, OrderRecord]] = []
            for publication_row in publication_rows:
                publication = self._row_to_publication(publication_row)
                if publication is None:
                    continue
                order_row = connection.execute(
                    "SELECT * FROM orders WHERE order_id = ?",
                    (publication.order_id,),
                ).fetchone()
                order = self._row_to_order(order_row)
                if order is not None:
                    results.append((publication, order))
        return results

    def publish_proof(
        self,
        order_id: str,
        *,
        evidence_public: bool = False,
    ) -> ProofPublication:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            order_row = connection.execute(
                "SELECT * FROM orders WHERE order_id = ?", (order_id,)
            ).fetchone()
            order = self._row_to_order(order_row)
            if order is None:
                raise KeyError(order_id)
            if (
                order.status != "completed"
                or not order.transaction_id
                or not order.evidence_json
                or not order.receipt_json
                or not order.evidence_path
            ):
                raise InvalidTransition(
                    f"order {order_id} does not have a complete publishable proof"
                )

            existing_row = connection.execute(
                "SELECT * FROM proof_publications WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            existing = self._row_to_publication(existing_row)
            if existing is not None and existing.evidence_public == evidence_public:
                return existing

            now = utc_now()
            connection.execute(
                """
                INSERT INTO proof_publications (
                    order_id, published_at, evidence_public
                ) VALUES (?, ?, ?)
                ON CONFLICT(order_id) DO UPDATE SET
                    published_at = excluded.published_at,
                    evidence_public = excluded.evidence_public
                """,
                (order_id, now, int(evidence_public)),
            )
            self._enqueue_event(
                connection,
                "proof_published",
                {
                    "order_id": order_id,
                    "offer_id": order.offer_id,
                    "photo_public": evidence_public,
                    "evidence_sha256": (
                        json.loads(order.evidence_json).get("sha256")
                    ),
                },
                created_at=now,
                order_id=order_id,
            )
            publication_row = connection.execute(
                "SELECT * FROM proof_publications WHERE order_id = ?",
                (order_id,),
            ).fetchone()
        publication = self._row_to_publication(publication_row)
        assert publication is not None
        return publication

    def unpublish_proof(self, order_id: str) -> bool:
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            order_row = connection.execute(
                "SELECT * FROM orders WHERE order_id = ?", (order_id,)
            ).fetchone()
            order = self._row_to_order(order_row)
            if order is None:
                raise KeyError(order_id)
            publication_row = connection.execute(
                "SELECT * FROM proof_publications WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            if publication_row is None:
                return False
            now = utc_now()
            connection.execute(
                "DELETE FROM proof_publications WHERE order_id = ?", (order_id,)
            )
            self._enqueue_event(
                connection,
                "proof_withdrawn",
                {
                    "order_id": order_id,
                    "offer_id": order.offer_id,
                },
                created_at=now,
                order_id=order_id,
            )
        return True

    def pending_telemetry_events(self, limit: int = 100) -> list[TelemetryEvent]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT event_id, event_type, created_at, order_id,
                       payload_json, attempts
                  FROM telemetry_events
                 WHERE published_at IS NULL
                 ORDER BY created_at ASC
                 LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [TelemetryEvent(**dict(row)) for row in rows]

    def mark_telemetry_published(self, event_id: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE telemetry_events
                   SET published_at = ?, attempts = attempts + 1, last_error = NULL
                 WHERE event_id = ? AND published_at IS NULL
                """,
                (utc_now(), event_id),
            )

    def mark_telemetry_failed(self, event_id: str, error: str) -> None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE telemetry_events
                   SET attempts = attempts + 1, last_error = ?
                 WHERE event_id = ? AND published_at IS NULL
                """,
                (error[:500], event_id),
            )

    def telemetry_summary(
        self,
        *,
        accepting_orders: bool,
        payment_mode: str,
    ) -> dict[str, Any]:
        today = datetime.now(timezone.utc).date().isoformat()
        with self._connect() as connection:
            status_rows = connection.execute(
                "SELECT status, COUNT(*) AS count FROM orders GROUP BY status"
            ).fetchall()
            discovery_row = connection.execute(
                """
                SELECT COALESCE(SUM(hit_count), 0) AS hits,
                       COUNT(DISTINCT visitor_fingerprint) AS visitors,
                       MAX(last_seen) AS last_seen
                  FROM discovery_activity
                 WHERE day = ?
                """,
                (today,),
            ).fetchone()
            last_event_row = connection.execute(
                """
                SELECT event_type, created_at, order_id
                  FROM telemetry_events
                 ORDER BY created_at DESC
                 LIMIT 1
                """
            ).fetchone()
            last_order_row = connection.execute(
                """
                SELECT order_id, status, updated_at
                  FROM orders
                 ORDER BY updated_at DESC
                 LIMIT 1
                """
            ).fetchone()
            publication_row = connection.execute(
                "SELECT COUNT(*) AS count FROM proof_publications"
            ).fetchone()

        counts = {str(row["status"]): int(row["count"]) for row in status_rows}
        active_orders = sum(counts.get(status, 0) for status in ACTIVE_STATUSES)
        return {
            "accepting_orders": accepting_orders,
            "payment_mode": payment_mode,
            "active_orders": active_orders,
            "queued_orders": counts.get("queued", 0),
            "in_progress_orders": counts.get("in_progress", 0),
            "completed_orders": counts.get("completed", 0),
            "published_proofs": int(
                publication_row["count"] if publication_row else 0
            ),
            "discovery_hits_today": int(discovery_row["hits"] if discovery_row else 0),
            "unique_agents_today": int(discovery_row["visitors"] if discovery_row else 0),
            "last_agent_activity": discovery_row["last_seen"] if discovery_row else None,
            "last_event_type": last_event_row["event_type"] if last_event_row else None,
            "last_event_at": last_event_row["created_at"] if last_event_row else None,
            "last_order_id": last_order_row["order_id"] if last_order_row else None,
            "last_order_status": last_order_row["status"] if last_order_row else None,
            "last_order_update": last_order_row["updated_at"] if last_order_row else None,
            "updated_at": utc_now(),
        }
