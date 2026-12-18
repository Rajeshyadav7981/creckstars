from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, func

from src.database.postgres.db import Base


class AdRewardSessionSchema(Base):
    __tablename__ = "ad_reward_sessions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    nonce = Column(String(64), nullable=False, unique=True)
    provider = Column(String(20), nullable=False)
    provider_txn_id = Column(String(120), nullable=True)
    points = Column(Integer, nullable=False)
    status = Column(String(12), nullable=False, server_default="pending", default="pending")
    created_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at = Column(DateTime(timezone=True), nullable=False)
    rewarded_at = Column(DateTime(timezone=True), nullable=True)
