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
import random

from tests.base_test import BaseTest


class FacilityPortSliceTest(BaseTest):
    """
    A VM connected over an L2 network to a facility port, on a VLAN from the facility port's range.
    Only the provisioning is checked: what lies behind the facility port is not under test.
    """
    def setUp(self):
        self.prefix = "FacilityPort"
        super(FacilityPortSliceTest, self).setUp()

    @staticmethod
    def vlans(vlan_ranges) -> list:
        """VLANs from a range listing such as "['2000-2999']" or ['852-855']."""
        if isinstance(vlan_ranges, str):
            vlan_ranges = [x.strip(" '\"") for x in vlan_ranges.strip("[]").split(",") if x.strip()]
        result = []
        for vlan_range in vlan_ranges or []:
            if "-" in str(vlan_range):
                low, high = str(vlan_range).split("-")
                result.extend(range(int(low), int(high) + 1))
            else:
                result.append(int(vlan_range))
        return result

    def test_slice(self):
        avoid = self._fablib.get_avoid()
        ports = [p for p in self._fablib.list_facility_ports(output='list', quiet=True)
                 if p.get('site') not in avoid and self.vlans(p.get('vlans'))]
        self.assertTrue(ports, "No facility port with a VLAN range on the allowed sites")
        port = random.choice(ports)
        allocated = set(self.vlans(port.get('allocated_vlans')))
        vlan = random.choice([v for v in self.vlans(port.get('vlans')) if v not in allocated])
        print(f"Facility port: {port.get('name')} site: {port.get('site')} vlan: {vlan}")

        node = self._slice.add_node(name='Node1', site=port.get('site'))
        node_iface = node.add_component(model='NIC_Basic', name='nic1').get_interfaces()[0]

        facility_port = self._slice.add_facility_port(name=port.get('name'), site=port.get('site'), vlan=str(vlan))
        facility_port_iface = facility_port.get_interfaces()[0]

        net = self._slice.add_l2network(name='net_facility_port', interfaces=[])
        net.add_interface(node_iface)
        net.add_interface(facility_port_iface)

        self._slice.submit()

        self._slice.update()
        self.assertEqual("StableOK", self._slice.get_state(), "Slice is not Stable")
        for network in self._slice.get_networks():
            self.assertEqual("Active", network.get_reservation_state())
        node = self._slice.get_node(name='Node1')
        self.assertEqual("Active", node.get_reservation_state())

        self._slice.delete()
