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
import random
import re
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from fabrictestbed_extensions.fablib.fablib import FablibManager
from fabrictestbed_extensions.fablib.slice import Slice

from tests.base_test import fabric_rc, fim_lock

SLICE_PREFIX = "iperf"
DEFAULT_IMAGE = "default_ubuntu_22"
NIC_MODEL = "NIC_Basic"
MAX_PARALLEL = 4


def parse_avoid(raw):
    """Turn FABRIC_AVOID into a set of site names.

    Jenkins exports it as a JSON list ('["EDUKY"]') while base_test.py sets a
    plain string ('EDUKY'), so accept both, plus comma/space separated lists.
    """
    if not raw or not raw.strip():
        return {"EDUKY"}
    try:
        value = json.loads(raw)
        if isinstance(value, str):
            value = [value]
        if isinstance(value, list):
            return {str(v).strip() for v in value if str(v).strip()}
    except ValueError:
        pass
    return {s for s in re.split(r"[\s,]+", raw) if s}


avoid = parse_avoid(os.getenv('FABRIC_AVOID'))


def get_fablib(fabric_rc=fabric_rc):
    return FablibManager(fabric_rc=fabric_rc)


def delete_existing_slices(fablib):
    for slice_obj in fablib.get_slices():
        if slice_obj.get_name().startswith(SLICE_PREFIX):
            print(f"Deleting existing slice: {slice_obj.get_name()}")
            try:
                slice_obj.delete()
            except Exception as e:
                print(f"Error deleting slice: {e}")


def get_sites_with_workers(fablib):
    return [site for site in fablib.list_sites(output="list") if site.get("state") == "Active"]


def collect_workers(fablib, sites):
    """Every active (site, worker) the test may use, honouring FABRIC_AVOID."""
    workers = []
    for site in sites:
        if site.get("state") != "Active":
            continue
        if site.get("name") in avoid:
            print(f"Skipping {site.get('name')}: listed in FABRIC_AVOID")
            continue
        # ResourcesV2: hosts are exposed via get_hosts_by_site() as
        # {host_name: host_dict}
        for h in fablib.get_resources().get_hosts_by_site(site["name"]).values():
            if h.get("state") != "Active":
                continue
            workers.append((site["name"], h.get("name")))
    return sorted(workers)


def round_robin_by_site(workers):
    """Order workers as site1-w1, site2-w1, ..., site1-w2, site2-w2, ...

    Neighbours in this order sit on different sites, so pairing consecutive
    entries yields cross-site pairs, and a window over it spreads across
    many sites instead of exhausting one site's workers first.
    """
    by_site = {}
    for site, host in sorted(workers):
        by_site.setdefault(site, []).append((site, host))
    ordered = []
    depth = max((len(v) for v in by_site.values()), default=0)
    for level in range(depth):
        for site in sorted(by_site):
            if level < len(by_site[site]):
                ordered.append(by_site[site][level])
    return ordered


