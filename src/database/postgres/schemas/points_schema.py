from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB

from src.database.postgres.db import Base


class PointTransactionSchema(Base):
    __tablename__ = "point_transactions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    delta = Column(Integer, nullable=False)
    reason = Column(String(40), nullable=False)
    ref_type = Column(String(20), nullable=True)
    ref_id = Column(Integer, nullable=True)
    balance_after = Column(Integer, nullable=False)
    idempotency_key = Column(String(120), nullable=True)
    meta = Column(JSONB, nullable=True)
    reverses_id = Column(Integer, ForeignKey("point_transactions.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())


class PointsSettingSchema(Base):
    __tablename__ = "points_settings"

    key = Column(String(60), primary_key=True)
    value = Column(Integer, nullable=False)
    description = Column(Text, nullable=True)
    updated_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
