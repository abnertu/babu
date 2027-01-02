<!-- Generated from the code by `nix develop -c python scripts/generate_reference.py`. Do not edit. -->

# Command reference

```text
usage: premura [-h] [--version]
               {run,chat,check-config,check-runtime,runs,show,resume,cancel} ...

Self-hosted personal agent.

positional arguments:
  {run,chat,check-config,check-runtime,runs,show,resume,cancel}
    run                 Start each enabled transport: Discord and the local
                        socket.
    chat                Send one message. The model can execute the enabled
                        tools.
    check-config        Validate the configuration. It contacts no service.
    check-runtime       Validate the configuration, the credentials and the
                        accounts of the enabled plugins, and the schema of the
                        database. It contacts no service.
    runs                List the ID, the status and the session of your 20
                        most recent runs.
    show                Print the saved state of a run.
    resume              Continue a run that was interrupted or that waits for
                        you.
    cancel              Cancel a run. Completed external actions stay.

options:
  -h, --help            show this help message and exit
  --version             show program's version number and exit
```

## `premura run`

```text
usage: premura run [-h] [--config CONFIG] [--env-file ENV_FILE]

Start each enabled transport: Discord and the local socket.

options:
  -h, --help           show this help message and exit
  --config CONFIG      configuration file; default:
                       $XDG_CONFIG_HOME/premura/config.toml, or
                       ~/.config/premura/config.toml
  --env-file ENV_FILE  file with the plugin credentials; default: agent.env
                       beside the default file
```

## `premura chat`

```text
usage: premura chat [-h] [--config CONFIG] [--env-file ENV_FILE]
                    [--session SESSION]
                    message

Send one message. The model can execute the enabled tools.

positional arguments:
  message              text for the model

options:
  -h, --help           show this help message and exit
  --config CONFIG      configuration file; default:
                       $XDG_CONFIG_HOME/premura/config.toml, or
                       ~/.config/premura/config.toml
  --env-file ENV_FILE  file with the plugin credentials; default: agent.env
                       beside the default file
  --session SESSION    session that supplies the history; default: default
```

## `premura check-config`

```text
usage: premura check-config [-h] [--config CONFIG] [--env-file ENV_FILE]

Validate the configuration. It contacts no service.

options:
  -h, --help           show this help message and exit
  --config CONFIG      configuration file; default:
                       $XDG_CONFIG_HOME/premura/config.toml, or
                       ~/.config/premura/config.toml
  --env-file ENV_FILE  file with the plugin credentials; default: agent.env
                       beside the default file
```

## `premura check-runtime`

```text
usage: premura check-runtime [-h] [--config CONFIG] [--env-file ENV_FILE]

Validate the configuration, the credentials and the accounts of the enabled
plugins, and the schema of the database. It contacts no service.

options:
  -h, --help           show this help message and exit
  --config CONFIG      configuration file; default:
                       $XDG_CONFIG_HOME/premura/config.toml, or
                       ~/.config/premura/config.toml
  --env-file ENV_FILE  file with the plugin credentials; default: agent.env
                       beside the default file
```

## `premura runs`

```text
usage: premura runs [-h] [--config CONFIG] [--env-file ENV_FILE]

List the ID, the status and the session of your 20 most recent runs.

options:
  -h, --help           show this help message and exit
  --config CONFIG      configuration file; default:
                       $XDG_CONFIG_HOME/premura/config.toml, or
                       ~/.config/premura/config.toml
  --env-file ENV_FILE  file with the plugin credentials; default: agent.env
                       beside the default file
```

## `premura show`

```text
usage: premura show [-h] [--config CONFIG] [--env-file ENV_FILE] [--events |
                    --receipts]
                    run_id

Print the saved state of a run.

positional arguments:
  run_id               run ID that chat and runs print

options:
  -h, --help           show this help message and exit
  --config CONFIG      configuration file; default:
                       $XDG_CONFIG_HOME/premura/config.toml, or
                       ~/.config/premura/config.toml
  --env-file ENV_FILE  file with the plugin credentials; default: agent.env
                       beside the default file
  --events             print the events of the run
  --receipts           print the arguments and full results of its tool calls
```

## `premura resume`

```text
usage: premura resume [-h] [--config CONFIG] [--env-file ENV_FILE] [--approve]
                      [--input INPUT]
                      run_id

Continue a run that was interrupted or that waits for you.

positional arguments:
  run_id               run ID that chat and runs print

options:
  -h, --help           show this help message and exit
  --config CONFIG      configuration file; default:
                       $XDG_CONFIG_HOME/premura/config.toml, or
                       ~/.config/premura/config.toml
  --env-file ENV_FILE  file with the plugin credentials; default: agent.env
                       beside the default file
  --approve            approve the saved operation
  --input INPUT        answer for a run that waits for input
```

## `premura cancel`

```text
usage: premura cancel [-h] [--config CONFIG] [--env-file ENV_FILE] run_id

Cancel a run. Completed external actions stay.

positional arguments:
  run_id               run ID that chat and runs print

options:
  -h, --help           show this help message and exit
  --config CONFIG      configuration file; default:
                       $XDG_CONFIG_HOME/premura/config.toml, or
                       ~/.config/premura/config.toml
  --env-file ENV_FILE  file with the plugin credentials; default: agent.env
                       beside the default file
```