def select_daily_pairs(workers, max_pairs, day=None):
    """Pick up to max_pairs disjoint cross-site worker pairs for today.

    Each day takes the next window of 2 * max_pairs workers from the
    round-robin order, so every worker is exercised over
    ceil(workers / (2 * max_pairs)) days; partners within the window are
    shuffled per day so the site-to-site paths tested vary over time. The rotation is keyed to the UTC
    day and keeps no state, because Jenkins wipes the workspace before each
    build. max_pairs <= 0 pairs every worker, as the old full sweep did.
    """
    ordered = round_robin_by_site(workers)
    if len(ordered) < 2:
        return []
    want = len(ordered) if max_pairs <= 0 else min(2 * max_pairs, len(ordered))
    want -= want % 2
    day = int(time.time() // 86400) if day is None else day
    start = (day * want) % len(ordered)
    window = [ordered[(start + i) % len(ordered)] for i in range(want)]

    # Shuffle partners with a day-seeded RNG. Pairing neighbours in the
    # round-robin order, with a window that always moves by an even amount,
    # gave every worker the same partner in every cycle, so only a handful
    # of the site-to-site paths were ever tested. The seed keeps a given
    # day's pairs reproducible.
    pool = list(window)
    random.Random(day).shuffle(pool)

    pairs = []
    while len(pool) >= 2:
        src = pool.pop(0)
        # Prefer a partner on another site; fall back to any worker only
        # when the remaining pool is all one site.
        idx = next((i for i, w in enumerate(pool) if w[0] != src[0]), 0)
        pairs.append((src, pool.pop(idx)))

    # The greedy pass can strand a same-site pair at the end. Swap its
    # destination with another pair's when that leaves both cross-site.
    for i, (a, b) in enumerate(pairs):
        if a[0] != b[0]:
            continue
        for j, (c, d) in enumerate(pairs):
            if j != i and a[0] != d[0] and c[0] != b[0]:
                pairs[i], pairs[j] = (a, d), (c, b)
                break
    return pairs


def create_slice(site_name, worker):
    slice_name = f"{SLICE_PREFIX}-{worker}-{int(time.time())}"
    try:
        with fim_lock:
            fablib = get_fablib()

            slice_obj = fablib.new_slice(name=slice_name)
            node = slice_obj.add_node(name="node", site=site_name, cores=4, ram=16, disk=100,
                                      image="docker_rocky_8",
                                      host=worker)
            node.add_fabnet(net_type="IPv4", nic_type='NIC_Basic')
            node.add_post_boot_upload_directory('../scripts/node_tools', '.')
            node.add_post_boot_execute('sudo node_tools/host_tune.sh')
            node.add_post_boot_execute('node_tools/enable_docker.sh {{ _self_.image }} ')

            try:
                slice_obj.validate()
            except Exception as e:
                print(f"Validation failed for {slice_name}: {e}")
                return slice_name, str(e)

            print(f"Submitting slice {slice_name}")
            slice_obj.submit(wait=False)
            return slice_name, slice_obj
    except Exception as e:
        print(f"Failed to create slice for {site_name}@{worker}: {e}")
        traceback.print_exc()
        return slice_name, str(e)


def create_worker_slices(workers):
    """Create one slice per (site, worker).

    Returns (slices, failed_slices, worker_to_slice) where worker_to_slice
    maps each (site, worker) to the slice name created for it.
    """
    slices = {}
    failed_slices = {}
    worker_to_slice = {}

    with ThreadPoolExecutor(max_workers=MAX_PARALLEL) as executor:
        futures = {executor.submit(create_slice, site, host): (site, host)
                   for site, host in workers}
        for future in as_completed(futures):
            site_worker = futures[future]
            try:
                slice_name, slice_obj_or_error = future.result()
                worker_to_slice[site_worker] = slice_name
                if isinstance(slice_obj_or_error, Slice):
                    slices[slice_name] = slice_obj_or_error
                else:
                    failed_slices[slice_name] = slice_obj_or_error
            except Exception as e:
                print(f"Exception for {site_worker}: {e}")
    return slices, failed_slices, worker_to_slice


def collect_node_ips(slices):
    addrs = {}
    for name, slice_obj in slices.items():
        for node in slice_obj.get_nodes():
            ip = node.get_interface(network_name=f'FABNET_IPv4_{node.get_site()}').get_ip_addr()
            addrs[name] = str(ip)
        #ip = slice_obj.get_l3network("net").get_available_ips()[0]
        #addrs[name] = str(ip)
    return addrs


def run_remote_command(node, cmd):
    try:
        stdout, stderr = node.execute(cmd)
        return stdout.strip(), stderr.strip()
    except Exception as e:
        return "", str(e)


def cleanup_slices(slices, slices_to_keep):
    for name, slice_obj in slices.items():
        try:
            if slice_obj.get_slice_id() in slices_to_keep:
                continue
            print(f"Deleting slice {name}")
            slice_obj.delete()
        except Exception as e:
            print(f"Error deleting slice {name}: {e}")

