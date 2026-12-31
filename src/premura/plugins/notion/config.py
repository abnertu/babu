from pathlib import Path
from typing import Annotated, Any, cast

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from premura.config import StrictModel


class NotionDatabaseSettings(StrictModel):
    """One Notion data source."""

    data_source_id: Annotated[str, Field(min_length=1, description="ID of the data source.")]
    properties: Annotated[
        dict[str, str], Field(description="Property names that override the detection, by the argument that they hold.")
    ] = Field(default_factory=dict)


class NotionUserDatabases(StrictModel):
    """The data sources of one principal."""

    tasks: Annotated[NotionDatabaseSettings, Field(description="Tasks.")]
    finance: Annotated[NotionDatabaseSettings, Field(description="Transactions.")]
    projects: Annotated[
        NotionDatabaseSettings | None, Field(description="Projects. Without it, the relation of the tasks decides.")
    ] = None
    categories: Annotated[
        NotionDatabaseSettings | None, Field(description="Categories. Without it, the relation of the transactions decides.")
    ] = None
    accounts: Annotated[
        NotionDatabaseSettings | None, Field(description="Accounts. Without it, the relation of the transactions decides.")
    ] = None


class NotionSettings(StrictModel):
    """The Notion plugin."""

    enabled: Annotated[bool, Field(description="Load the plugin. It then needs `default` or `users`.")] = False
    default: Annotated[NotionUserDatabases | None, Field(description="Data sources of each principal without its own.")] = None
    users: Annotated[
        dict[str, NotionUserDatabases],
        Field(description="Data sources of one principal, by `discord:<user-id>` or `local:<unix-uid>`."),
    ] = Field(default_factory=dict)

    @model_validator(mode="after")
    def require_databases(self) -> "NotionSettings":
        if self.enabled and self.default is None and not self.users:
            raise ValueError("Enabled Notion plugin requires default databases or per-principal databases")

        return self

    def get_for_user(self, principal_id: str) -> NotionUserDatabases:
        result = self.users.get(principal_id, self.default)
        if result is None:
            raise ValueError("No Notion databases configured for this principal")

        return result


class NotionSecrets(BaseSettings):
    """The credential of the Notion plugin."""

    model_config = SettingsConfigDict(extra="ignore", hide_input_in_errors=True)
    token: SecretStr = Field(validation_alias="NOTION_TOKEN", min_length=1, description="Token of the integration.")

    @classmethod
    def load(cls, env_file: Path | None) -> "NotionSecrets":
        return cast(NotionSecrets, cast(Any, cls)(_env_file=env_file))
