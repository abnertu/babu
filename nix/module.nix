# The Babu service of an Arch machine that Forma manages. The module uses the options of Forma:
# `arch.extensions`, `users` and `nixpkgs.hostPlatform`.
{ self }:
{ config, lib, ... }:
let
  cfg = config.services.babu;
  package = self.packages.${config.nixpkgs.hostPlatform}.babu;
  modelUnit = lib.optionalString cfg.localModel " llama-swap.service";
in
{
  options.services.babu = {
    enable = lib.mkEnableOption "the Babu service";
    localModel = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = ''
        Whether the model server is the llama-swap of this machine. The service then needs the prepared AI group
        and its unit. `settings.llm.base_url` still selects the address, such as `http://127.0.0.1:11434/v1`.
      '';
    };
    settings = lib.mkOption {
      type = lib.types.attrsOf lib.types.anything;
      default = { };
      description = "Content of `config.toml`. It enters the Nix store, so it must hold no token.";
    };
  };

  config = lib.mkIf cfg.enable {
    users.groups.babu = { };
    users.systemUsers.babu = {
      group = "babu";
      home = "/var/lib/babu";
    };
    arch.extensions.babu = {
      label = "babu";
      adapter = ./adapter.py;
      requires = lib.optional cfg.localModel "ai";
      notReady = "/etc/babu/agent.env does not exist";
      # The adapter writes these paths, so `environment.etc` must not name them.
      reservedPaths = [
        "babu/"
        "systemd/system/babu.service"
      ];
      purge = true;
      manifest = {
        executable = lib.getExe package;
        inherit (cfg) settings;
        config = "/etc/babu/config.toml";
        secrets = "/etc/babu/agent.env";
        unitPath = "/etc/systemd/system/babu.service";
        stateHome = "/var/lib";
        receipt = "/var/lib/nix-config/arch/babu.ready";
        pending = "/var/lib/nix-config/arch/babu.pending";
        # With XDG_CONFIG_HOME=/etc, Babu would load /etc/babu/agent.env itself, which only root can read.
        # A start that always fails is tried for about two hours, with up to five minutes between two tries.
        unit = ''
          [Unit]
          Description=Babu
          After=network-online.target${modelUnit}
          Wants=network-online.target
          ${lib.optionalString cfg.localModel "Requires=llama-swap.service"}
          StartLimitIntervalSec=6h
          StartLimitBurst=30

          [Service]
          Type=simple
          User=babu
          Group=babu
          EnvironmentFile=/etc/babu/agent.env
          Environment=XDG_STATE_HOME=/var/lib
          ExecStart=${lib.getExe package} run --config /etc/babu/config.toml
          Restart=on-failure
          RestartSec=5
          RestartSteps=5
          RestartMaxDelaySec=5min
          StateDirectory=babu
          StateDirectoryMode=0750
          NoNewPrivileges=true
          PrivateTmp=true
          ProtectSystem=strict
          ProtectHome=true

          [Install]
          WantedBy=multi-user.target
        '';
      };
    };
  };
}
