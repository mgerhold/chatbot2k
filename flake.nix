{
  description = "chatbot2k | development shell with uv and Node.js";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";
    flake-utils.url = "github:numtide/flake-utils";
  };

  outputs = { self, nixpkgs, flake-utils }:
    flake-utils.lib.eachDefaultSystem (system:
      let
        pkgs = import nixpkgs { inherit system; };
      in {
        devShells.default = pkgs.mkShell {
          name = "chatbot2k";

          packages = with pkgs; [
            git
            # Tailwind CSS v4 needs Node.js 20 or newer (see "engines" in package.json).
            nodejs_24
            # Installs the Python version and the dependencies from pyproject.toml / uv.lock.
            uv
          ];

          shellHook = ''
            echo "chatbot2k dev shell: node $(node --version), $(uv --version)"
          '';
        };
      });
}
