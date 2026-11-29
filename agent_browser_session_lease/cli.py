"""CLI for Agent Browser Session Lease."""
import argparse
import json
from typing import List, Optional
from .core import BrowserSessionPolicy, LeaseError, SessionLeaseManager


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Simulate isolated agent browser session lease and teardown")
    parser.add_argument("--agent", default="web-agent", help="Agent identifier")
    parser.add_argument("--task", default="task-1", help="Task identifier")
    parser.add_argument("--domain", default="*.example.com", help="Allowed domain pattern")
    parser.add_argument("--url", default="https://app.example.com/dashboard", help="Target navigation URL")
    parser.add_argument("--ttl", type=int, default=120, help="Lease TTL in seconds")
    args = parser.parse_args(argv)

    mgr = SessionLeaseManager(BrowserSessionPolicy(allowed_domains=(args.domain,)))
    try:
        lease = mgr.acquire(agent_id=args.agent, task_id=args.task, ttl_seconds=args.ttl, now=1000.0)
        mgr.check_navigation(lease.lease_id, args.url, now=1001.0)
        mgr.set_cookie(lease.lease_id, "app.example.com", "sid", "ephemeral", ttl_seconds=60, now=1001.0)
        teardown = mgr.release(lease.lease_id, now=1005.0)
        print(json.dumps({
            "leaseId": lease.lease_id,
            "navigated": args.url,
            "cookiesWiped": teardown.cookies_wiped,
            "tornDown": teardown.torn_down,
        }, indent=2))
        return 0
    except LeaseError as exc:
        print(json.dumps({"error": str(exc)}, indent=2))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
