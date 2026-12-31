# Deployment with Forma

The flake output `formaModules.default` runs `premura run` as a system service on an Arch machine that [Forma](https://github.com/abnertu/forma) manages.
The module needs an enabled Discord plugin. On another system, write your own service.

## Declare the service

Add the flake input and the module to the flake of the machine:

```nix
{
  inputs.forma.url = "github:abnertu/forma";
  inputs.premura.url = "github:abnertu/premura";

  outputs =
    { forma, premura, ... }:
    forma.lib.mkFlake {
      modules = [
        premura.formaModules.default
        ./configuration.nix
      ];
    };
}
```

Then set the options in `configuration.nix`:

```nix
{
  services.premura = {
    enable = true;
    settings = {
      llm = {
        base_url = "https://models.example/v1";
        model = "your-model-name";
      };
      plugins.discord = {
        enabled = true;
        guild_id = 1;
        channel_id = 2;
        owner_user_ids = [ 3 ];
      };
    };
  };
}
```

[nix/module.nix](../nix/module.nix) declares each option. The [configuration reference](reference/configuration.md) lists the keys of `settings`.

- The settings enter the Nix store, which each account can read. Put no token in them.
- Do not set `harness.state_dir`. The unit gives the service write access to `/var/lib/premura` only.
- `localModel = true` makes the service depend on `llama-swap.service` and on the prepared AI services of Forma.
- `localModel` does not change the address. To use the loopback address, set `llm.base_url` to `http://127.0.0.1:11434/v1`.

## Prepare the tokens

1. Create the directory:

   ```bash
   sudo install -d /etc/premura
   ```

2. Create the file with mode `0600` and owner `root`:

   ```bash
   sudo install -m 600 /dev/null /etc/premura/agent.env
   ```

3. Write the tokens into it with `sudoedit /etc/premura/agent.env`:

   ```text
   DISCORD_TOKEN=...
   NOTION_TOKEN=...
   ```

The file can hold only these two names. `NOTION_TOKEN` is necessary only if the Notion plugin is enabled.

- A value is one word without a quotation mark, `\`, `#` or `$`. One pair of quotation marks can surround it.
- A comment starts with `#` and needs its own line. It can hold no `\`.
- A deployment refuses another content, because systemd and Premura could read it in two ways. The message names the rule and never the value.
- `forma plan` makes the same check and changes nothing.

Until the file exists, each deployment reports `not ready` and writes no unit and no `config.toml`.

## What a deployment does

| Path | Content | Owner and mode |
| --- | --- | --- |
| `/etc/premura/config.toml` | The settings | `root:premura`, `0640` |
| `/etc/premura/agent.env` | The tokens, which you write | `root:root`, `0600` |
| `/etc/systemd/system/premura.service` | The unit | `root:root`, `0644` |
| `/var/lib/premura/premura.db` | The runs | `premura:premura` |

Before it changes the machine, a deployment makes these checks. If one fails, the deployment stops, and a running service continues:

- `agent.env` belongs to root, no other account can read it, and it holds only the two names.
- `premura check-config` accepts the settings.
- `premura check-runtime` accepts the tokens and the schema number of the database.

A changed setting or a new version restarts the service. The service then continues interrupted runs, as [harness execution](harness.md) describes.
A run that another version of Premura started, or that had other Notion settings, ends as `failed` instead.

After a failure, systemd starts the service again. The delay grows from 5 seconds to 5 minutes.
After 30 starts in 6 hours, systemd stops trying. The next deployment starts the service again.

## Remove the service

Set `enable = false` and deploy. The deployment stops the service and removes the unit and `config.toml`.
It keeps `agent.env` and `/var/lib/premura`. Forma disables the account and keeps it.
