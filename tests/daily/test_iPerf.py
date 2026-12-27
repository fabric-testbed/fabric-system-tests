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
    collect_workers,
    select_daily_pairs,
    create_worker_slices,
    collect_node_ips,
    run_remote_command,
    cleanup_slices,
)

DOCKER_IMAGE = 'pruth/fabric-multitool-rockylinux9:latest'
RUN_TIME = 10
# Minimum receiver throughput for an iperf3 run to count as a pass. The
# default only rejects a run that moved no data; raise it to catch slow paths.
MIN_GBPS = float(os.getenv('IPERF_MIN_GBPS', '0'))
# Worker pairs tested per run (two slices each). The pairs rotate daily so the
# whole testbed is covered over several runs; 0 pairs every worker in one run.
MAX_PAIRS = int(os.getenv('IPERF_MAX_PAIRS', '16'))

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


def short_name(slice_name):
    """iperf-star-w3.fabric-testbed.net-1798405337 -> star-w3"""
    name = re.sub(r'^iperf-', '', slice_name)
    name = re.sub(r'-\d+$', '', name)
    return name.split('.')[0]


def clip(text, width):
    text = ' '.join(str(text).split())
    return text if len(text) <= width else text[:width - 3] + '...'


def print_summary(results, failed_slices, usable_slices, planned_pairs=None, total_workers=None):
    """Print a compact, scannable summary; the verdict lines come last.

    The Jenkins Slack notification quotes the tail of the build log, so the
    headline counts and the overall RESULT line are printed at the end.
    """
    bar = '=' * 100
    failed_pairs = {k: r for k, r in results.items()
                    if "FAIL" in r["ping"] or "FAIL" in r["iperf3"]}
    ping_fail = sum(1 for r in results.values() if "FAIL" in r["ping"])
    iperf_fail = sum(1 for r in results.values() if "FAIL" in r["iperf3"])
    rates = sorted(r["iperf3_gbps"] for r in results.values()
                   if r.get("iperf3_gbps") is not None and "FAIL" not in r["iperf3"])
    covered = {r["src"] for r in results.values()} | {r["dst"] for r in results.values()}

    print(f"\nTEST SUMMARY{bar}")

    if results:
        print("\nPAIR RESULTS (failures first, then slowest first)")
        print(f"  {'SOURCE':<14} {'DEST':<14} {'PING':<6} {'GBPS':>7}  RESULT")
        ordered = sorted(results.values(), key=lambda r: (
            not ("FAIL" in r["ping"] or "FAIL" in r["iperf3"]),
            r["iperf3_gbps"] if r.get("iperf3_gbps") is not None else -1))
        for r in ordered:
            ping = "PASS" if r["ping"] == "PASS" else "FAIL"
            gbps = f"{r['iperf3_gbps']:.2f}" if r.get("iperf3_gbps") is not None else "-"
            if ping == "PASS" and r["iperf3"] == "PASS":
                verdict = "PASS"
            else:
                reasons = [x for x in (r["ping"], r["iperf3"]) if "FAIL" in x]
                verdict = clip("; ".join(reasons), 70)
            print(f"  {r['src']:<14} {r['dst']:<14} {ping:<6} {gbps:>7}  {verdict}")

    if failed_slices:
        print("\nFAILED SLICES (kept for inspection)")
        for name, error in sorted(failed_slices.items()):
            print(f"  {short_name(name):<14} {clip(error, 84)}")

    total = usable_slices + len(failed_slices)
    print(f"\n{bar}")
    print(f"Slices    : {total} requested, {usable_slices} usable, {len(failed_slices)} failed")
    planned = f"{planned_pairs} planned, " if planned_pairs is not None else ""
    print(f"Pairs     : {planned}{len(results)} tested, {len(results) - len(failed_pairs)} passed, "
          f"{len(failed_pairs)} failed (ping {ping_fail}, iperf3 {iperf_fail})")
    pool = f" (testbed has {total_workers} eligible workers; pairs rotate daily)" if total_workers else ""
    print(f"Coverage  : {len(covered)} of {usable_slices} usable workers exercised this run{pool}")
    if rates:
        median = rates[len(rates) // 2] if len(rates) % 2 else \
            round((rates[len(rates) // 2 - 1] + rates[len(rates) // 2]) / 2, 3)
        print(f"Throughput: min {rates[0]:.2f} / median {median:.2f} / max {rates[-1]:.2f} Gbps "
              f"over {len(rates)} pair(s)")
    else:
        print("Throughput: no successful iperf3 runs")
    if failed_pairs or failed_slices:
        bits = []
        if failed_pairs:
            bits.append(f"{len(failed_pairs)} pair(s): " + ", ".join(
                f"{r['src']}->{r['dst']}" for r in failed_pairs.values()))
        if failed_slices:
            bits.append(f"{len(failed_slices)} slice(s): " + ", ".join(
                sorted(short_name(n) for n in failed_slices)))
        print("RESULT    : FAIL - " + " | ".join(bits))
    else:
        print("RESULT    : PASS")
    print(bar)
    return failed_pairs


@pytest.fixture(scope="module")
def fablib():
    return get_fablib()


def test_site_worker_pair_ping_iperf(fablib):
    results = {}

    # Step 1: Cleanup any old slices
    delete_existing_slices(fablib)

    # Step 2: Discover eligible workers and pick today's cross-site pairs
    workers = collect_workers(fablib, get_sites_with_workers(fablib))
    worker_pairs = select_daily_pairs(workers, MAX_PAIRS)
    print(f"\nSelected {len(worker_pairs)} pair(s) from {len(workers)} eligible workers "
          f"(IPERF_MAX_PAIRS={MAX_PAIRS}):")
    for (src_site, src_host), (dst_site, dst_host) in worker_pairs:
        print(f"  {src_host} ({src_site}) -> {dst_host} ({dst_site})")

    # Step 3: Create slices only for the workers in today's pairs
    chosen = [w for pair in worker_pairs for w in pair]
    slices, failed_slices, worker_to_slice = create_worker_slices(chosen)

    # Step 4: Wait for all slices and configure them. A slice that never
    # became usable is a provisioning failure, not a network one, so it is
    # reported with the creation failures and left out of the pairing. It is
    # also not deleted, so it stays available for inspection.
    for name, error in wait_and_configure_slices(slices).items():
        failed_slices[name] = error
        slices.pop(name, None)

    # Step 5: Collect IPs and define test pairs
    ip_map = collect_node_ips(slices)
    pairs = [(worker_to_slice.get(a), worker_to_slice.get(b)) for a, b in worker_pairs]
    pairs = [(a, b) for a, b in pairs if a in slices and b in slices]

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

        pair_result = {"src": short_name(src), "dst": short_name(dst),
                       "ping": None, "iperf3": None, "iperf3_gbps": None}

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
    failed = print_summary(results, failed_slices, usable_slices=len(slices),
                           planned_pairs=len(worker_pairs), total_workers=len(workers))
    cleanup_slices(slices, slices_to_keep)

    assert not failed and not failed_slices, (
        f"{len(failed)} pair(s) and {len(failed_slices)} slice(s) failed; "
        f"see the TEST SUMMARY above"
    )
