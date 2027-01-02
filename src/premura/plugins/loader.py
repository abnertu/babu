from pathlib import Path

from premura.config import ApplicationConfig, StrictModel
from premura.plugins.discord.config import DiscordSecrets, DiscordSettings
from premura.plugins.local.config import LocalSettings
from premura.plugins.notion.config import NotionSecrets, NotionSettings

MODELS: dict[str, type[StrictModel]] = {"discord": DiscordSettings, "local": LocalSettings, "notion": NotionSettings}


class PluginConfiguration:
    """Only built-in, explicitly named plugins may be loaded by the host."""

    def __init__(self, config: ApplicationConfig) -> None:
        unknown = config.plugins.keys() - MODELS.keys()
        if unknown:
            raise ValueError(f"Unknown plugins: {', '.join(sorted(unknown))}")

        self.discord: DiscordSettings | None = None
        self.local: LocalSettings | None = None
        self.notion: NotionSettings | None = None
        for name, raw in config.plugins.items():
            # Disabled plugins need no settings or credentials. A misspelled enable flag is still rejected.
            if raw.get("enabled") is False or raw == {}:
                if set(raw) - {"enabled"}:
                    MODELS[name].model_validate(raw)

                continue

            if name == "discord":
                self.discord = DiscordSettings.model_validate(raw)
            elif name == "local":
                self.local = LocalSettings.model_validate(raw)
            else:
                self.notion = NotionSettings.model_validate(raw)

    def check_host(self, env_file: Path | None) -> None:
        """Check the credentials and the accounts that the enabled plugins need."""
        if self.local and self.local.enabled:
            self.local.user_ids()

        if self.discord and self.discord.enabled:
            DiscordSecrets.load(env_file)

        if self.notion and self.notion.enabled:
            NotionSecrets.load(env_file)
