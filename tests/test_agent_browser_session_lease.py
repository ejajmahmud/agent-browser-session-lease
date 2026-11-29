import contextlib
import io
import json
import os
import tempfile
import unittest
from agent_browser_session_lease import (
    BrowserSessionPolicy,
    DomainPolicyError,
    LeaseError,
    LeaseQuotaError,
    SessionLeaseManager,
)
from agent_browser_session_lease.cli import main


class TestAgentBrowserSessionLease(unittest.TestCase):
    def test_acquire_navigate_cookie_ttl_and_teardown(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr = SessionLeaseManager(BrowserSessionPolicy(allowed_domains=("*.example.com",), storage_root=tmp))
            lease = mgr.acquire("agent-a", "t-1", ttl_seconds=60, now=100.0)
            self.assertTrue(os.path.isdir(lease.profile_dir))
            mgr.check_navigation(lease.lease_id, "https://sub.example.com/home", now=105.0)
            mgr.set_cookie(lease.lease_id, "sub.example.com", "auth", "secret", ttl_seconds=20, now=105.0)
            self.assertEqual(mgr.get_cookies(lease.lease_id, "sub.example.com", now=110.0), {"auth": "secret"})
            self.assertEqual(mgr.get_cookies(lease.lease_id, "sub.example.com", now=126.0), {})
            rec = mgr.release(lease.lease_id, now=130.0)
            self.assertTrue(rec.profile_removed)
            self.assertFalse(os.path.exists(lease.profile_dir))

    def test_concurrency_cap_and_auto_reap(self):
        mgr = SessionLeaseManager(BrowserSessionPolicy(max_concurrent_leases=2))
        l1 = mgr.acquire("a1", "t1", ttl_seconds=10, now=100.0)
        mgr.acquire("a2", "t2", ttl_seconds=50, now=100.0)
        with self.assertRaises(LeaseQuotaError):
            mgr.acquire("a3", "t3", ttl_seconds=50, now=105.0)
        l3 = mgr.acquire("a3", "t3", ttl_seconds=50, now=111.0)
        self.assertEqual(mgr.active_count(), 2)
        with self.assertRaises(LeaseError):
            mgr.check_navigation(l1.lease_id, "https://example.com", now=112.0)
        self.assertIsNotNone(l3.lease_id)

    def test_domain_allowlist_and_ssrf_blocks(self):
        mgr = SessionLeaseManager(BrowserSessionPolicy(allowed_domains=("docs.example.com",)))
        lease = mgr.acquire("a1", "t1", now=100.0)
        with self.assertRaises(DomainPolicyError):
            mgr.check_navigation(lease.lease_id, "http://docs.example.com/x", now=101.0)
        with self.assertRaises(DomainPolicyError):
            mgr.check_navigation(lease.lease_id, "https://evil.org/x", now=101.0)
        with self.assertRaises(DomainPolicyError):
            mgr.acquire("a2", "t2", allowed_domains=("evil.org",), now=101.0)

    def test_blocks_private_ip_navigation_without_allowlist(self):
        mgr = SessionLeaseManager(BrowserSessionPolicy())
        lease = mgr.acquire("a1", "t1", now=100.0)
        with self.assertRaises(DomainPolicyError):
            mgr.check_navigation(lease.lease_id, "https://169.254.169.254/latest", now=101.0)

    def test_cli_main_pass_and_blocked(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = main([])
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(buf.getvalue())["tornDown"])

        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            rc2 = main(["--url", "https://evil.org/login"])
        self.assertEqual(rc2, 1)


if __name__ == "__main__":
    unittest.main()
