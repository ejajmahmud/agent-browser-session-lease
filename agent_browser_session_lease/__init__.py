"""Agent Browser Session Lease: isolated profiles, domain allowlists, cookie TTLs, and teardown."""
from .core import (
    BrowserLease,
    BrowserSessionPolicy,
    DomainPolicyError,
    LeaseError,
    LeaseQuotaError,
    SessionLeaseManager,
    TeardownRecord,
)
__version__ = "0.1.0"
