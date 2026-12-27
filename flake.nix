{
  description = "Babu durable agent harness";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";

    pyproject-nix = {
      url = "github:pyproject-nix/pyproject.nix";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    uv2nix = {
      url = "github:pyproject-nix/uv2nix";
      inputs.nixpkgs.follows = "nixpkgs";
      inputs.pyproject-nix.follows = "pyproject-nix";
    };

    pyproject-build-systems = {
      url = "github:pyproject-nix/build-system-pkgs";
      inputs.nixpkgs.follows = "nixpkgs";
      inputs.pyproject-nix.follows = "pyproject-nix";
      inputs.uv2nix.follows = "uv2nix";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      pyproject-nix,
      uv2nix,
      pyproject-build-systems,
      ...
    }:
    let
      inherit (nixpkgs) lib;
      systems = [ "x86_64-linux" ];
      forAllSystems = lib.genAttrs systems;
      workspace = uv2nix.lib.workspace.loadWorkspace { workspaceRoot = ./.; };
      overlay = workspace.mkPyprojectOverlay { sourcePreference = "wheel"; };
      pythonSets = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        (pkgs.callPackage pyproject-nix.build.packages { python = pkgs.python313; }).overrideScope (
          lib.composeManyExtensions [
            pyproject-build-systems.overlays.wheel
            overlay
          ]
        )
      );
      # Ruff and mypy come from uv.lock, the other tools from nixpkgs. Rumdl also checks relative links and anchors.
      # No tool checks .env.example, which holds two placeholders, and the lock files, which other tools write.
      lintTools = pkgs: [
        pkgs.actionlint
        pkgs.deadnix
        pkgs.nixfmt
        pkgs.rumdl
        pkgs.statix
        pkgs.taplo
        pkgs.yamlfmt
        pkgs.yamllint
      ];

      qualityTools = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        pkgs.writeShellApplication {
          name = "babu-quality";
          runtimeInputs = [
            (pythonSets.${system}.mkVirtualEnv "babu-quality-python" workspace.deps.all)
            pkgs.findutils
            pkgs.git
          ]
          ++ lintTools pkgs;
          text = ''
            # Without "check", format the files and apply the safe lint fixes.
            mode="''${1:-fix}"

            # List the files of one language. A flake source has no .git directory.
            files() {
              local found
              if [ -e .git ]; then
                found="$(git ls-files -co --exclude-standard -- "$@")"
              else
                found="$(for pattern in "$@"; do find . -name "$pattern" -type f; done)"
              fi

              if [ -z "$found" ]; then
                echo "babu-quality: no $* file" >&2
                return 1
              fi

              printf '%s\n' "$found"
            }

            nix="$(files '*.nix')"
            toml="$(files '*.toml')"
            yaml="$(files '*.yml' '*.yaml' .yamlfmt)"
            # Ruff and rumdl find their files, but accept an empty result.
            files '*.py' >/dev/null
            files '*.md' >/dev/null
            mapfile -t nix <<<"$nix"
            mapfile -t toml <<<"$toml"
            mapfile -t yaml <<<"$yaml"

            if [ "$mode" != check ]; then
              python scripts/blank-lines.py --fix src tests scripts
              # The check mode reports the findings that need a person.
              ruff check --fix --exit-zero .
              ruff format .
              nixfmt "''${nix[@]}"
              rumdl fmt .
              taplo fmt "''${toml[@]}"
              yamlfmt "''${yaml[@]}"
              exit
            fi

            ruff format --no-cache --check .
            ruff check --no-cache .
            python scripts/blank-lines.py src tests scripts
            nixfmt --check "''${nix[@]}"
            statix check .
            deadnix --fail "''${nix[@]}"
            rumdl fmt --no-cache --check .
            rumdl check --no-cache .
            taplo fmt --check "''${toml[@]}"
            taplo lint "''${toml[@]}"
            yamlfmt -lint "''${yaml[@]}"
            yamllint --strict "''${yaml[@]}"
            actionlint .github/workflows/*.yml
          '';
        }
      );
    in
    {
      # `nix fmt` formats every file and applies the safe lint fixes.
      formatter = forAllSystems (system: qualityTools.${system});

      packages = forAllSystems (
        system:
        let
          environment = pythonSets.${system}.mkVirtualEnv "babu" workspace.deps.default;
        in
        {
          default = environment;
          babu = environment;
        }
      );

      checks = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          environment = pythonSets.${system}.mkVirtualEnv "babu-check" workspace.deps.all;
          source = lib.fileset.toSource {
            root = ./.;
            fileset = lib.fileset.unions [
              ./docs/reference
              ./scripts
              ./src
              ./tests
              ./config.example.toml
              ./pyproject.toml
            ];
          };
        in
        {
          application = pkgs.runCommand "babu-check" { nativeBuildInputs = [ environment ]; } ''
            export HOME="$TMPDIR/home"
            mkdir -p "$HOME"
            cp -R ${source} "$TMPDIR/source"
            chmod -R u+w "$TMPDIR/source"
            cd "$TMPDIR/source"
            pytest -q
            mypy
            python scripts/generate_reference.py --check
            babu check-config --config config.example.toml
            touch "$out"
          '';

          # Evaluation alone does not show that the shell builds.
          development = self.devShells.${system}.default;

          quality =
            pkgs.runCommand "babu-quality-check"
              {
                nativeBuildInputs = [ qualityTools.${system} ];
              }
              ''
                export HOME="$TMPDIR/home"
                cp -R ${
                  lib.fileset.toSource {
                    root = ./.;
                    fileset = lib.fileset.gitTracked ./.;
                  }
                } "$TMPDIR/source"
                chmod -R u+w "$TMPDIR/source"
                cd "$TMPDIR/source"
                babu-quality check
                touch "$out"
              '';
        }
      );

      devShells = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
          editableOverlay = workspace.mkEditablePyprojectOverlay { root = "$REPO_ROOT"; };
          pythonSet = (pythonSets.${system}.overrideScope editableOverlay).overrideScope (
            final: previous: {
              babu = previous.babu.overrideAttrs (old: {
                nativeBuildInputs = old.nativeBuildInputs ++ final.resolveBuildSystem { editables = [ ]; };
              });
            }
          );
          environment = pythonSet.mkVirtualEnv "babu-dev" workspace.deps.all;
        in
        {
          default = pkgs.mkShell {
            packages = [
              environment
              pkgs.uv
            ]
            ++ lintTools pkgs;
            env = {
              UV_NO_SYNC = "1";
              UV_PYTHON = pythonSet.python.interpreter;
              UV_PYTHON_DOWNLOADS = "never";
            };
            shellHook = ''
              unset PYTHONPATH
              export REPO_ROOT=$(git rev-parse --show-toplevel)
            '';
          };
        }
      );
    };
}
