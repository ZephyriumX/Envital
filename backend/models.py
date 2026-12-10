"""ORM models: raw events, 5-minute user windows (with scores), alerts, recovery, analysis cache."""
from sqlalchemy import JSON, Boolean, Column, DateTime, Float, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.sql import func

from .database import Base


class RawEvent(Base):
    __tablename__ = "raw_events"
    id = Column(String, primary_key=True)
    timestamp = Column(DateTime(timezone=True), nullable=False, index=True)
    user_id = Column(String, nullable=False, index=True)
    hr = Column(Float)
    hrv = Column(Float)          # RMSSD, ms
    spo2 = Column(Float)
    steps = Column(Float)
    sleep = Column(Integer)      # 0 / 1 as reported by the device
    lat = Column(Float, nullable=False)
    lon = Column(Float, nullable=False)
    tile_id = Column(String, index=True)  # H3 res-8 cell computed at ingest
    ambient_temp = Column(Float)
    humidity = Column(Float)
    pm25 = Column(Float)
    pm10 = Column(Float)
    noise = Column(Float)
    aqi = Column(Float)
    ingested_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    __table_args__ = (
        Index("ix_raw_events_user_ts", "user_id", "timestamp"),
        Index("ix_raw_events_tile_ts", "tile_id", "timestamp"),
    )


class UserWindow(Base):
    __tablename__ = "user_windows"
    id = Column(String, primary_key=True)
    user_id = Column(String, nullable=False, index=True)
    window_start = Column(DateTime(timezone=True), nullable=False, index=True)
    window_end = Column(DateTime(timezone=True), nullable=False)
    hr_mean = Column(Float)
    hr_std = Column(Float)
    hrv_mean = Column(Float)
    spo2_mean = Column(Float)
    spo2_min = Column(Float)
    steps_sum = Column(Integer)
    lat_mean = Column(Float)
    lon_mean = Column(Float)
    tile_id = Column(String, index=True)
    ambient_temp_mean = Column(Float)
    humidity_mean = Column(Float)
    pm25_mean = Column(Float)
    aqi_mean = Column(Float)
    heat_index_mean = Column(Float)
    baseline_hr_hour = Column(Float)   # personal expected HR for this window's context
    baseline_spo2 = Column(Float)
    anomaly_score = Column(Float)      # S: context-adjusted robust deviation score
    anomaly_flags = Column(JSON)       # {"flag":bool,"guard":bool,"valid":bool,"state":str}
    tier_rank = Column(Integer, default=0)   # 0 none, 1 info, 2 watch, 3 elevated, 4 high
    meta = Column(JSON)
    __table_args__ = (
        UniqueConstraint("user_id", "window_start", name="uq_user_window_user_windowstart"),
        Index("ix_user_windows_tile_window", "tile_id", "window_start"),
        Index("ix_user_windows_window_end", "window_end"),            # global "as of" lookups
        Index("ix_user_windows_user_end", "user_id", "window_end"),   # per-user latest window
    )


class AlertRecord(Base):
    __tablename__ = "alerts"
    alert_id = Column(String, primary_key=True)
    user_id = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False)
    tier = Column(String, nullable=False, index=True)
    tier_at_open = Column(String)
    start = Column(DateTime(timezone=True), nullable=False, index=True)
    end = Column(DateTime(timezone=True), nullable=False)
    opened_at = Column(DateTime(timezone=True))
    duration_min = Column(Integer)
    n_flagged = Column(Integer)
    s_median = Column(Float)
    ctx_fraction = Column(Float)
    confidence_score = Column(Float)
    confidence_label = Column(String)
    guardrail = Column(Boolean, default=False)
    min_spo2 = Column(Float)
    lat = Column(Float)
    lon = Column(Float)
    tile_id = Column(String, index=True)
    details = Column(JSON)   # metrics, env, explanation, confidence factors
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    __table_args__ = (Index("ix_alerts_user_start", "user_id", "start"),)   # "my alerts, newest first"


class RecoveryRecord(Base):
    __tablename__ = "recovery"
    id = Column(String, primary_key=True)
    user_id = Column(String, nullable=False, index=True)
    night_of = Column(String, nullable=False)
    status = Column(String)
    score = Column(Float)
    label = Column(String)
    details = Column(JSON)


class AnalysisResult(Base):
    __tablename__ = "analysis_results"
    key = Column(String, primary_key=True)
    value = Column(JSON)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())


class Account(Base):
    """A person who signs in. Their health data is stored under ``user_id == Account.id``."""
    __tablename__ = "accounts"
    id = Column(String(32), primary_key=True)
    email = Column(String(320), nullable=False, unique=True)
    password_hash = Column(String, nullable=False)
    display_name = Column(String(100))
    is_admin = Column(Boolean, nullable=False, default=False)
    is_active = Column(Boolean, nullable=False, default=True)
    token_version = Column(Integer, nullable=False, default=0)   # bump to revoke every issued token
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_login_at = Column(DateTime(timezone=True))


class ApiKey(Base):
    """Device key for ingest-only access (e.g. a phone app forwarding wearable data). Only a hash is stored."""
    __tablename__ = "api_keys"
    id = Column(String(32), primary_key=True)
    account_id = Column(String(32), ForeignKey("accounts.id", ondelete="CASCADE"), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    prefix = Column(String(16), nullable=False)
    key_hash = Column(String(64), nullable=False, unique=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_used_at = Column(DateTime(timezone=True))
    revoked_at = Column(DateTime(timezone=True))
