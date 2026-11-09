import os
import json
import logging
from typing import Optional, List, Dict, Any
from schemas import TranscriptTurn

logger = logging.getLogger("redis-session-store")

try:
    import redis
    REDIS_AVAILABLE = True
except ImportError:
    redis = None
    REDIS_AVAILABLE = False


class RedisSessionStore:
    """
    Redis-backed session persistence and Write-Ahead Log (WAL) for interview state.
    Provides crash resilience (F-04) and in-flight transcript protection (F-07).
    Gracefully falls back to a no-op if Redis is not installed or unreachable.
    """

    def __init__(self, redis_url: Optional[str] = None):
        self.redis_url = redis_url or os.getenv("REDIS_URL", "redis://localhost:6379/0")
        self.client: Optional["redis.Redis"] = None
        self._enabled = False

        if not REDIS_AVAILABLE:
            logger.info("redis-py is not installed. Session store operating in in-memory fallback mode.")
            return

        try:
            self.client = redis.Redis.from_url(
                self.redis_url,
                decode_responses=True,
                socket_connect_timeout=2.0,
                socket_timeout=2.0,
            )
            # Test ping
            self.client.ping()
            self._enabled = True
            logger.info(f"✅ Connected to Redis at {self.redis_url}. Real-time session WAL active.")
        except Exception as e:
            logger.warning(
                f"Redis connection failed ({e}). Operating in memory-only fallback mode. "
                "Ensure redis-server is running to enable session persistence."
            )
            self._enabled = False

    @property
    def is_available(self) -> bool:
        """Returns True if Redis is reachable and active."""
        return self._enabled and self.client is not None

    def save_turn(self, candidate_id: str, turn: TranscriptTurn, ttl_seconds: int = 7200):
        """Append an utterance to the interview's Write-Ahead Log in Redis."""
        if not self.is_available:
            return

        key = f"interview:{candidate_id}:transcript"
        try:
            self.client.rpush(key, turn.model_dump_json())
            self.client.expire(key, ttl_seconds)
        except Exception as e:
            logger.error(f"Failed to write turn to Redis WAL for {candidate_id}: {e}")

    def save_state(
        self,
        candidate_id: str,
        current_idx: int,
        probe_count: int,
        role_title: str,
        locale: str,
        status: str = "IN_PROGRESS",
        ttl_seconds: int = 7200,
    ):
        """Persist state machine coordinates (question index, probe count, status)."""
        if not self.is_available:
            return

        key = f"interview:{candidate_id}:state"
        try:
            self.client.hset(
                key,
                mapping={
                    "current_idx": str(current_idx),
                    "probe_count": str(probe_count),
                    "role_title": role_title,
                    "locale": locale,
                    "status": status,
                },
            )
            self.client.expire(key, ttl_seconds)
        except Exception as e:
            logger.error(f"Failed to save state machine to Redis for {candidate_id}: {e}")

    def load_session(self, candidate_id: str) -> Optional[Dict[str, Any]]:
        """
        Retrieves in-flight state and transcripts if a previous session was interrupted.
        Returns None if no previous session exists.
        """
        if not self.is_available:
            return None

        state_key = f"interview:{candidate_id}:state"
        transcript_key = f"interview:{candidate_id}:transcript"

        try:
            state_data = self.client.hgetall(state_key)
            if not state_data:
                return None

            raw_turns = self.client.lrange(transcript_key, 0, -1)
            turns = []
            for item in raw_turns:
                try:
                    turns.append(TranscriptTurn.model_validate_json(item))
                except Exception:
                    continue

            return {
                "current_idx": int(state_data.get("current_idx", 0)),
                "probe_count": int(state_data.get("probe_count", 0)),
                "role_title": state_data.get("role_title", "Senior Machine Learning Engineer"),
                "locale": state_data.get("locale", "en-US"),
                "status": state_data.get("status", "IN_PROGRESS"),
                "transcript": turns,
            }
        except Exception as e:
            logger.error(f"Failed to load session from Redis for {candidate_id}: {e}")
            return None

    def publish_eval_event(self, candidate_id: str, payload: dict):
        """Publishes real-time evaluation status events for UI WebSocket/SSE subscriptions."""
        if not self.is_available:
            return

        channel = f"interview:eval_events"
        try:
            message = json.dumps({"candidate_id": candidate_id, **payload})
            self.client.publish(channel, message)
        except Exception as e:
            logger.error(f"Failed to publish evaluation event to Redis: {e}")
