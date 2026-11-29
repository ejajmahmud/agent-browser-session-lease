"""Core browser-context lease manager with domain allowlists, cookie TTLs, and teardown."""
import ipaddress
import os
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse


class LeaseError(ValueError):
    """Base error for browser session lease failures."""


class LeaseQuotaError(LeaseError):
    """Raised when concurrent browser lease limits are exhausted."""


class DomainPolicyError(LeaseError):
    """Raised when a URL or cookie domain violates the lease allowlist."""


@dataclass
class BrowserSessionPolicy:
    max_concurrent_leases: int = 5
    default_ttl_seconds: int = 300
    max_ttl_seconds: int = 1800
    allowed_domains: Tuple[str, ...] = ()
    allow_localhost: bool = False
    storage_root: Optional[str] = None

    def __post_init__(self) -> None:
        if self.max_concurrent_leases < 1:
            raise LeaseError("max_concurrent_leases must be >= 1")
        if self.default_ttl_seconds < 1 or self.max_ttl_seconds < self.default_ttl_seconds:
            raise LeaseError("Invalid TTL policy configuration")


@dataclass
class _CookieEntry:
    domain: str
    name: str
    value: str
    expires_at: float


@dataclass
class BrowserLease:
    lease_id: str
    agent_id: str
    task_id: str
    profile_dir: Optional[str]
    allowed_domains: Tuple[str, ...]
    created_at: float
    expires_at: float
    cookies: Dict[Tuple[str, str], _CookieEntry] = field(default_factory=dict)
    visited_urls: List[str] = field(default_factory=list)
    torn_down: bool = False


@dataclass
class TeardownRecord:
    lease_id: str
    agent_id: str
    task_id: str
    cookies_wiped: int
    profile_removed: bool
    torn_down_at: float
    torn_down: bool = True


