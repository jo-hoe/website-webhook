import logging
import os

from app.storage.inmemory_storage import InMemoryStorage
from app.storage.redis_storage import RedisStorage
from app.storage.state_storage import StateStorage


def create_storage(
    backend: str | None = None,
    redis_host: str | None = None,
    redis_port: int | None = None,
    redis_db: int | None = None,
    redis_password: str | None = None,
    redis_key_prefix: str | None = None
) -> StateStorage:
    """
    Factory function to create a state storage instance.

    Priority order for configuration:
    1. Function parameters
    2. Environment variables
    3. Defaults

    Args:
        backend: Storage backend type ("memory" or "redis")
        redis_host: Redis host address
        redis_port: Redis port number
        redis_db: Redis database number
        redis_password: Redis password
        redis_key_prefix: Key prefix for Redis isolation

    Returns:
        StateStorage instance

    Environment Variables:
        STORAGE_BACKEND: "memory" or "redis"
        REDIS_HOST: Redis host address
        REDIS_PORT: Redis port number
        REDIS_DB: Redis database number
        REDIS_PASSWORD: Redis password
        REDIS_KEY_PREFIX: Key prefix for isolation
    """
    # Determine backend from parameter or environment variable, default to memory
    backend = backend or os.getenv("STORAGE_BACKEND", "memory").lower()

    if backend == "redis":
        # Get Redis configuration with priority: parameter > env var > default
        host = redis_host or os.getenv("REDIS_HOST", "localhost")
        port = redis_port or int(os.getenv("REDIS_PORT", "6379"))
        db = redis_db if redis_db is not None else int(os.getenv("REDIS_DB", "0"))
        password = redis_password or os.getenv("REDIS_PASSWORD")
        key_prefix = redis_key_prefix or os.getenv(
            "REDIS_KEY_PREFIX", "website-webhook")

        logging.info(
            f"Creating Redis storage: {host}:{port} "
            f"(db={db}, prefix={key_prefix})")
        return RedisStorage(
            host=host, port=port, db=db, password=password,
            key_prefix=key_prefix)
    elif backend == "memory":
        logging.info("Creating in-memory storage")
        return InMemoryStorage()
    else:
        logging.warning(
            f"Unknown storage backend '{backend}', falling back to "
            f"in-memory storage")
        return InMemoryStorage()
