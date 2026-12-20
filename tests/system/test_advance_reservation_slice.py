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

import time
from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Network

from tests.base_test import BaseTest

LEASE_FORMAT = "%Y-%m-%d %H:%M:%S %z"


class AdvanceReservationSliceTest(BaseTest):
    """
    A slice requested to start in the future (advance reservation).

    With a start, an end and a lifetime, the orchestrator hands the slice to its advance scheduling thread,
    which picks a start inside the window. Until then the reservations are held as tickets: the slice is
    AllocatedOK, nothing is provisioned, and the tickets are kept in the actors' databases. At the start
    time the orchestrator redeems them and the slice is provisioned as usual.
    """
    # How far ahead the slice is asked to start (the orchestrator requires at least 60 minutes), and how long it lasts
    START_IN = timedelta(minutes=65)
    LIFETIME_HOURS = 2

    def setUp(self):
        self.prefix = "AdvanceReservation"
        super(AdvanceReservationSliceTest, self).setUp()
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

    def wait_for_state(self, states, timeout: int, interval: int = 20) -> str:
        deadline = time.time() + timeout
        state = None
        while time.time() < deadline:
            self._slice.update()
            state = self._slice.get_state()
            if state in states:
                return state
            time.sleep(interval)
        # Poll once more past the deadline: if the client was paused (e.g. a laptop sleeping through the
        # wait), the last state seen can be long stale and the slice may well be in the expected state.
        self._slice.update()
        state = self._slice.get_state()
        if state in states:
            return state
        self.fail(f"Slice still {state} after {timeout}s, expected one of {states}")

    def test_slice(self):
        site = self._fablib.get_random_site()
        print(f"Site: {site}")
        network_name = 'net1'
        net1 = self._slice.add_l2network(name=network_name, subnet=IPv4Network("192.168.1.0/24"))
        nodes = []
        for name in ('Node1', 'Node2'):
            node = self._slice.add_node(name=name, site=site)
            iface = node.add_component(model='NIC_Basic', name='nic1').get_interfaces()[0]
            iface.set_mode('auto')
            net1.add_interface(iface)
            nodes.append(node)

        requested_start = (datetime.now(timezone.utc) + self.START_IN).replace(microsecond=0)
        window_end = requested_start + timedelta(hours=self.LIFETIME_HOURS + 2)
        print(f"Requested start {requested_start}, window end {window_end}, lifetime {self.LIFETIME_HOURS}h")
        self._slice.submit(wait=False, lease_start_time=requested_start, lease_end_time=window_end,
                           lease_in_hours=self.LIFETIME_HOURS)

        # Scheduled, not provisioned: held as tickets until the start
        state = self.wait_for_state(("AllocatedOK", "AllocatedError", "StableOK", "StableError", "Closing", "Dead"),
                                    timeout=300)
        self.assertEqual("AllocatedOK", state, f"Future slice not scheduled: {self._slice.get_error_messages()}")
        start = datetime.strptime(self._slice.get_lease_start(), LEASE_FORMAT)
        end = datetime.strptime(self._slice.get_lease_end(), LEASE_FORMAT)
        print(f"Scheduled lease {start} - {end}")
        self.assertGreaterEqual(start, requested_start - timedelta(seconds=1), "Lease starts before the request")
        self.assertLessEqual(end, window_end + timedelta(seconds=1), "Lease ends after the requested window")
        self.assertAlmostEqual((end - start).total_seconds(), self.LIFETIME_HOURS * 3600, delta=120,
                               msg="Lease length is not the requested lifetime")
        self.assertGreater(start, datetime.now(timezone.utc), "Lease already started; nothing to check")
        for node in self._slice.get_nodes():
            self.assertEqual("Ticketed", node.get_reservation_state(), f"{node.get_name()} not held as a ticket")
            self.assertFalse(node.get_management_ip(), f"{node.get_name()} provisioned before its start")
        for network in self._slice.get_networks():
            self.assertEqual("Ticketed", network.get_reservation_state(), f"{network.get_name()} not held as a ticket")

        # Provisioned once the start is reached
        wait = (start - datetime.now(timezone.utc)).total_seconds()
        print(f"Waiting {wait:.0f}s for the lease to start")
        self.wait_for_state(("StableOK", "StableError"), timeout=int(wait) + 1800, interval=60)
        self.assertLessEqual(start, datetime.now(timezone.utc), "Provisioned before the lease start")
        self._slice.wait_ssh(timeout=600, progress=True)
        self._slice.post_boot_config()
        self.check_slice(node_cnt=2, network_cnt=1)
        self.check_ping(node1=nodes[0], node2=nodes[1], network_name=network_name)

        self._slice.delete()
