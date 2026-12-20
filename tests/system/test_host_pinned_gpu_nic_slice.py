#!/usr/bin/env python3
#
# MIT License
#
# Copyright (c) 2026 FABRIC Testbed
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

import random
from ipaddress import IPv4Network

from tests.base_test import BaseTest

# Host availability column -> component model
GPUS = {'tesla_t4_available': 'GPU_TeslaT4', 'rtx6000_available': 'GPU_RTX6000', 'a30_available': 'GPU_A30',
        'a40_available': 'GPU_A40'}
NICS = {'nic_connectx_6_available': 'NIC_ConnectX_6', 'nic_connectx_5_available': 'NIC_ConnectX_5'}


def as_set(value) -> set:
    """A label that may be one value or a list of them (a dedicated NIC has one PCI function per port)."""
    if not value:
        return set()
    return {value} if isinstance(value, str) else set(value)


class HostPinnedGpuNicSliceTest(BaseTest):
    """
    On each of two sites, a VM pinned to one physical host with a GPU and a dedicated NIC passed through,
    the two NICs joined by an L2STS network.

    Covers placement on a requested host, and a VM holding PCI devices of more than one type: each comes from
    the same host, gets its own PCI address (bdf) and NUMA node, and shows up in the VM.
    """
    def setUp(self):
        self.prefix = "HostPinnedGpuNic"
        super(HostPinnedGpuNicSliceTest, self).setUp()
        self.addCleanup(self.delete_if_left)

    def delete_if_left(self):
        """Delete the slice if a failed check left it allocated; a passing test has already deleted it."""
        try:
            if self._slice.get_slice_id() is None:
                return
            self._slice.update()
            if self._slice.get_state() not in ("Closing", "Dead"):
                self._slice.delete()
        except Exception as e:
            print(f"Cleanup of {self._slice.get_name()}: {e}")

    def pick_hosts(self):
        """One host per site with a free GPU and a free dedicated NIC; (host, site, gpu model, nic model)."""
        avoid = set(self._fablib.get_avoid())
        by_site = {}
        for host in self._fablib.list_hosts(output='list', quiet=True, force_refresh=True):
            name = host['name']
            site = name.split('-')[0].upper()
            if site in avoid or host.get('state') != 'Active':
                continue
            gpu = next((m for c, m in GPUS.items() if host.get(c, 0) > 0), None)
            nic = next((m for c, m in NICS.items() if host.get(c, 0) > 0), None)
            if gpu and nic:
                by_site.setdefault(site, []).append((name, site, gpu, nic))
        if len(by_site) < 2:
            self.skipTest(f"Fewer than two sites with a host that has a free GPU and dedicated NIC: {by_site}")
        return [random.choice(by_site[s]) for s in random.sample(sorted(by_site), 2)]

    def test_slice(self):
        picks = self.pick_hosts()
        print(f"Hosts: {picks}")
        network_name = 'net1'
        net1 = self._slice.add_l2network(name=network_name, subnet=IPv4Network("192.168.1.0/24"))
        nodes = []
        for i, (host, site, gpu, nic) in enumerate(picks, start=1):
            node = self._slice.add_node(name=f'Node{i}', site=site, host=host, cores=8, ram=32, disk=50)
            node.add_component(model=gpu, name='gpu1')
            iface = node.add_component(model=nic, name='nic1').get_interfaces()[0]
            iface.set_mode('auto')
            net1.add_interface(iface)
            nodes.append(node)

        self._slice.submit()

        self._slice.update()
        self.check_slice(node_cnt=2, network_cnt=1)
        for (host, site, gpu, nic), node in zip(picks, self._slice.get_nodes()):
            node = self._slice.get_node(node.get_name())
            self.assertEqual(host, node.get_host(), f"{node.get_name()} not placed on the requested host")
            bdfs = {}
            for comp in node.get_components():
                self.assertTrue(comp.get_pci_addr(), f"{node.get_name()} {comp.get_name()} has no PCI address")
                self.assertTrue(comp.get_numa_node(), f"{node.get_name()} {comp.get_name()} has no NUMA node")
                bdfs[comp.get_name()] = comp.get_pci_addr()
            print(f"{node.get_name()} on {node.get_host()}: {bdfs}")
            gpu_bdfs = as_set(bdfs[f'{node.get_name()}-gpu1'])
            nic_bdfs = as_set(bdfs[f'{node.get_name()}-nic1'])
            self.assertFalse(gpu_bdfs & nic_bdfs, f"{node.get_name()} GPU and NIC share a PCI address: {bdfs}")

            # PCI vendor ids from sysfs rather than lspci, which not every image ships:
            # 0x10de is NVIDIA, 0x15b3 is Mellanox
            stdout, stderr = node.execute("cat /sys/bus/pci/devices/*/vendor | sort -u", quiet=True)
            self.assertIn("0x10de", stdout, f"GPU not visible in {node.get_name()}: {stdout} {stderr}")
            self.assertIn("0x15b3", stdout, f"NIC not visible in {node.get_name()}: {stdout} {stderr}")

        self.check_ping(node1=nodes[0], node2=nodes[1], network_name=network_name)

        self._slice.delete()
