"""
Persistencia de feedback da classificacao IA.

Modo de armazenamento:
- PostgreSQL (quando psycopg disponivel e DB_* configurado)
- Fallback em JSONL local (sempre disponivel)
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class IAFeedbackStore:
    def __init__(self, jsonl_path: str):
        self.jsonl_path = Path(jsonl_path)
        self.jsonl_path.parent.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # DB helpers
    # ------------------------------------------------------------------

    def _db_settings(self) -> dict[str, Any] | None:
        host = os.environ.get("DB_HOST", "").strip()
        port = os.environ.get("DB_PORT", "").strip() or "5432"
        dbname = os.environ.get("DB_NAME", "").strip()
        user = os.environ.get("DB_USER", "").strip()
        password = os.environ.get("DB_PASSWORD", "").strip()
        if not (host and dbname and user):
            return None
        return {
            "host": host,
            "port": int(port),
            "dbname": dbname,
            "user": user,
            "password": password,
        }

    def _connect(self):
        cfg = self._db_settings()
        if not cfg:
            return None
        try:
            import psycopg
        except Exception:
            return None
        return psycopg.connect(**cfg)

    def _ensure_table(self, conn) -> None:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS ia_feedback_decisoes (
                  id UUID PRIMARY KEY,
                  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                  cliente_cnpj VARCHAR(14) NOT NULL,
                  origem VARCHAR(40) NOT NULL DEFAULT 'ui',
                  decisao VARCHAR(20) NOT NULL,
                  usuario_id VARCHAR(64),
                  usuario_nome TEXT,
                  item_indice INTEGER,
                  acumulador_sugerido INTEGER,
                  tipo_regra VARCHAR(40),
                  confianca VARCHAR(20),
                  cfop VARCHAR(10),
                  ncm VARCHAR(20),
                  fornecedor_cnpj VARCHAR(14),
                  fornecedor_razao TEXT,
                  produto TEXT,
                  motivo TEXT,
                  payload JSONB NOT NULL DEFAULT '{}'::JSONB
                );
                CREATE INDEX IF NOT EXISTS idx_ia_feedback_cnpj_created
                  ON ia_feedback_decisoes (cliente_cnpj, created_at DESC);
                """
            )
        conn.commit()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def save_many(self, records: list[dict[str, Any]]) -> dict[str, Any]:
        if not records:
            return {"ok": True, "saved": 0, "backend": "none", "errors": []}

        # Tenta PostgreSQL primeiro
        try:
            conn = self._connect()
            if conn is not None:
                self._ensure_table(conn)
                with conn.cursor() as cur:
                    cur.executemany(
                        """
                        INSERT INTO ia_feedback_decisoes (
                          id,
                          cliente_cnpj,
                          origem,
                          decisao,
                          usuario_id,
                          usuario_nome,
                          item_indice,
                          acumulador_sugerido,
                          tipo_regra,
                          confianca,
                          cfop,
                          ncm,
                          fornecedor_cnpj,
                          fornecedor_razao,
                          produto,
                          motivo,
                          payload
                        ) VALUES (
                          %(id)s,
                          %(cliente_cnpj)s,
                          %(origem)s,
                          %(decisao)s,
                          %(usuario_id)s,
                          %(usuario_nome)s,
                          %(item_indice)s,
                          %(acumulador_sugerido)s,
                          %(tipo_regra)s,
                          %(confianca)s,
                          %(cfop)s,
                          %(ncm)s,
                          %(fornecedor_cnpj)s,
                          %(fornecedor_razao)s,
                          %(produto)s,
                          %(motivo)s,
                          %(payload)s::jsonb
                        )
                        """,
                        [
                            {
                                **r,
                                "payload": json.dumps(r.get("payload", {}), ensure_ascii=False),
                            }
                            for r in records
                        ],
                    )
                conn.commit()
                conn.close()
                return {"ok": True, "saved": len(records), "backend": "postgres", "errors": []}
        except Exception as exc:
            # Cai para JSONL sem falhar o fluxo principal
            db_error = str(exc)
        else:
            db_error = ""

        # Fallback JSONL
        errors: list[str] = []
        if db_error:
            errors.append(f"postgres: {db_error}")
        try:
            with self.jsonl_path.open("a", encoding="utf-8") as fh:
                for r in records:
                    rec = dict(r)
                    rec.setdefault("created_at", datetime.now(timezone.utc).isoformat())
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            return {"ok": True, "saved": len(records), "backend": "jsonl", "errors": errors}
        except Exception as exc:
            errors.append(f"jsonl: {exc}")
            return {"ok": False, "saved": 0, "backend": "none", "errors": errors}

    def recent(self, limit: int = 100, cliente_cnpj: str = "") -> list[dict[str, Any]]:
        limit = max(1, min(int(limit or 100), 1000))
        cnpj = "".join(ch for ch in str(cliente_cnpj or "") if ch.isdigit())

        # Primeiro tenta PostgreSQL
        try:
            conn = self._connect()
            if conn is not None:
                self._ensure_table(conn)
                with conn.cursor() as cur:
                    if cnpj:
                        cur.execute(
                            """
                            SELECT id::text, created_at, cliente_cnpj, origem, decisao,
                                   usuario_id, usuario_nome, item_indice, acumulador_sugerido,
                                   tipo_regra, confianca, cfop, ncm, fornecedor_cnpj,
                                   fornecedor_razao, produto, motivo, payload
                            FROM ia_feedback_decisoes
                            WHERE cliente_cnpj = %s
                            ORDER BY created_at DESC
                            LIMIT %s
                            """,
                            (cnpj, limit),
                        )
                    else:
                        cur.execute(
                            """
                            SELECT id::text, created_at, cliente_cnpj, origem, decisao,
                                   usuario_id, usuario_nome, item_indice, acumulador_sugerido,
                                   tipo_regra, confianca, cfop, ncm, fornecedor_cnpj,
                                   fornecedor_razao, produto, motivo, payload
                            FROM ia_feedback_decisoes
                            ORDER BY created_at DESC
                            LIMIT %s
                            """,
                            (limit,),
                        )
                    rows = cur.fetchall()
                conn.close()

                result = []
                for row in rows:
                    payload = row[17]
                    if isinstance(payload, str):
                        try:
                            payload = json.loads(payload)
                        except Exception:
                            payload = {}
                    result.append(
                        {
                            "id": row[0],
                            "created_at": str(row[1]),
                            "cliente_cnpj": row[2],
                            "origem": row[3],
                            "decisao": row[4],
                            "usuario_id": row[5],
                            "usuario_nome": row[6],
                            "item_indice": row[7],
                            "acumulador_sugerido": row[8],
                            "tipo_regra": row[9],
                            "confianca": row[10],
                            "cfop": row[11],
                            "ncm": row[12],
                            "fornecedor_cnpj": row[13],
                            "fornecedor_razao": row[14],
                            "produto": row[15],
                            "motivo": row[16],
                            "payload": payload if isinstance(payload, dict) else {},
                        }
                    )
                return result
        except Exception:
            pass

        # Fallback JSONL
        if not self.jsonl_path.exists():
            return []

        lines = self.jsonl_path.read_text(encoding="utf-8").splitlines()
        out: list[dict[str, Any]] = []
        for line in reversed(lines):
            if len(out) >= limit:
                break
            try:
                rec = json.loads(line)
                if cnpj and rec.get("cliente_cnpj") != cnpj:
                    continue
                out.append(rec)
            except Exception:
                continue
        return out
