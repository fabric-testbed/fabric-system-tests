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
import time

from tests.base_test import BaseTest


class PoaSliceTest(BaseTest):
    """
    Operations on a provisioned VM which the control framework carries out through the aggregate
    (POA): CPU and NUMA information, an OpenStack reboot, CPU pinning and NUMA tuning.
    """
    def setUp(self):
        self.prefix = "POA"
        super(PoaSliceTest, self).setUp()

    @staticmethod
    def boot_id(node) -> str:
        stdout, stderr = node.execute("cat /proc/sys/kernel/random/boot_id", quiet=True, retry=1)
        return stdout.strip()

    def wait_for_ssh(self, node, timeout: int = 600, not_boot_id: str = None):
        """
        Wait until the node answers over SSH. With not_boot_id, also until it has booted again:
        the reboot is asynchronous, and the VM can still answer from before it went down.
        """
        deadline = time.time() + timeout
        last_error = None
        while time.time() < deadline:
            try:
                current = self.boot_id(node)
                if current and current != not_boot_id:
                    return
            except Exception as e:
                last_error = e
            time.sleep(20)
        self.fail(f"{node.get_name()} did not come back over SSH within {timeout}s: {last_error}")

    def test_slice(self):
        # A dedicated NIC gives the VM a NUMA node to pin to
        site = self._fablib.get_random_site(filter_function=lambda x: x['nic_connectx_6_available'] > 0)
        print(f"Site: {site}")

        node_name = 'Node1'
        node = self._slice.add_node(name=node_name, site=site, cores=4, ram=8, disk=10)
        node.add_component(model='NIC_ConnectX_6', name='nic1')

        self._slice.submit()

        self._slice.update()
        self.check_slice(node_cnt=1, network_cnt=0)
        node = self._slice.get_node(name=node_name)

        # Information POAs
        cpu_info = node.get_cpu_info()
        self.assertTrue(cpu_info, "cpuinfo POA returned nothing")
        numa_info = node.get_numa_info()
        self.assertTrue(numa_info, "numainfo POA returned nothing")

        # Reboot through OpenStack (not from inside the VM); it has to really boot again
        before = self.boot_id(node)
        self.assertTrue(before, "Could not read the boot id before the reboot")
        node.os_reboot()
        self.wait_for_ssh(node, not_boot_id=before)

        # Pin the vCPUs to the NIC's NUMA node, then the memory
        node.pin_cpu(component_name='nic1')
        node.numa_tune()
        self.wait_for_ssh(node)

        # The NIC is still attached after the reboot and the pinning. No PCI rescan: the orchestrator allows it
        # only for projects with the Component.FPGA permission, as it is meant for reprogrammed FPGAs
        stdout, stderr = node.execute("sudo dnf install -y -q pciutils && lspci | grep -i mellanox", quiet=True)
        self.assertIn("ConnectX-6", stdout, f"NIC not in lspci after the reboot and pinning: {stdout} {stderr}")

        self._slice.delete()
