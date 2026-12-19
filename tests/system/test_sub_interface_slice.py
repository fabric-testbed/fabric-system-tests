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


class SubInterfaceSliceTest(BaseTest):
    """
    VLAN sub-interfaces on a dedicated NIC, each attached to a different network: a FABNetv4
    network per node through one sub-interface, and an L2 network between the nodes through another.
    """
    def setUp(self):
        self.prefix = "SubIf"
        super(SubInterfaceSliceTest, self).setUp()

    def test_slice(self):
        [site1, site2] = self._fablib.get_random_sites(count=2,
                                                       filter_function=lambda x: x['nic_connectx_6_available'] > 0)
        print(f"Sites: {site1}, {site2}")

        net1 = self._slice.add_l3network(name='net1', type='IPv4')
        net2 = self._slice.add_l3network(name='net2', type='IPv4')
        net3 = self._slice.add_l2network(name='net3', subnet=IPv4Network("192.168.1.0/24"))

        node1 = self._slice.add_node(name='Node1', site=site1)
        node1_iface = node1.add_component(model='NIC_ConnectX_6', name='nic1').get_interfaces()[0]
        node1_child1 = node1_iface.add_sub_interface("child1", vlan="100")
        node1_child1.set_mode('auto')
        net1.add_interface(node1_child1)
        node1.add_route(subnet=self._fablib.FABNETV4_SUBNET, next_hop=net1.get_gateway())
        node1_child2 = node1_iface.add_sub_interface("child2", vlan="200")
        node1_child2.set_mode('auto')
        net3.add_interface(node1_child2)

        node2 = self._slice.add_node(name='Node2', site=site2)
        node2_iface = node2.add_component(model='NIC_ConnectX_6', name='nic1').get_interfaces()[0]
        node2_child1 = node2_iface.add_sub_interface("child1", vlan="100")
        node2_child1.set_mode('auto')
        net2.add_interface(node2_child1)
        node2.add_route(subnet=self._fablib.FABNETV4_SUBNET, next_hop=net2.get_gateway())
        node2_child2 = node2_iface.add_sub_interface("child2", vlan="200")
        node2_child2.set_mode('auto')
        net3.add_interface(node2_child2)

        self._slice.submit()

        self._slice.update()
        self.check_slice(node_cnt=2, network_cnt=3)
        node1 = self._slice.get_node(name='Node1')
        node2 = self._slice.get_node(name='Node2')
        # Over FABNetv4, between the two sites' networks
        self.check_ping(node1=node1, node2=node2, network_name='net2')
        # Over the L2 network
        self.check_ping(node1=node1, node2=node2, network_name='net3')

        self._slice.delete()
