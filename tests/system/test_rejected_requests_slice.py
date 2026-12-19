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

from tests.base_test import BaseTest

# Host availability column -> component model
GPUS = {'rtx6000_available': 'GPU_RTX6000', 'tesla_t4_available': 'GPU_TeslaT4', 'a30_available': 'GPU_A30',
        'a40_available': 'GPU_A40'}
# What a host gives up for a VM
HOST_COLUMNS = ['cores_available', 'ram_available', 'disk_available', 'nvme_available',
                'nic_connectx_5_available', 'nic_connectx_6_available', *GPUS]


class RejectedRequestsSliceTest(BaseTest):
    """
    Requests that cannot be met must be refused cleanly: an error that says why, and nothing left allocated.
    """
    def setUp(self):
        self.prefix = "Rejected"
        super(RejectedRequestsSliceTest, self).setUp()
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

    def hosts(self) -> dict:
        avoid = set(self._fablib.get_avoid())
        return {h['name']: h for h in self._fablib.list_hosts(output='list', quiet=True, force_refresh=True)
                if h['name'].split('-')[0].upper() not in avoid and h.get('state') == 'Active'}

    def test_lease_end_in_past(self):
        """The orchestrator refuses a lease that has already ended, and creates no slice."""
        self._slice.add_node(name='Node1', site=self._fablib.get_random_site())
        with self.assertRaises(Exception) as ctx:
            self._slice.submit(wait=False, lease_end_time=datetime.now(timezone.utc) - timedelta(hours=1))
        print(f"Refused: {ctx.exception}")
        self.assertIn("past", str(ctx.exception).lower(), "Refusal does not say the lease end is in the past")
        names = [s.get_name() for s in self._fablib.get_slices(excludes=[])]
        self.assertNotIn(self._slice.get_name(), names, "A slice was created for the refused request")

    def test_more_gpus_than_host_has(self):
        """
        A VM asking a host for more GPUs than it has is refused by the broker. Ticketing is all or nothing: the
        orchestrator then closes the rest of the slice too, including a VM that could have been provisioned.
        Once closed, the host has back everything it had before.
        """
        before = self.hosts()
        picks = [(name, col, h[col]) for name, h in before.items() for col in GPUS if h.get(col, 0) > 0]
        if not picks:
            self.skipTest("No host with a free GPU")
        host, column, free = picks[0]
        site = host.split('-')[0].upper()
        print(f"Asking {host} for {free + 1} {GPUS[column]}, it has {free} free")

        self._slice.add_node(name='Good', site=site, host=host)
        bad = self._slice.add_node(name='TooManyGpus', site=site, host=host)
        for i in range(free + 1):
            bad.add_component(model=GPUS[column], name=f'gpu{i}')

        with self.assertRaises(Exception) as ctx:
            self._slice.submit(wait_timeout=1200)
        print(f"Submit raised: {ctx.exception}")
        self._slice.update()
        self.assertIn(self._slice.get_state(), ("Closing", "Dead"), "Refused slice was not closed")
        bad = self._slice.get_node('TooManyGpus')
        self.assertEqual("Closed", bad.get_reservation_state(), "Impossible VM was not refused")
        self.assertIn("insufficient resources", bad.get_error_message().lower(),
                      f"Refusal does not say why: {bad.get_error_message()}")
        good = self._slice.get_node('Good')
        self.assertEqual("Closed", good.get_reservation_state(), "Rest of the slice not closed with the refused VM")
        self.assertIn("failure in slice", good.get_error_message().lower(),
                      f"Feasible VM closed without saying why: {good.get_error_message()}")
        self.assertFalse(good.get_management_ip(), "Feasible VM was provisioned although the slice was refused")

        # Nothing leaked: the host back to what it had before (allow a while for the close to propagate)
        deadline = time.time() + 900
        while True:
            after = self.hosts()
            diffs = ({c: (before[host].get(c), after[host].get(c)) for c in HOST_COLUMNS
                      if before[host].get(c) != after[host].get(c)} if host in after else 'host no longer listed')
            if not diffs or time.time() > deadline:
                break
            time.sleep(30)
        self.assertFalse(diffs, f"Resources on {host} not released (before, after): {diffs}")
