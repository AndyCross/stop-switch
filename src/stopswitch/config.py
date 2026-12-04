"""Everything comes from the environment. With nothing set, it runs locally on
SQLite with the stub models."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from .policy import Policy
from .store import DutyConfig, Store

PG_SCOPE = "https://ossrdbms-aad.database.windows.net/.default"


@dataclass
class Settings:
    db_path: str = "stopswitch.db"
    pg_dsn: str = ""
    pg_entra: bool = True
    foundry_endpoint: str = ""
    foundry_scope: str = "https://cognitiveservices.azure.com/.default"
    screener_deployment: str = ""
    observer_deployment: str = ""
    auth: str = "local"  # local | easyauth
    operators: list[str] = field(default_factory=list)
    policy_path: str = "policy.toml"
    duty: DutyConfig = field(default_factory=DutyConfig)

    @classmethod
    def from_env(cls) -> "Settings":
        e = os.environ.get
        duty = DutyConfig()
        duty.owner = e("STOPSWITCH_OWNER", duty.owner)
        duty.system_name = e("STOPSWITCH_SYSTEM_NAME", duty.system_name)
        duty.provider_contact = e("STOPSWITCH_PROVIDER_CONTACT", duty.provider_contact)
        duty.authority_contact = e("STOPSWITCH_AUTHORITY_CONTACT", duty.authority_contact)
        return cls(
            db_path=e("STOPSWITCH_DB", "stopswitch.db"),
            pg_dsn=e("STOPSWITCH_PG_DSN", ""),
            pg_entra=e("STOPSWITCH_PG_ENTRA", "1") == "1",
            foundry_endpoint=e("FOUNDRY_ENDPOINT", ""),
            foundry_scope=e("FOUNDRY_SCOPE", "https://cognitiveservices.azure.com/.default"),
            screener_deployment=e("SCREENER_DEPLOYMENT", ""),
            observer_deployment=e("OBSERVER_DEPLOYMENT", ""),
            auth=e("STOPSWITCH_AUTH", "local"),
            operators=[o.strip().lower() for o in e("STOPSWITCH_OPERATORS", "").split(",") if o.strip()],
            policy_path=e("STOPSWITCH_POLICY", "policy.toml"),
            duty=duty,
        )

    def store(self) -> Store:
        if self.pg_dsn:
            token = None
            if self.pg_entra:
                from azure.identity import DefaultAzureCredential

                cred = DefaultAzureCredential()
                token = lambda: cred.get_token(PG_SCOPE).token  # noqa: E731  (cached by azure-identity)
            return Store.postgres(self.pg_dsn, token, self.duty)
        return Store.sqlite(self.db_path, self.duty)

    def policy(self) -> Policy:
        return Policy.load(self.policy_path)

    def models(self, policy: Policy):
        from .models import FoundryClient, FoundryObserver, FoundryScreener, StubObserver, StubScreener

        client = FoundryClient(self.foundry_endpoint, self.foundry_scope) if self.foundry_endpoint else None
        screener = FoundryScreener(client, self.screener_deployment) if client and self.screener_deployment else StubScreener()
        observer = FoundryObserver(client, self.observer_deployment, policy) if client and self.observer_deployment else StubObserver()
        return screener, observer
