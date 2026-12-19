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
from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Network

from tests.base_test import BaseTest


class RenewSliceTest(BaseTest):
    """
    Renew a slice whose network services depend on its VMs: an L2 network between two sites and a
    FABNetv4 network. Every sliver has to move to the new lease end, and the slice stay usable.
    """
    def setUp(self):
        self.prefix = "Renew"
        super(RenewSliceTest, self).setUp()

    @staticmethod
    def parse(end) -> datetime:
        """A lease end as fablib or the orchestrator client gives it: datetime or string."""
        if isinstance(end, datetime):
            return end if end.tzinfo else end.replace(tzinfo=timezone.utc)
        end = str(end)
        for fmt in ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%d %H:%M:%S%z"):
            try:
                return datetime.strptime(end, fmt)
            except ValueError:
                pass
        parsed = datetime.fromisoformat(end)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)

    def test_slice(self):
        [site1, site2] = self._fablib.get_random_sites(count=2)
        print(f"Sites: {site1}, {site2}")

        net1 = self._slice.add_l2network(name='net1', subnet=IPv4Network("192.168.1.0/24"))
        net2 = self._slice.add_l3network(name='net2', type='IPv4')

        node1 = self._slice.add_node(name='Node1', site=site1)
        iface1 = node1.add_component(model='NIC_Basic', name='nic1').get_interfaces()[0]
        iface1.set_mode('auto')
        net1.add_interface(iface1)
        iface3 = node1.add_component(model='NIC_Basic', name='nic2').get_interfaces()[0]
        iface3.set_mode('auto')
        net2.add_interface(iface3)

        node2 = self._slice.add_node(name='Node2', site=site2)
        iface2 = node2.add_component(model='NIC_Basic', name='nic1').get_interfaces()[0]
        iface2.set_mode('auto')
        net1.add_interface(iface2)

        self._slice.submit()
        self._slice.update()
        self.check_slice(node_cnt=2, network_cnt=2)

        old_end = self.parse(self._slice.get_lease_end())
        new_end = (datetime.now(timezone.utc) + timedelta(days=2)).replace(microsecond=0)
        self._slice.renew(end_date=new_end.strftime("%Y-%m-%d %H:%M:%S %z"))

        self._slice.update()
        self.check_slice(node_cnt=2, network_cnt=2)
        slice_end = self.parse(self._slice.get_lease_end())
        self.assertGreater(slice_end, old_end, "Slice lease end did not move")
        for sliver in self._slice.get_slivers():
            self.assertTrue(sliver.lease_end_time, f"Sliver {sliver.sliver_id} has no lease end")
            sliver_end = self.parse(sliver.lease_end_time)
            self.assertLess(abs((sliver_end - new_end).total_seconds()), 120,
                            f"Sliver {sliver.name} ({sliver.sliver_type}) ends {sliver_end}, not {new_end}")

        node1 = self._slice.get_node(name='Node1')
        node2 = self._slice.get_node(name='Node2')
        self.check_ping(node1=node1, node2=node2, network_name='net1')

        self._slice.delete()
