{
  description = "Self-hosted personal agent";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
    # Only the check of the deployment uses it. On a machine, Forma supplies its own.
    host-engine = {
      url = "github:abnertu/host-engine";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      host-engine,
    }:
    let
      inherit (nixpkgs) lib;
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};

      # The aiohttp of nixpkgs 26.05 lacks the fixes of 3.14.3 and 3.14.4 for a client: an out-of-bounds read in the
      # response parser and WebSocket messages past the size limit. The new aiohttp needs the new yarl.
      # Remove both overrides when nixpkgs has them.
      python = pkgs.python313.override {
        self = python;
        packageOverrides = _final: previous: {
          aiohttp = previous.aiohttp.overridePythonAttrs (old: rec {
            version = "3.14.5";
            src = old.src.override {
              tag = "v${version}";
              hash = "sha256-gSxqab8AYJ6PsMP1PYWUxQ8TJ9KtEehoekLD8ziBt+g=";
            };
            # Leave out the optional decoders. Brotli 1.2.0 has an out-of-bounds write.
            dependencies = lib.subtractLists old.optional-dependencies.speedups old.dependencies;
            # The test selection of nixpkgs is for its own version.
            doCheck = false;
          });
          yarl = previous.yarl.overridePythonAttrs (old: rec {
            version = "1.25.1";
            src = old.src.override {
              tag = "v${version}";
              hash = "sha256-cQsVglP3OqaQW95OYPlbWCFTs5p6L5wOzx7QCIqqJ9U=";
            };
            doCheck = false;
          });
        };
      };
      inherit (lib.importTOML ./pyproject.toml) project;

      # The build compares this list with the dependencies in pyproject.toml.
      dependencies = [
        # Voice support adds FFmpeg, and Premura only handles text.
        (python.pkgs.discordpy.override { withVoice = false; })
        python.pkgs.httpx
        python.pkgs.opencc
        python.pkgs.pydantic
        python.pkgs.pydantic-settings
      ];

      premura = python.pkgs.buildPythonPackage {
        pname = project.name;
        inherit (project) version;
        inherit dependencies;
        pyproject = true;
        src = lib.fileset.toSource {
          root = ./.;
          fileset = lib.fileset.unions [
            ./LICENSE
            ./pyproject.toml
            ./src
            ./tests
          ];
        };
        build-system = [ python.pkgs.hatchling ];
        # The tests run in each build of the package. A machine builds it with its own nixpkgs, and that
        # lock moves without this repository. So the versions that the machine runs are the tested ones.
        nativeCheckInputs = [
          python.pkgs.pytest-asyncio
          python.pkgs.pytestCheckHook
        ];
        meta = {
          inherit (project) description;
          license = lib.licenses.gpl3Plus;
          mainProgram = "premura";
        };
      };

      # Python with Premura, as a package or as the working tree, and the tools that import it.
      environment =
        package:
        python.withPackages (packages: [
          package
          packages.mypy
          packages.pytest
          packages.pytest-asyncio
        ]);

      # Rumdl also checks relative links and anchors.
      # No tool checks .env.example, which holds two placeholders, and flake.lock, which Nix writes.
      lintTools = [
        pkgs.actionlint
        pkgs.deadnix
        pkgs.nixfmt
        pkgs.ruff
        pkgs.rumdl
        pkgs.statix
        pkgs.taplo
        pkgs.yamlfmt
        pkgs.yamllint
      ];

      quality = pkgs.writeShellApplication {
        name = "premura-quality";
        runtimeInputs = lintTools ++ [
          pkgs.findutils
          pkgs.git
          python
        ];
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
              echo "premura-quality: no $* file" >&2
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
            python scripts/blank-lines.py --fix nix src tests scripts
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
          python scripts/blank-lines.py nix src tests scripts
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
      };
    in
    {
      # `nix fmt` formats every file and applies the safe lint fixes.
      formatter.${system} = quality;

      packages.${system} = {
        default = self.packages.${system}.premura;
        premura = python.pkgs.toPythonApplication premura;
      };

      # The service of a machine that Forma manages.
      formaModules.default = import ./nix/module.nix { inherit self; };

      checks.${system} = {
        deployment = import ./nix/check.nix {
          inherit lib pkgs self;
          inherit (host-engine.packages.${system}) adapterPython;
        };

        application =
          pkgs.runCommand "premura-check"
            {
              nativeBuildInputs = [ (environment premura) ];
            }
            ''
              export HOME="$TMPDIR/home"
              mkdir -p "$HOME"
              cp -R ${
                lib.fileset.toSource {
                  root = ./.;
                  fileset = lib.fileset.unions [
                    ./docs/reference
                    ./scripts
                    ./src
                    ./config.example.toml
                    ./pyproject.toml
                  ];
                }
              } "$TMPDIR/source"
              chmod -R u+w "$TMPDIR/source"
              cd "$TMPDIR/source"
              mypy
              python scripts/generate_reference.py --check
              ${lib.getExe self.packages.${system}.premura} check-config --config config.example.toml
              touch "$out"
            '';

        # The other checks do not show that the shell builds.
        development = self.devShells.${system}.default;

        quality = pkgs.runCommand "premura-quality-check" { nativeBuildInputs = [ quality ]; } ''
          export HOME="$TMPDIR/home"
          cp -R ${
            lib.fileset.toSource {
              root = ./.;
              fileset = lib.fileset.gitTracked ./.;
            }
          } "$TMPDIR/source"
          chmod -R u+w "$TMPDIR/source"
          cd "$TMPDIR/source"
          premura-quality check
          touch "$out"
        '';
      };

      devShells.${system}.default = pkgs.mkShell {
        packages = [
          (environment (
            python.pkgs.mkPythonEditablePackage {
              pname = project.name;
              inherit (project) version scripts;
              inherit dependencies;
              root = "$REPO_ROOT/src";
            }
          ))
        ]
        ++ lintTools;
        shellHook = ''
          unset PYTHONPATH
          export REPO_ROOT=$(git rev-parse --show-toplevel)
        '';
      };
    };
}
