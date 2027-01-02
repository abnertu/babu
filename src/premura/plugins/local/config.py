import os
import pwd
from pathlib import Path
from typing import Annotated

from pydantic import Field, model_validator

from premura.config import StrictModel


class LocalSettings(StrictModel):
    """The Unix socket transport."""

    enabled: Annotated[bool, Field(description="Serve the socket `$XDG_RUNTIME_DIR/premura/acp.sock`.")] = False
    users: Annotated[
        list[Annotated[str, Field(min_length=1)]],
        Field(description="Accounts of this machine that can start and control runs on the socket. At least one."),
    ]

    @model_validator(mode="after")
    def authorized_users(self) -> "LocalSettings":
        if not self.users:
            raise ValueError("At least one local account is required")

        return self

    def user_ids(self) -> set[int]:
        """Return the numbers of the accounts. An unknown name is an error, so that a typing error shows at once."""
        unknown, found = [], set()
        for name in self.users:
            try:
                found.add(pwd.getpwnam(name).pw_uid)
            except KeyError:
                unknown.append(name)

        if unknown:
            raise ValueError(f"plugins.local.users names unknown accounts: {', '.join(unknown)}")

        return found


def socket_path() -> Path:
    directory = os.environ.get("XDG_RUNTIME_DIR", "")
    if not Path(directory).is_absolute():
        raise ValueError("The local plugin needs an absolute path in XDG_RUNTIME_DIR")

    return Path(directory) / "premura/acp.sock"
