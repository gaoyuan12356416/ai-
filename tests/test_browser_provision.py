"""The transport used here cannot connect to any external service."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

from features.browser_identities.provision import EgressSlot, EipProvisioner
from features.browser_identities.store import DomainError, Store


ADMIN = {"id": "corp:a", "name": "测试管理", "tenant": "corp", "admin": True}
USER = {"id": "corp:b", "name": "员工", "tenant": "corp", "admin": False}
SLOT = EgressSlot("JP", "ap-tokyo", "eni-test", "10.0.0.8")


class FakeVpc:
    """Minimal Tencent request fields and response shape, entirely in memory."""
    def __init__(self):
        self.requests = []
        self.address = None
        self.occupied = self.full = False
        self.lose_allocate = self.lose_bind = False
        self.task = "SUCCESS"
        self.visible = True

    def DescribeAddressQuota(self, params):
        return {"Response": {"QuotaSet": [
            dict(QuotaId=q, QuotaGroup=SLOT.region, QuotaCurrent=5 if self.full else 0, QuotaLimit=5)
            for q in ("TOTAL_EIP_QUOTA", "DAILY_EIP_APPLY")
        ]}}

    def DescribeAddresses(self, params):
        if params.get("Filters", [{}])[0].get("Name") == "network-interface-id":
            return {"AddressSet": [{}] if self.occupied else [], "TotalCount": int(self.occupied)}
        rows = [self.address] if self.visible and self.address else []
        return {"AddressSet": rows, "TotalCount": len(rows)}

    def AllocateAddresses(self, params):
        self.requests.append(("allocate", params))
        self.address = dict(AddressId="eip-test", AddressIp="203.0.113.4", AddressStatus="UNBIND",
                            TagSet=params["Tags"])
        if self.lose_allocate:
            raise TimeoutError("lost reply")
        return {"AddressSet": ["eip-test"], "TaskId": "111", "RequestId": "order-1"}

    def DescribeTaskResult(self, params):
        return {"Result": self.task, "TaskId": params["TaskId"]}

    def AssociateAddress(self, params):
        self.requests.append(("bind", params))
        self.address.update(NetworkInterfaceId=params["NetworkInterfaceId"],
                            PrivateAddressIp=params["PrivateIpAddress"], AddressStatus="BIND_ENI")
        if self.lose_bind:
            raise TimeoutError("lost reply")
        return {"TaskId": "222", "RequestId": "bind-2"}


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(temp.name)
        n = self.store.dispatch(ADMIN, "POST", "/nodes", dict(country="JP", name="东京",
                                                             host="1.1.1.1", port=8443, protocol="https"))
        self.node = n["node"]["id"]
        self.cloud = FakeVpc()
        self.request = self.submit("one")
        self.worker = self.adapter()

    def adapter(self, slot=SLOT):
        def client(region):
            self.assertEqual(region, SLOT.region)
            return self.cloud
        return EipProvisioner(self.store, client, {self.node: slot})

    def submit(self, nonce):
        return self.store.dispatch(USER, "POST", "/profiles",
                                   dict(country="JP", name="示例", ip_mode="new",
                                        request_id=nonce))["request"]["id"]

    def approve(self, req):
        self.store.dispatch(ADMIN, "POST", f"/ip-requests/{req}/decision", {"decision": "approve"})

    def test_checked_approval_same_country_current_node_and_quota(self):
        with self.assertRaises(DomainError):
            self.worker.advance(self.request)
        self.approve(self.request)
        wrong = self.adapter(EgressSlot("US", "na-ashburn", "eni-test", "10.0.0.9"))
        with self.assertRaises(DomainError):
            wrong.advance(self.request)
        mislabeled = self.adapter(EgressSlot("JP", "na-ashburn", "eni-test", "10.0.0.9"))
        with self.assertRaises(DomainError):
            mislabeled.advance(self.request)
        self.cloud.full = True
        with self.assertRaises(DomainError):
            self.worker.advance(self.request)
        self.cloud.full, self.cloud.occupied = False, True
        with self.assertRaises(DomainError):
            self.worker.advance(self.request)
        self.cloud.occupied = False
        self.store.dispatch(ADMIN, "PATCH", f"/nodes/{self.node}", {"enabled": False})
        with self.assertRaises(DomainError):
            self.worker.advance(self.request)
        self.assertEqual(self.cloud.requests, [])
        self.assertIsNone(self.worker.status(self.request))

    def test_unknown_outcomes_are_reconciled_without_resending(self):
        self.approve(self.request)
        self.cloud.lose_allocate = self.cloud.lose_bind = True
        first = self.worker.advance(self.request)
        self.assertEqual(first["attempts"]["AllocateAddresses"]["outcome"], "unknown")
        self.assertIsNone(first["eip_id"])
        self.cloud.visible = False
        for _ in range(2):
            self.assertEqual(self.adapter().advance(self.request)["stage"], "allocating")
        self.assertEqual(len(self.cloud.requests), 1)
        self.cloud.visible = True
        second = self.adapter().advance(self.request)
        self.assertEqual(second["attempts"]["AssociateAddress"]["outcome"], "unknown")
        self.assertEqual(second["eip_id"], "eip-test")
        last = self.adapter().advance(self.request)
        self.assertEqual(last["stage"], "bound")
        self.assertEqual(last["public_ip"], "203.0.113.4")
        self.assertEqual(self.adapter().advance(self.request), last)
        self.assertEqual([typ for typ, arg in self.cloud.requests], ["allocate", "bind"])
        self.assertEqual(self.cloud.requests[0][1]["AddressCount"], 1)
        self.assertEqual(self.cloud.requests[0][1]["ClientToken"], first["token"])
        self.assertEqual(self.cloud.requests[1][1], dict(AddressId="eip-test",
                                                        NetworkInterfaceId=SLOT.eni,
                                                        PrivateIpAddress=SLOT.private_ip))
        self.assertEqual(self.store.profiles_for_runtime()[0]["state"], "unassigned")

    def test_async_receipt_conflicts_and_reserved_capacity(self):
        self.approve(self.request)
        self.cloud.task = "RUNNING"
        first = self.worker.advance(self.request)
        self.assertEqual(first["attempts"]["AllocateAddresses"]["provider_request_id"], "order-1")
        self.assertEqual(self.worker.advance(self.request)["stage"], "allocating")
        another = self.submit("two")
        self.approve(another)
        with self.assertRaises(DomainError):
            self.worker.advance(another)
        self.cloud.task = "SUCCESS"
        self.worker.advance(self.request)
        self.cloud.address["PrivateAddressIp"] = "10.0.0.25"
        self.assertEqual(self.worker.advance(self.request)["stage"], "conflict")
        self.assertEqual(len(self.cloud.requests), 2)

    def test_concurrent_callbacks_never_launch_two_writes(self):
        self.approve(self.request)
        # A wave can finish entirely during allocation. The adapter performs
        # one bounded step per callback, so drive each phase after the previous
        # workers return instead of assuming a specific thread scheduler.
        with ThreadPoolExecutor(max_workers=4) as pool:
            for _ in range(3):
                list(pool.map(self.worker.advance, [self.request] * 4))
        self.assertEqual(self.worker.status(self.request)["stage"], "bound")
        self.assertEqual([typ for typ, arg in self.cloud.requests], ["allocate", "bind"])

    def test_unexpected_tag_never_bound(self):
        self.approve(self.request)
        self.cloud.lose_allocate = True
        self.worker.advance(self.request)
        self.cloud.address["TagSet"] = []
        self.assertEqual(self.worker.advance(self.request)["stage"], "allocating")
        self.assertEqual(len(self.cloud.requests), 1)


if __name__ == "__main__":
    unittest.main()
