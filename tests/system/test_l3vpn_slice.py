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
from tests.base_test import BaseTest


class L3VpnSliceTest(BaseTest):
    """An L3VPN network service between VMs on two sites. Only the provisioning is checked."""
    def setUp(self):
        self.prefix = "L3VPN"
        super(L3VpnSliceTest, self).setUp()

    def test_slice(self):
        [site1, site2] = self._fablib.get_random_sites(count=2)
        print(f"Sites: {site1}, {site2}")

        node1 = self._slice.add_node(name='Node1', site=site1)
        iface1 = node1.add_component(model='NIC_Basic', name='nic1').get_interfaces()[0]
        node2 = self._slice.add_node(name='Node2', site=site2)
        iface2 = node2.add_component(model='NIC_Basic', name='nic1').get_interfaces()[0]
        # The network AM configures each L3VPN interface's gateway on its site's switch from this subnet,
        # and rejects an interface without one
        iface1.set_subnet(ipv4_subnet='192.168.10.1/24')
        iface2.set_subnet(ipv4_subnet='192.168.20.1/24')

        self._slice.add_l3network(name='net1', interfaces=[iface1, iface2], type='L3VPN')

        self._slice.submit()

        self._slice.update()
        self.check_slice(node_cnt=2, network_cnt=1)

        self._slice.delete()
