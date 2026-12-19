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

from ipaddress import IPv4Network

from tests.base_test import BaseTest

# Sites and route hops of the explicit route (ERO) test, which exist only on the production testbed
ERO_SITES = ["ATLA", "WASH", "STAR", "NEWY"]


class L2PTPSliceTest(BaseTest):
    """
    Two L2PTP networks between VMs on two sites, one on each port of a dedicated ConnectX-5 NIC with
    VLANs 100 and 200, with a ping over each.
    """
    def setUp(self):
        self.prefix = "L2PTP"
        super(L2PTPSliceTest, self).setUp()

    def build(self, site1: str, site2: str):
        """
        Add the two VMs and the two networks; return the networks.

        Each network is created with both its ports and an explicit L2PTP type: fablib otherwise types a
        network between two sites as L2STS unless it has route hops, and recomputes the type whenever an
        interface is added, so a type given before the interfaces would not stick.
        """
        nics = [self._slice.add_node(name=node_name, site=site).add_component(model='NIC_ConnectX_5', name='nic1')
                for node_name, site in (('Node1', site1), ('Node2', site2))]
        networks = []
        for index, (net_name, vlan, subnet) in enumerate((('net1', '100', "192.168.1.0/24"),
                                                          ('net2', '200', "192.168.2.0/24"))):
            ports = [nic.get_interfaces()[index] for nic in nics]
            for port in ports:
                port.set_vlan(vlan)
            net = self._slice.add_l2network(name=net_name, interfaces=ports, type='L2PTP',
                                            subnet=IPv4Network(subnet))
            # The subnet is set after the ports joined, so allocate their addresses now
            for port in ports:
                port.set_ip_addr(mode='auto')
            networks.append(net)
        return networks

    def verify(self):
        self._slice.update()
        self.check_slice(node_cnt=2, network_cnt=2)
        node1 = self._slice.get_node(name='Node1')
        node2 = self._slice.get_node(name='Node2')
        for net_name in ('net1', 'net2'):
            self.assertEqual("L2PTP", str(self._slice.get_network(name=net_name).get_type()),
                             f"{net_name} is not an L2PTP network")
            self.check_ping(node1=node1, node2=node2, network_name=net_name)

    def test_slice(self):
        """Between two sites with a ConnectX-5 free, on the path the network AM chooses."""
        sites = [s for s in self._fablib.get_random_sites(count=2,
                                                          filter_function=lambda x: x['nic_connectx_5_available'] > 0)
                 if s]
        if len(sites) < 2:
            self.skipTest(f"Fewer than two sites with a free ConnectX-5: {sites}")
        site1, site2 = sites
        print(f"Sites: {site1}, {site2}")

        self.build(site1, site2)
        self._slice.submit()
        self.verify()

        self._slice.delete()

    def test_slice_with_ero(self):
        """
        Between ATLA and NEWY, each network over its own explicit route:
        net1 through WASH, net2 through STAR.
        """
        avoid = self._fablib.get_avoid()
        active = {s.get('name') for s in self._fablib.list_sites(output='list', quiet=True)
                  if s.get('state') == 'Active'}
        missing = [site for site in ERO_SITES if site not in active or site in avoid]
        if missing:
            self.skipTest(f"Explicit route sites not available here: {missing}")
        site1, hop1, hop2, site2 = ERO_SITES

        net1, net2 = self.build(site1, site2)
        net1.set_l2_route_hops(hops=[hop1])
        net2.set_l2_route_hops(hops=[hop2])
        self._slice.submit()
        self.verify()

        self._slice.delete()
