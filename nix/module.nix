# The Premura service of an Arch machine that Forma manages. The module uses the options of Forma:
# `arch.extensions`, `users` and `nixpkgs.hostPlatform`.
{ self }:
{ config, lib, ... }:
let
  cfg = config.services.premura;
  package = self.packages.${config.nixpkgs.hostPlatform}.premura;
  modelUnit = lib.optionalString cfg.localModel " llama-swap.service";
in
{
  options.services.premura = {
    enable = lib.mkEnableOption "the Premura service";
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
    users.groups.premura = { };
    users.systemUsers.premura = {
      group = "premura";
      home = "/var/lib/premura";
    };
    # The panel of Forma connects to the socket of the local plugin.
    desktop.assistant.socket = lib.mkIf (cfg.settings.plugins.local.enabled or false) (
      lib.mkDefault "/run/premura/acp.sock"
    );
    arch.extensions.premura = {
      label = "premura";
      adapter = ./adapter.py;
      requires = lib.optional cfg.localModel "ai";
      notReady = "/etc/premura/agent.env does not exist";
      # The adapter writes these paths, so `environment.etc` must not name them.
      reservedPaths = [
        "premura/"
        "systemd/system/premura.service"
      ];
      purge = true;
      manifest = {
        executable = lib.getExe package;
        inherit (cfg) settings;
        config = "/etc/premura/config.toml";
        secrets = "/etc/premura/agent.env";
        unitPath = "/etc/systemd/system/premura.service";
        stateHome = "/var/lib";
        receipt = "/var/lib/nix-config/arch/premura.ready";
        pending = "/var/lib/nix-config/arch/premura.pending";
        # With XDG_CONFIG_HOME=/etc, Premura would load /etc/premura/agent.env itself, which only root can read.
        # Without an enabled plugin that needs a token, the file can be missing.
        # A start that always fails is tried for about two hours, with up to five minutes between two tries.
        unit = ''
          [Unit]
          Description=Premura
          After=network-online.target${modelUnit}
          Wants=network-online.target
          ${lib.optionalString cfg.localModel "Requires=llama-swap.service"}
          StartLimitIntervalSec=6h
          StartLimitBurst=30

          [Service]
          Type=simple
          User=premura
          Group=premura
          EnvironmentFile=-/etc/premura/agent.env
          Environment=XDG_STATE_HOME=/var/lib XDG_RUNTIME_DIR=/run
          ExecStart=${lib.getExe package} run --config /etc/premura/config.toml
          Restart=on-failure
          RestartSec=5
          RestartSteps=5
          RestartMaxDelaySec=5min
          StateDirectory=premura
          StateDirectoryMode=0750
          RuntimeDirectory=premura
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
