# Test the adapter, and render the manifest of a sample machine for it and for Premura.
# The sample declares the Forma options that the module sets, so no Forma is evaluated.
{
  lib,
  pkgs,
  self,
  adapterPython,
}:
let
  system = pkgs.stdenv.hostPlatform.system;
  any = lib.mkOption {
    type = lib.types.attrsOf lib.types.anything;
    default = { };
  };
  sample = lib.evalModules {
    modules = [
      self.formaModules.default
      {
        options = {
          arch.extensions = any;
          users.groups = any;
          users.systemUsers = any;
          nixpkgs.hostPlatform = lib.mkOption { type = lib.types.str; };
          desktop.assistant.socket = lib.mkOption { type = lib.types.nullOr lib.types.str; };
        };
        config.nixpkgs.hostPlatform = system;
        config.services.premura = {
          enable = true;
          localModel = true;
          settings = {
            harness.output_conversion = "s2tw";
            llm = {
              base_url = "http://127.0.0.1:11434/v1";
              model = "sample";
            };
            plugins.discord = {
              enabled = true;
              guild_id = 3;
              channel_id = 2;
              owner_user_ids = [ 1 ];
            };
            plugins.local = {
              enabled = true;
              users = [ "sample" ];
            };
          };
        };
      }
    ];
  };
in
pkgs.runCommand "premura-deployment-check"
  {
    nativeBuildInputs = [
      adapterPython
      pkgs.pyright
      self.packages.${system}.premura
    ];
    manifest = builtins.toJSON sample.config.arch.extensions.premura.manifest;
    passAsFile = [ "manifest" ];
  }
  ''
    export HOME="$TMPDIR"
    cp ${./adapter.py} adapter.py
    cp ${./test_adapter.py} test_adapter.py
    cp ${./render_sample.py} render_sample.py
    echo '{ "typeCheckingMode": "strict" }' > pyrightconfig.json
    pyright --pythonpath ${adapterPython}/bin/python .
    python test_adapter.py
    python render_sample.py "$manifestPath" config.toml
    premura check-config --config config.toml
    touch "$out"
  ''
