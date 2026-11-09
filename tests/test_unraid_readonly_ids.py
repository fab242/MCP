"""Offline tests for strict Unraid 7.x container/network ID validation.

The fixture mirrors the real response shape observed on Unraid 7.3.4
(09.11.2026): "<64 hex>:<64 hex>" IDs (129 chars) and upper-case state.
"""
from __future__ import annotations

import unittest

from tools.unraid_readonly.graphql import Unavailable
from tools.unraid_readonly.inventory import Inventory

SERVER = "705fc0e614f83af269323f3ac4e6bc4f85f98703ee12ec149eb6db3ab5246e4d"
CONTAINER = SERVER + ":1683526a7ac7b820c3d3c3c7b2c0c85174fb96331e893ac4b5e45358db0be711"
NETWORK = SERVER + ":b0bed05d288b21083047f83a65cc70b0138baac4dcd6c73863f64b40d2679573"


class Reader:
    def __init__(self, container_id=CONTAINER, network_id=NETWORK):
        self.container_id, self.network_id = container_id, network_id

    def execute(self, operation):
        return {
            "containers": {"docker": {"containers": [{
                "id": self.container_id, "names": ["/Nextcloud"],
                "state": "RUNNING", "status": "Up 4 days"}]}},
            "networks": {"docker": {"networks": [{
                "id": self.network_id, "name": "bridge", "driver": "bridge",
                "scope": "local"}]}},
        }[operation]


class UnraidIdTests(unittest.TestCase):
    def test_real_unraid_7_3_response_shape_is_accepted(self):
        inventory = Inventory(Reader())
        containers = inventory.containers()["data"]
        networks = inventory.networks()["data"]
        self.assertEqual(len(CONTAINER), 129)
        self.assertEqual(containers[0]["id"], CONTAINER)
        self.assertEqual(containers[0]["state"], "RUNNING")
        self.assertEqual(networks[0]["id"], NETWORK)

    def test_bare_64_hex_docker_id_is_accepted(self):
        inventory = Inventory(Reader(container_id="d" * 64, network_id="e" * 64))
        self.assertEqual(inventory.containers()["data"][0]["id"], "d" * 64)
        self.assertEqual(inventory.networks()["data"][0]["id"], "e" * 64)

    def test_unexpected_id_formats_fail_closed(self):
        bad = ["docker:abc", "net1", "", "A" * 64, "a" * 63, "a" * 65,
               SERVER + ":", SERVER + ":" + "a" * 63, SERVER + ":" + "a" * 64 + ":x",
               SERVER + "\n", " " + SERVER, None, 123, ["a" * 64]]
        for value in bad:
            for kind in ("containers", "networks"):
                with self.subTest(kind=kind, value=repr(value)[:30]):
                    reader = (Reader(container_id=value) if kind == "containers"
                              else Reader(network_id=value))
                    with self.assertRaises(Unavailable):
                        getattr(Inventory(reader), kind)()


if __name__ == "__main__":
    unittest.main()
