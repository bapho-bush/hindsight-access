"""Permission boundaries inside the shared Hindsight MCP server."""

import asyncio
import unittest
from types import SimpleNamespace

from hindsight_api.extensions.tenant import AuthenticationError
from hindsight_api.models import RequestContext

from hindsight_access import AccessTenant, AccessValidator
from hindsight_access.native import authorized_call


class PermissionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tenant = AccessTenant({"api_key": "native"})
        self.validator = AccessValidator({})
        self.ctx = RequestContext(api_key_id="agent")
        self.bank = SimpleNamespace(bank_id="work")
        self.other = SimpleNamespace(bank_id="private")

    async def test_authentication_bound_to_one_tool_call(self):
        with self.assertRaises(AuthenticationError):
            await self.tenant.authenticate(self.ctx)
        with self.assertRaisesRegex(RuntimeError, "cancel"):
            with authorized_call("agent", "work", "recall"):
                await self.tenant.authenticate(self.ctx)
                with self.assertRaises(AuthenticationError):
                    await self.tenant.authenticate(RequestContext(api_key_id="other"))
                raise RuntimeError("cancel")
        with self.assertRaises(AuthenticationError):
            await self.tenant.authenticate(self.ctx)

    async def test_tenant_only_until_middleware_ready(self):
        await self.tenant.authenticate_mcp(RequestContext(api_key="native"))
        with self.assertRaises(AuthenticationError):
            await self.tenant.authenticate_mcp(RequestContext(api_key="ha_" + "a" * 43))

    async def test_recheck_resolved_bank_and_operation(self):
        with authorized_call("agent", "work", "retain"):
            self.assertTrue((await self.validator.validate_retain(self.bank)).allowed)
            self.assertFalse((await self.validator.validate_retain(self.other)).allowed)
            self.assertFalse((await self.validator.validate_recall(self.bank)).allowed)
            self.assertFalse((await self.validator.validate_reflect(self.bank)).allowed)

    async def test_scoped_reflect_can_read_only_its_own_bank(self):
        with authorized_call("agent", "work", "reflect"):
            self.assertTrue((await self.validator.validate_reflect(self.bank)).allowed)
            self.assertTrue((await self.validator.validate_recall(self.bank)).allowed)
            self.assertFalse((await self.validator.validate_recall(self.other)).allowed)
            self.assertFalse(
                (await self.validator.validate_knowledge_bank_read(self.other)).allowed
            )

    async def test_linked_search_is_separately_granted(self):
        kb = SimpleNamespace(bank_id="docs", operation="search_knowledge_bank")
        check = self.validator.validate_knowledge_bank_read
        with authorized_call(
            "id", "work", "reflect", {"docs": ["get_knowledge_document"]}
        ):
            self.assertFalse((await check(kb)).allowed)
        with authorized_call(
            "id", "work", "reflect", {"docs": ["search_knowledge_bank"]}
        ):
            self.assertTrue((await check(kb)).allowed)
            kb.operation = "get_knowledge_bank_document"
            self.assertFalse((await check(kb)).allowed)
            self.assertFalse((await self.validator.validate_bank_write(kb)).allowed)

    async def test_concurrent_call_isolation(self):
        async def read(bank, other):
            with authorized_call(bank.bank_id, bank.bank_id, "recall"):
                await asyncio.sleep(0)
                self.assertTrue((await self.validator.validate_recall(bank)).allowed)
                self.assertFalse((await self.validator.validate_recall(other)).allowed)

        await asyncio.gather(read(self.bank, self.other), read(self.other, self.bank))


if __name__ == "__main__":
    unittest.main()
