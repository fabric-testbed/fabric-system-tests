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


class PortMirrorSliceTest(BaseTest):
    """
    A port mirror service: the traffic of a VM's dedicated NIC port, mirrored to a listener VM's
    dedicated NIC on the same site.
    """
    def setUp(self):
        self.prefix = "PortMirror"
        super(PortMirrorSliceTest, self).setUp()

    def test_slice(self):
        # Two ConnectX-6 cards on the site: one for the mirrored VM, one for the listener
        site = self._fablib.get_random_site(filter_function=lambda x: x['nic_connectx_6_available'] > 1)
        print(f"Site: {site}")

        net1 = self._slice.add_l3network(name='net1', type='IPv4')
        node1 = self._slice.add_node(name='Node1', site=site)
        iface1 = node1.add_component(model='NIC_ConnectX_6', name='nic1').get_interfaces()[0]
        iface1.set_mode('auto')
        net1.add_interface(iface1)

        self._slice.submit()
        self._slice.update()
        self.check_slice(node_cnt=1, network_cnt=1)

        # Mirror Node1's port to a listener added to the slice
        node1 = self._slice.get_node(name='Node1')
        mirror_port_name = node1.get_interfaces()[0].get_peer_port_name()
        mirror_port_vlan = node1.get_interfaces()[0].get_peer_port_vlan()
        self.assertTrue(mirror_port_name, "Node1's interface has no switch port to mirror")
        print(f"Mirroring {mirror_port_name} vlan {mirror_port_vlan}")

        listener = self._slice.add_node(name='Listener', site=site)
        listener_iface = listener.add_component(model='NIC_ConnectX_6', name='pmnic').get_interfaces()[0]
        self._slice.add_port_mirror_service(name='pm1',
                                            mirror_interface_name=mirror_port_name,
                                            mirror_interface_vlan=mirror_port_vlan,
                                            receive_interface=listener_iface,
                                            mirror_direction='both')
        self._slice.submit()

        self._slice.update()
        self.check_slice(node_cnt=2, network_cnt=2)

        self._slice.delete()
