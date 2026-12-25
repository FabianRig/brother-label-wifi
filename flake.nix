{
  description = "Guide Brother label printers through Wi-Fi and network setup over USB";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

  outputs =
    { self, nixpkgs }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
      ];
      forAllSystems = nixpkgs.lib.genAttrs systems;
    in
    {
      packages = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        {
          default = pkgs.python313Packages.buildPythonApplication {
            pname = "brother-label-wifi";
            version = (builtins.fromTOML (builtins.readFile ./pyproject.toml)).project.version;
            pyproject = true;
            src = self;

            build-system = [ pkgs.python313Packages.hatchling ];
            dependencies = with pkgs.python313Packages; [
              pyusb
              questionary
              rich
              typer
            ];

            nativeCheckInputs = [ pkgs.python313Packages.pytestCheckHook ];
            pythonImportsCheck = [ "brother_label_wifi" ];

            meta = {
              description = "Guide Brother label printers through Wi-Fi and network setup over USB";
              homepage = "https://github.com/FabianRig/brother-label-wifi";
              license = pkgs.lib.licenses.gpl3Plus;
              mainProgram = "brother-label-wifi";
              platforms = pkgs.lib.platforms.linux;
            };
          };
        }
      );

      devShells = forAllSystems (
        system:
        let
          pkgs = nixpkgs.legacyPackages.${system};
        in
        {
          default = pkgs.mkShell {
            packages = [
              pkgs.uv
              pkgs.python313
              pkgs.libusb1
            ];
            LD_LIBRARY_PATH = pkgs.lib.makeLibraryPath [ pkgs.libusb1 ];
            UV_PYTHON = "${pkgs.python313}/bin/python3.13";
            UV_PYTHON_DOWNLOADS = "never";
          };
        }
      );
    };
}
