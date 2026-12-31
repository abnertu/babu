from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path

from premura.config import ApplicationConfig
from premura.harness.runner import RunRunner
from premura.harness.store import Database, RunStore
from premura.llm.client import LLMClient
from premura.plugins.loader import PluginConfiguration
from premura.plugins.notion.client import NotionClient
from premura.plugins.notion.config import NotionSecrets
from premura.plugins.notion.plugin import NotionPlugin
from premura.tools.executor import ToolExecutor
from premura.tools.policy import Policy
from premura.tools.registry import ToolRegistry


def database_path(config: ApplicationConfig) -> Path:
    return config.harness.state_dir / "premura.db"


@asynccontextmanager
async def open_store(config: ApplicationConfig) -> AsyncIterator[RunStore]:
    path = database_path(config)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    database = Database(path)
    try:
        await database.open()
        yield RunStore(database)
    finally:
        await database.close()


@asynccontextmanager
async def open_harness(config: ApplicationConfig, env_file: Path | None = None) -> AsyncIterator[RunRunner]:
    plugins = PluginConfiguration(config)
    settings = config.harness
    async with AsyncExitStack() as stack:
        store = await stack.enter_async_context(open_store(config))
        registry = ToolRegistry()
        if plugins.notion and plugins.notion.enabled:
            token = NotionSecrets.load(env_file).token
            plugin = NotionPlugin(plugins.notion, NotionClient(token.get_secret_value()))
            stack.push_async_callback(plugin.close)
            plugin.register(registry)

        llm = LLMClient(
            str(config.llm.base_url), config.llm.model, config.llm.temperature, config.llm.max_tokens, config.llm.timeout_seconds
        )
        stack.push_async_callback(llm.close)
        path = settings.instructions_path or Path(__file__).parent / "harness/default_preferences.md"
        raw = path.read_bytes()
        if len(raw) > settings.instructions_max_bytes:
            raise ValueError("Instructions exceed configured size limit")

        yield RunRunner(llm, registry, ToolExecutor(registry, Policy()), store, settings, raw.decode("utf-8"))
