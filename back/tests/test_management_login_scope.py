import uuid
from unittest.mock import patch

from limits.errors import StorageError
from limits.storage import MemoryStorage
from limits.strategies import FixedWindowRateLimiter

from pg_client_mixin import PgClientTestCase

from app import models, rate_limits, security


class TestManagementLoginScope(PgClientTestCase):
    def setUp(self) -> None:
        super().setUp()
        suffix = uuid.uuid4().hex
        self.tenant = models.Tenant(name=f"Management Login {suffix}")
        self.other_tenant = models.Tenant(name=f"Other Tenant {suffix}")
        self.session.add(self.tenant)
        self.session.add(self.other_tenant)
        self.session.commit()
        self.session.refresh(self.tenant)
        self.session.refresh(self.other_tenant)

        self.password = "Management-scope-test-123"
        self.owner = models.User(
            email=f"management-owner-{suffix}@sakario.sg",
            hashed_password=security.get_password_hash(self.password),
            full_name="Management Owner",
            tenant_id=self.tenant.id,
            role=models.UserRole.owner,
        )
        self.waiter = models.User(
            email=f"management-waiter-{suffix}@sakario.sg",
            hashed_password=security.get_password_hash(self.password),
            full_name="Management Waiter",
            tenant_id=self.tenant.id,
            role=models.UserRole.waiter,
        )
        self.session.add(self.owner)
        self.session.add(self.waiter)
        self.session.commit()

    def _login(self, email: str, *, tenant_id: int | None, scope: str = "management"):
        query = f"?scope={scope}"
        if tenant_id is not None:
            query += f"&tenant_id={tenant_id}"
        return self.client.post(
            f"/token{query}",
            data={"username": email, "password": self.password},
        )

    def test_owner_can_use_management_login_for_own_tenant(self):
        response = self._login(self.owner.email, tenant_id=self.tenant.id)
        self.assertEqual(response.status_code, 200, response.text)

    def test_waiter_cannot_use_management_login(self):
        response = self._login(self.waiter.email, tenant_id=self.tenant.id)
        self.assertEqual(response.status_code, 401, response.text)

    def test_management_login_cannot_cross_tenants(self):
        response = self._login(self.owner.email, tenant_id=self.other_tenant.id)
        self.assertEqual(response.status_code, 401, response.text)

    def test_management_login_requires_tenant(self):
        response = self._login(self.owner.email, tenant_id=None)
        self.assertEqual(response.status_code, 400, response.text)

    def test_unknown_login_scope_is_rejected(self):
        response = self._login(self.owner.email, tenant_id=self.tenant.id, scope="root")
        self.assertEqual(response.status_code, 400, response.text)

    def _verify_failed_login_isolation(self):
        scoped_url = f"/token?scope=tenant&tenant_id={self.tenant.id}"
        wrong_password = {"username": self.owner.email, "password": "wrong"}
        shared_wifi = {"X-Forwarded-For": "192.0.2.17"}
        for _ in range(6):
            allowed = self.client.post(scoped_url, headers=shared_wifi, data={
                "username": self.waiter.email, "password": self.password,
            })
            self.assertEqual(allowed.status_code, 200, allowed.text)
        for _ in range(5):
            invalid = self.client.post(scoped_url, headers=shared_wifi, data=wrong_password)
            self.assertEqual(invalid.status_code, 401, invalid.text)
        blocked = self.client.post("/token", headers=shared_wifi, data={
            "username": self.owner.email.upper(), "password": "wrong",
        })
        self.assertEqual(blocked.status_code, 429, blocked.text)
        self.assertLessEqual(1, int(blocked.headers["Retry-After"]))
        self.assertLessEqual(int(blocked.headers["Retry-After"]), 900)
        allowed = self.client.post(scoped_url, headers=shared_wifi, data={
            "username": self.waiter.email, "password": self.password,
        })
        self.assertEqual(allowed.status_code, 200, allowed.text)
        allowed = self.client.post(scoped_url, headers={"X-Forwarded-For": "192.0.2.18"}, data={
            "username": self.owner.email, "password": self.password,
        })
        self.assertEqual(allowed.status_code, 200, allowed.text)

    def test_wrong_password_throttle_does_not_block_other_staff_on_same_wifi(self):
        store = FixedWindowRateLimiter(MemoryStorage())
        with (
            patch.object(rate_limits.settings, "rate_limit_enabled", True),
            patch.object(rate_limits.settings, "rate_limit_login_per_15min", 5),
            patch.object(rate_limits, "_password_login_store", return_value=store),
        ):
            self._verify_failed_login_isolation()

    def test_shared_store_outage_keeps_isolated_password_protection(self):
        store = FixedWindowRateLimiter(MemoryStorage())
        with (
            patch.object(rate_limits.settings, "rate_limit_enabled", True),
            patch.object(rate_limits.settings, "rate_limit_login_per_15min", 5),
            patch.object(rate_limits, "_password_login_store", side_effect=StorageError("unavailable")),
            patch.object(rate_limits, "_password_login_fallback", store),
        ):
            self._verify_failed_login_isolation()