class SessionLeaseManager:
    """Manages isolated browser session leases, navigation allowlists, and credential teardown."""

    def __init__(self, policy: Optional[BrowserSessionPolicy] = None):
        self.policy = policy or BrowserSessionPolicy()
        self._leases: Dict[str, BrowserLease] = {}
        self._teardowns: List[TeardownRecord] = []

    @staticmethod
    def _domain_matches(host: str, pattern: str) -> bool:
        h = host.lower().strip(".")
        p = pattern.lower().strip()
        if p.startswith("*."):
            base = p[2:]
            return h == base or h.endswith("." + base)
        return h == p

    def _validate_host(self, host: str, allowlist: Tuple[str, ...]) -> None:
        h = host.lower()
        if not h:
            raise DomainPolicyError("Empty hostname is disallowed")
        if not self.policy.allow_localhost:
            if h in ("localhost",) or h.endswith(".local") or h.endswith(".internal"):
                raise DomainPolicyError(f"Local/internal host {h!r} is disallowed")
            ip_obj = None
            try:
                ip_obj = ipaddress.ip_address(h)
            except ValueError:
                ip_obj = None
            if ip_obj is not None and (
                ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved
            ):
                raise DomainPolicyError(f"Non-public IP {h!r} is disallowed")
        if allowlist and not any(self._domain_matches(h, pat) for pat in allowlist):
            raise DomainPolicyError(f"Host {h!r} is outside lease domain allowlist {allowlist!r}")

    def reap_expired(self, now: Optional[float] = None) -> List[TeardownRecord]:
        ts = time.time() if now is None else float(now)
        expired_ids = [lid for lid, lease in self._leases.items() if ts >= lease.expires_at]
        return [self.release(lid, now=ts) for lid in expired_ids]

    def acquire(
        self,
        agent_id: str,
        task_id: str,
        allowed_domains: Optional[Iterable[str]] = None,
        ttl_seconds: Optional[int] = None,
        now: Optional[float] = None,
    ) -> BrowserLease:
        if not agent_id or not task_id:
            raise LeaseError("agent_id and task_id must be non-empty")
        ts = time.time() if now is None else float(now)
        self.reap_expired(now=ts)

        if len(self._leases) >= self.policy.max_concurrent_leases:
            raise LeaseQuotaError(
                f"Concurrent browser lease cap reached ({self.policy.max_concurrent_leases})"
            )

        ttl = self.policy.default_ttl_seconds if ttl_seconds is None else int(ttl_seconds)
        if ttl < 1 or ttl > self.policy.max_ttl_seconds:
            raise LeaseError(f"ttl_seconds={ttl} outside [1, {self.policy.max_ttl_seconds}]")

        req_domains = tuple(allowed_domains) if allowed_domains is not None else self.policy.allowed_domains
        if self.policy.allowed_domains and allowed_domains is not None:
            for d in req_domains:
                probe = d[2:] if d.startswith("*.") else d
                if not any(self._domain_matches(probe, gp) for gp in self.policy.allowed_domains):
                    raise DomainPolicyError(f"Requested domain {d!r} exceeds global policy allowlist")

        lease_id = f"lease-{uuid.uuid4().hex[:12]}"
        profile_dir: Optional[str] = None
        if self.policy.storage_root:
            p = Path(self.policy.storage_root) / lease_id
            p.mkdir(parents=True, exist_ok=True)
            profile_dir = str(p)

        lease = BrowserLease(
            lease_id=lease_id,
            agent_id=agent_id,
            task_id=task_id,
            profile_dir=profile_dir,
            allowed_domains=req_domains,
            created_at=ts,
            expires_at=ts + float(ttl),
        )
        self._leases[lease_id] = lease
        return lease

    def _require_active(self, lease_id: str, now: Optional[float] = None) -> BrowserLease:
        ts = time.time() if now is None else float(now)
        lease = self._leases.get(lease_id)
        if lease is None or lease.torn_down:
            raise LeaseError(f"Unknown or torn-down lease {lease_id!r}")
        if ts >= lease.expires_at:
            self.release(lease_id, now=ts)
            raise LeaseError(f"Lease {lease_id!r} expired and has been torn down")
        return lease

    def check_navigation(self, lease_id: str, url: str, now: Optional[float] = None) -> str:
        lease = self._require_active(lease_id, now=now)
        parsed = urlparse(url)
        if parsed.scheme.lower() != "https":
            if not (self.policy.allow_localhost and parsed.scheme.lower() == "http" and (parsed.hostname or "") in ("localhost", "127.0.0.1")):
                raise DomainPolicyError(f"Navigation scheme must be https (got {parsed.scheme!r})")
        self._validate_host(parsed.hostname or "", lease.allowed_domains)
        lease.visited_urls.append(url)
        return url

    def set_cookie(
        self,
        lease_id: str,
        domain: str,
        name: str,
        value: str,
        ttl_seconds: Optional[int] = None,
        now: Optional[float] = None,
    ) -> None:
        ts = time.time() if now is None else float(now)
        lease = self._require_active(lease_id, now=ts)
        self._validate_host(domain, lease.allowed_domains)
        cookie_exp = lease.expires_at if ttl_seconds is None else min(lease.expires_at, ts + float(ttl_seconds))
        if cookie_exp <= ts:
            raise LeaseError("Cookie TTL must be positive")
        lease.cookies[(domain.lower(), name)] = _CookieEntry(
            domain=domain.lower(), name=name, value=value, expires_at=cookie_exp
        )

    def get_cookies(self, lease_id: str, domain: str, now: Optional[float] = None) -> Dict[str, str]:
        ts = time.time() if now is None else float(now)
        lease = self._require_active(lease_id, now=ts)
        target = domain.lower()
        result: Dict[str, str] = {}
        for key in list(lease.cookies.keys()):
            entry = lease.cookies[key]
            if ts >= entry.expires_at:
                del lease.cookies[key]
                continue
            if target == entry.domain or target.endswith("." + entry.domain):
                result[entry.name] = entry.value
        return result

    def release(self, lease_id: str, now: Optional[float] = None) -> TeardownRecord:
        ts = time.time() if now is None else float(now)
        lease = self._leases.pop(lease_id, None)
        if lease is None:
            raise LeaseError(f"Lease {lease_id!r} not found")
        wiped = len(lease.cookies)
        lease.cookies.clear()
        removed = False
        if lease.profile_dir and os.path.exists(lease.profile_dir):
            shutil.rmtree(lease.profile_dir, ignore_errors=True)
            removed = True
        lease.torn_down = True
        rec = TeardownRecord(
            lease_id=lease.lease_id,
            agent_id=lease.agent_id,
            task_id=lease.task_id,
            cookies_wiped=wiped,
            profile_removed=removed,
            torn_down_at=ts,
        )
        self._teardowns.append(rec)
        return rec

    def active_count(self) -> int:
        return len(self._leases)
