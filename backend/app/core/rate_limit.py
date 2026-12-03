import ipaddress
import time
from collections import defaultdict, deque
from fastapi import HTTPException, Request, status

from app.core.config import settings


def _parse_ip(raw: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    cleaned = raw.strip()
    if not cleaned:
        return None
    # Strip optional IPv4:port format
    if cleaned.count(":") == 1 and "." in cleaned:
        cleaned = cleaned.split(":", 1)[0]
    try:
        return ipaddress.ip_address(cleaned)
    except ValueError:
        return None


def _is_trusted_proxy_ip(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address | None,
    trusted_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...],
) -> bool:
    if ip_obj is None:
        return False
    return any(ip_obj in net for net in trusted_networks)


def get_client_ip(request: Request | None) -> str:
    """Resolve real client IP, honoring X-Forwarded-For only from configured trusted proxies."""
    if not request or not request.client or not request.client.host:
        return "unknown"

    peer_raw = request.client.host.strip()
    peer_ip = _parse_ip(peer_raw)
    trusted_nets = settings.trusted_proxy_networks

    if not _is_trusted_proxy_ip(peer_ip, trusted_nets):
        return peer_raw

    xff = request.headers.get("x-forwarded-for")
    if xff:
        chain = [part.strip() for part in xff.split(",") if part.strip()]
        # Walk backwards from closest proxy hop until first untrusted client IP
        for raw_hop in reversed(chain):
            hop_ip = _parse_ip(raw_hop)
            if hop_ip is None:
                # Ignore malformed forwarded chain from untrusted segments
                return peer_raw
            if not _is_trusted_proxy_ip(hop_ip, trusted_nets):
                return str(hop_ip)

    x_real_ip = request.headers.get("x-real-ip")
    if x_real_ip:
        real_ip = _parse_ip(x_real_ip)
        if real_ip is not None and not _is_trusted_proxy_ip(real_ip, trusted_nets):
            return str(real_ip)

    return peer_raw


class RateLimiter:
    def __init__(self) -> None:
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._redis = None
        if settings.REDIS_URL:
            try:
                import redis

                self._redis = redis.Redis.from_url(
                    settings.REDIS_URL,
                    decode_responses=True,
                    socket_connect_timeout=1.0,
                    socket_timeout=1.0,
                )
            except Exception:
                self._redis = None

    def check(self, key: str, limit: int | None = None, window_seconds: int | None = None) -> None:
        max_req = limit or settings.RATE_LIMIT_REQUESTS
        window = window_seconds or settings.RATE_LIMIT_WINDOW_SECONDS

        if self._redis is not None:
            try:
                redis_key = f"ks:rl:{key}"
                count = self._redis.incr(redis_key)
                if count == 1:
                    self._redis.expire(redis_key, window)
                if count > max_req:
                    raise HTTPException(
                        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                        detail="Too many requests. Please slow down.",
                    )
                return
            except HTTPException:
                raise
            except Exception:
                # Fall back to memory limiter if Redis is unreachable
                pass

        now = time.monotonic()
        bucket = self._buckets[key]
        while bucket and now - bucket[0] > window:
            bucket.popleft()
        if len(bucket) >= max_req:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please slow down.",
            )
        bucket.append(now)

        # Prevent unbounded memory growth across many unique client IPs
        if len(self._buckets) > 2048:
            stale = [
                k for k, q in self._buckets.items() if not q or (now - q[-1]) > window
            ]
            for stale_key in stale:
                self._buckets.pop(stale_key, None)


rate_limiter = RateLimiter()


def enforce_rate_limit(scope: str, limit: int = 30, window_seconds: int = 60):
    def _dep(request: Request) -> None:
        client_ip = get_client_ip(request)
        rate_limiter.check(f"{scope}:{client_ip}", limit=limit, window_seconds=window_seconds)

    return _dep
