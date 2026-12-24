"""Qualified names for evidence headers, read by symbol primary key.

A symbol row belongs to one published analysis and is never rewritten, so a name needs no
authority check of its own; the chunk that references it is verified before and after.
"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from buildlens.infrastructure.persistence.models import SymbolRecord


class SymbolNameReader:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._session_factory = session_factory

    def __call__(self, symbols: set[UUID]) -> dict[UUID, str]:
        with self._session_factory() as session:
            rows = session.execute(
                select(SymbolRecord.id, SymbolRecord.qualified_name).where(
                    SymbolRecord.id.in_(symbols)
                )
            )
            return {identifier: name for identifier, name in rows}
