<!-- Generated from the code by `nix develop -c python scripts/generate_reference.py`. Do not edit. -->

# Command reference

```text
usage: babu [-h] [--version]
            {run,chat,check-config,check-runtime,runs,show,resume,cancel} ...

A personal agent harness with durable runs.

positional arguments:
  {run,chat,check-config,check-runtime,runs,show,resume,cancel}
    run                 Start the Discord transport.
    chat                Send one message. The model can execute the enabled
                        tools.
    check-config        Validate the configuration. It contacts no service.
    check-runtime       Validate the configuration, the credentials of the
                        enabled plugins and the schema of the database. It
                        contacts no service.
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

## `babu run`

```text
usage: babu run [-h] [--config CONFIG] [--env-file ENV_FILE]

Start the Discord transport.

options:
  -h, --help           show this help message and exit
  --config CONFIG      configuration file; default:
                       $XDG_CONFIG_HOME/babu/config.toml, or
                       ~/.config/babu/config.toml
  --env-file ENV_FILE  file with the plugin credentials; default: agent.env
                       beside the default file
```

## `babu chat`

```text
usage: babu chat [-h] [--config CONFIG] [--env-file ENV_FILE]
                 [--session SESSION]
                 message

Send one message. The model can execute the enabled tools.

positional arguments:
  message              text for the model

options:
  -h, --help           show this help message and exit
  --config CONFIG      configuration file; default:
                       $XDG_CONFIG_HOME/babu/config.toml, or
                       ~/.config/babu/config.toml
  --env-file ENV_FILE  file with the plugin credentials; default: agent.env
                       beside the default file
  --session SESSION    session that supplies the history; default: default
```

## `babu check-config`

```text
usage: babu check-config [-h] [--config CONFIG] [--env-file ENV_FILE]

Validate the configuration. It contacts no service.

options:
  -h, --help           show this help message and exit
  --config CONFIG      configuration file; default:
                       $XDG_CONFIG_HOME/babu/config.toml, or
                       ~/.config/babu/config.toml
  --env-file ENV_FILE  file with the plugin credentials; default: agent.env
                       beside the default file
```

## `babu check-runtime`

```text
usage: babu check-runtime [-h] [--config CONFIG] [--env-file ENV_FILE]

Validate the configuration, the credentials of the enabled plugins and the
schema of the database. It contacts no service.

options:
  -h, --help           show this help message and exit
  --config CONFIG      configuration file; default:
                       $XDG_CONFIG_HOME/babu/config.toml, or
                       ~/.config/babu/config.toml
  --env-file ENV_FILE  file with the plugin credentials; default: agent.env
                       beside the default file
```

## `babu runs`

```text
usage: babu runs [-h] [--config CONFIG] [--env-file ENV_FILE]

List the ID, the status and the session of your 20 most recent runs.

options:
  -h, --help           show this help message and exit
  --config CONFIG      configuration file; default:
                       $XDG_CONFIG_HOME/babu/config.toml, or
                       ~/.config/babu/config.toml
  --env-file ENV_FILE  file with the plugin credentials; default: agent.env
                       beside the default file
```

## `babu show`

```text
usage: babu show [-h] [--config CONFIG] [--env-file ENV_FILE] [--events |
                 --receipts]
                 run_id

Print the saved state of a run.

positional arguments:
  run_id               run ID that chat and runs print

options:
  -h, --help           show this help message and exit
  --config CONFIG      configuration file; default:
                       $XDG_CONFIG_HOME/babu/config.toml, or
                       ~/.config/babu/config.toml
  --env-file ENV_FILE  file with the plugin credentials; default: agent.env
                       beside the default file
  --events             print the events of the run
  --receipts           print the arguments and full results of its tool calls
```

## `babu resume`

```text
usage: babu resume [-h] [--config CONFIG] [--env-file ENV_FILE] [--approve]
                   [--input INPUT]
                   run_id

Continue a run that was interrupted or that waits for you.

positional arguments:
  run_id               run ID that chat and runs print

options:
  -h, --help           show this help message and exit
  --config CONFIG      configuration file; default:
                       $XDG_CONFIG_HOME/babu/config.toml, or
                       ~/.config/babu/config.toml
  --env-file ENV_FILE  file with the plugin credentials; default: agent.env
                       beside the default file
  --approve            approve the saved operation
  --input INPUT        answer for a run that waits for input
```

## `babu cancel`

```text
usage: babu cancel [-h] [--config CONFIG] [--env-file ENV_FILE] run_id

Cancel a run. Completed external actions stay.

positional arguments:
  run_id               run ID that chat and runs print

options:
  -h, --help           show this help message and exit
  --config CONFIG      configuration file; default:
                       $XDG_CONFIG_HOME/babu/config.toml, or
                       ~/.config/babu/config.toml
  --env-file ENV_FILE  file with the plugin credentials; default: agent.env
                       beside the default file
```
