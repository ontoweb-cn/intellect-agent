#!/usr/bin/env python3
"""Standalone R-02 real loopback OAuth acceptance runner (TC-HRH-B3).

Starts real loopback HTTP servers (aiohttp on an ephemeral 127.0.0.1 port) and
drives Intellect's real MCP OAuth provider/storage stack through:

1. initial flow: RFC 9728 PRM discovery -> RFC 8414 AS metadata discovery ->
   RFC 7591 DCR -> authorize redirect + PKCE -> token exchange -> authorized
   resource request -> URL-bound token/client/meta files;
2. refresh flow: expired token cold-load -> real refresh_token grant ->
   rotated tokens persisted, no re-discovery/re-registration/re-authorization;
3. URL switch: same server name pointed at a new URL ignores the old token /
   client registration / metadata, never sends the old bearer token, and runs
   a fresh discovery + registration + authorization for the new URL.

Only the human browser UI is replaced: a programmatic browser issues the real
HTTP GET to ``/authorize``, captures the 302 Location, and delivers the real
HTTP GET to the production loopback callback listener
(``tools.mcp_oauth._wait_for_callback`` + ``_make_callback_handler`` bound to
the provider's own callback port). The callback handler is not replaced and
the SDK validates state + ``iss`` end to end. Everything runs on 127.0.0.1
with synthetic tokens; no public network or real credentials are used.

Run from anywhere:
    .venv/bin/python tests/e2e-tests/results/hermes-ref-hardening/r02_loopback_oauth_acceptance.py

Writes ``r02_loopback_oauth_transcript.json`` next to this script and exits
non-zero on any failed assertion.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path


HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _print_summary(results: dict) -> None:
    initial = results["initial_flow"]
    print(
        "[initial_flow] "
        f"PRM={initial['protocol']['prm_requests']} "
        f"ASM={initial['protocol']['asm_requests']} "
        f"DCR={initial['protocol']['dcr_requests']} "
        f"authorize={len(initial['protocol']['authorize_requests'])} "
        f"callback_handler={initial['callback']['handler']} "
        f"callback_port={initial['callback']['port']} "
        f"callback_deliveries={len(initial['callback']['deliveries'])} "
        f"token_grants={[t['grant_type'] for t in initial['protocol']['token_requests']]} "
        f"resource_statuses={[(r['path'], r['status'], r['had_authorization']) for r in initial['protocol']['resource_requests']]}"
    )
    print(
        "[initial_flow] callback: "
        f"redirect_uri={initial['callback']['redirect_uri']} "
        f"deliveries={initial['callback']['deliveries']}"
    )
    print(
        "[initial_flow] storage: "
        f"token_resource={initial['storage']['token_resource']} "
        f"client={initial['storage']['client_id']} "
        f"access_token={initial['storage']['access_token']} "
        f"refresh_token={initial['storage']['refresh_token']}"
    )
    refresh = results["refresh_flow"]
    print(
        "[refresh_flow] "
        f"token_grants={[t['grant_type'] for t in refresh['protocol']['token_requests']]} "
        f"refresh_used={refresh['refresh']['refresh_token_in']} "
        f"new_access={refresh['refresh']['new_access_token']} "
        f"new_refresh={refresh['refresh']['new_refresh_token']} "
        f"no_rediscovery={refresh['refresh']['no_rediscovery_or_reauth']}"
    )
    switch = results["url_switch_flow"]
    print(
        "[url_switch_flow] "
        f"old={switch['url_switch']['old_url']} "
        f"new={switch['url_switch']['new_url']} "
        f"DCR={switch['protocol']['dcr_requests']} "
        f"old_token_sent_to_new_url={switch['url_switch']['old_token_sent_to_new_url']} "
        f"new_access={switch['url_switch']['new_access_token']} "
        f"new_client={switch['url_switch']['new_client_id']}"
    )
    print(
        "[url_switch_flow] resource requests: "
        f"{[(r['path'], r['status'], r['had_authorization']) for r in switch['protocol']['resource_requests']]}"
    )


def main() -> int:
    started = time.time()
    # Isolate before importing Intellect modules so no real ~/.intellect is touched.
    with tempfile.TemporaryDirectory(prefix="hrh-r02-loopback-") as tmp:
        os.environ["INTELLECT_HOME"] = tmp
        from tests.tools._loopback_oauth_harness import run_all_flows

        results = asyncio.run(run_all_flows(Path(tmp)))

    # Every endpoint used in this acceptance must be loopback.
    for scenario in ("initial_flow", "refresh_flow", "url_switch_flow"):
        for label, url in results[scenario]["endpoints"].items():
            if not url.startswith("http://127.0.0.1:"):
                raise AssertionError(
                    f"non-loopback endpoint in {scenario}.{label}: {url}"
                )

    now = datetime.now(timezone.utc)
    results["status"] = "passed"
    results["ran_at_utc"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    results["duration_seconds"] = round(time.time() - started, 3)
    results["runner"] = (
        "tests/e2e-tests/results/hermes-ref-hardening/"
        "r02_loopback_oauth_acceptance.py"
    )

    out_path = HERE / "r02_loopback_oauth_transcript.json"
    out_path.write_text(
        json.dumps(results, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    _print_summary(results)
    print(
        "environment: loopback_only=True external_network=False "
        "browser_ui_replaced=True callback_handler=production"
    )
    print(f"transcript: {out_path}")
    print(
        f"[PASS] R-02 loopback OAuth acceptance completed in "
        f"{results['duration_seconds']}s at {results['ran_at_utc']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
