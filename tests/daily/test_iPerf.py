#!/usr/bin/env python3
#
# MIT License
#
# Copyright (c) 2023 FABRIC Testbed
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# Author: Komal Thareja (kthare10@renci.org)
import json
import os
import re

import pytest
from tests.utils import save_results_json, wait_and_configure_slices
from tests.base_test import _validate_ip
from tests.daily.slice_helper import (
    get_fablib,
    delete_existing_slices,
    get_sites_with_workers,
    create_site_worker_slices,
    get_site_pairs,
    collect_node_ips,
    run_remote_command,
    cleanup_slices,
)

DOCKER_IMAGE = 'pruth/fabric-multitool-rockylinux9:latest'
RUN_TIME = 10
# Minimum receiver throughput for an iperf3 run to count as a pass. The
# default only rejects a run that moved no data; raise it to catch slow paths.
MIN_GBPS = float(os.getenv('IPERF_MIN_GBPS', '0'))

PACKET_LOSS_RE = re.compile(r'(\d+(?:\.\d+)?)% packet loss')


def check_ping(ping_out, ping_err):
    """PASS only on a measured 0% loss.

    A plain substring test for "0% packet loss" also matches "100% packet
    loss", which is how a dead path used to be reported as a pass.
    """
    match = PACKET_LOSS_RE.search(ping_out or '')
    if match and float(match.group(1)) == 0:
        return "PASS"
    if match:
        return f"FAIL: {match.group(1)}% packet loss"
    lines = (ping_out or '').strip().splitlines()
    return f"FAIL: {ping_err or (lines[-1] if lines else 'no ping output')}"


def check_iperf(iperf_out, iperf_err):
    """Parse iperf3 -J output; returns (verdict, receiver Gbps or None).

    The old check only looked for the word "receiver", which iperf3 prints
    even for a run that moved no data.
    """
    try:
        report = json.loads(iperf_out)
    except (TypeError, ValueError):
        lines = (iperf_out or '').strip().splitlines()
        return f"FAIL: {iperf_err or (lines[-1] if lines else 'no iperf3 output')}", None
    if report.get('error'):
        return f"FAIL: {report['error']}", None
    try:
        bps = float(report['end']['sum_received']['bits_per_second'])
    except (KeyError, TypeError, ValueError):
        return "FAIL: iperf3 report has no receiver summary", None
    gbps = round(bps / 1e9, 3)
    if bps <= 0:
        return "FAIL: 0 bits/sec received", gbps
    if gbps < MIN_GBPS:
        return f"FAIL: {gbps} Gbps below minimum {MIN_GBPS} Gbps", gbps
    return "PASS", gbps


@pytest.fixture(scope="module")
def fablib():
    return get_fablib()


def test_site_worker_pair_ping_iperf(fablib):
    results = {}

    # Step 1: Cleanup any old slices
    delete_existing_slices(fablib)

    # Step 2: Discover all active sites and workers
    sites = get_sites_with_workers(fablib)

    # Step 3: Create slices for each (site, worker) pair
    slices, failed_slices = create_site_worker_slices(fablib, sites)

    # Step 4: Wait for all slices and configure them. A slice that never
    # became usable is a provisioning failure, not a network one, so it is
    # reported with the creation failures and left out of the pairing. It is
    # also not deleted, so it stays available for inspection.
    for name, error in wait_and_configure_slices(slices).items():
        failed_slices[name] = error
        slices.pop(name, None)

    # Step 5: Collect IPs and define test pairs
    ip_map = collect_node_ips(slices)
    pairs = get_site_pairs(slices)

    print("\nRunning ping and iperf3 tests across all slice pairs...")
    slices_to_keep = []

    for src, dst in pairs:
        if src == dst:
            continue  # Skip same-slice tests

        # post_boot_config() already ran once per slice in step 4. Calling it
        # again here re-ran every post-boot task (upload, host_tune.sh,
        # enable_docker.sh) twice per pair, which dominated the runtime.
        src_node = slices[src].get_node("node")
        dst_node = slices[dst].get_node("node")
        dst_ip = _validate_ip(ip_map[dst])
        pair_key = f"{src}->{dst}"

        print(f"Testing {pair_key}...")

        pair_result = {"ping": None, "iperf3": None, "iperf3_gbps": None}

        # Ping test
        ping_cmd = f"ping -c 4 -W 1 {dst_ip}"
        ping_out, ping_err = run_remote_command(src_node, ping_cmd)
        pair_result["ping"] = check_ping(ping_out, ping_err)

        # Start iperf3 server on destination
        iperf_cmd_server = f"docker run -d --rm --network host {DOCKER_IMAGE} iperf3 -s -1 > /dev/null 2>&1"
        run_remote_command(dst_node, iperf_cmd_server)

        # Run iperf3 client on source, JSON output so throughput can be parsed
        iperf_cmd_client = f"docker run --rm --network host {DOCKER_IMAGE} " \
                           f"iperf3 -c {dst_ip} -P 4 -t {RUN_TIME} -O 10 -J"
        iperf_out, iperf_err = run_remote_command(src_node, iperf_cmd_client)
        pair_result["iperf3"], pair_result["iperf3_gbps"] = check_iperf(iperf_out, iperf_err)
        print(f"  ping: {pair_result['ping']} | iperf3: {pair_result['iperf3']} "
              f"({pair_result['iperf3_gbps']} Gbps)")

        if "FAIL" in pair_result["ping"] or "FAIL" in pair_result["iperf3"]:
            pair_result[slices[src].get_name()] = slices[src].get_slice_id()
            pair_result[slices[dst].get_name()] = slices[dst].get_slice_id()
            slices_to_keep.append(slices[src].get_slice_id())
            slices_to_keep.append(slices[dst].get_slice_id())

        results[pair_key] = pair_result

    # Step 6: Save results
    save_results_json(results)
    save_results_json(failed_slices, "slice_creation_failures.json")

    # Step 7: Summary and cleanup
    print("TEST SUMMARY==========================================================================================")
    if failed_slices:
        print("\nFAILED - Slice Creation")
        for s_name, error in failed_slices.items():
            print(f" - {s_name}: {error}")
    else:
        print("\nPASS - Slice Creation")

    ping_failures = {pair: r for pair, r in results.items() if "FAIL" in r["ping"]}
    if ping_failures or len(ping_failures):
        print("\nFAILED - Ping")
        for k, v in ping_failures.items():
            print(f"{k}: {v}")
    else:
        print("\nPASS - Ping")

    iperf3_failures = {pair: r for pair, r in results.items() if "FAIL" in r["iperf3"]}
    if iperf3_failures or len(iperf3_failures):
        print("\nFAILED - iPerf3")
        for k, v in iperf3_failures.items():
            print(f"{k}: {v}")
    else:
        print("\nPASS - iPerf3")

    failed = {pair: r for pair, r in results.items() if "FAIL" in r["ping"] or "FAIL" in r["iperf3"]}
    cleanup_slices(slices, slices_to_keep)

    assert not failed and not failed_slices, (
        f"Some tests failed.\n"
        f"Failed slice pairs: {', '.join(failed.keys()) if failed else 'None'}\n"
        f"Failed to create slices: {', '.join(failed_slices.keys()) if failed_slices else 'None'}"
    )
    print("TEST SUMMARY==========================================================================================")

