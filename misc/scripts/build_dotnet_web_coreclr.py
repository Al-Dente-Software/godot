#!/usr/bin/env python3
"""Build what a C# project needs to export for the web on CoreCLR instead of Mono (Windows host, experimental).

Builds our fork of .NET 12's CoreCLR browser runtime, and sets up a .NET 12 SDK in the toolchain folder that
exports with it. Run build_dotnet_web.py first: this uses its Emscripten, editor, C# packages and export templates.

    python misc/scripts/build_dotnet_web_coreclr.py [--toolchain ../al-dente-web-toolchain-dlink]
        [--microsoft] [--runtime ../drw-clrmt] [--jobs 16] [--steps ...]

The runtime is a checkout of the coreclr-threads-side-module branch of our dotnet/runtime fork. Keep its path short,
or the build goes over Windows' limit for the length of paths.

With --microsoft it's the coreclr-ms-threads-r2r branch instead, by default in ../drw-clrms. That one builds on the
threads that Microsoft is writing for CoreCLR in the browser. Both can be installed next to each other.

To export a project with it:
- Set GodotWebRuntime to CoreCLR in the project's Directory.Build.props, and target net12.0 for the web.
- With --microsoft, also set GodotWebRuntimeIdentifier to browser-threads-wasm there.
- Add <toolchain>/coreclr-packages (or coreclr-ms-packages) and .NET 12's own feed (DOTNET_FEED) to the project's nuget.config.
- Run the editor with the environment that the "sdk" step prints.
"""

import argparse
import json
import os
import shutil
import sys
import zipfile
from pathlib import Path
from typing import NamedTuple

from build_dotnet_web import DOTNET_EMSCRIPTEN, DOTNET_RUNTIME, ROOT, run

VERSION = "12.0.0-dev"
DOTNET_FEED = "https://pkgs.dev.azure.com/dnceng/public/_packaging/dotnet12/nuget/v3/index.json"
PACKAGES = (
    "Microsoft.NET.Sdk.WebAssembly.Pack",
    "Microsoft.NETCore.App.Ref",
    "Microsoft.NETCore.App.Crossgen2.win-x64",
)
STEPS = ("runtime", "sdk")


class Flavor(NamedTuple):
    checkout: str
    runtime_pack: str
    build_option: str
    targets: str  # Where the source of the WebAssembly SDK's targets is.
    suffix: str  # Of the folders in the toolchain.


COMMUNITY = Flavor(
    "drw-clrmt",
    "Microsoft.NETCore.App.Runtime.multithread.browser-wasm",
    "/p:WasmEnableThreads=true",
    "src/mono/browser/build",
    "",
)
MICROSOFT = Flavor(
    "drw-clrms",
    "Microsoft.NETCore.App.Runtime.browser-threads-wasm",
    "/p:TargetRid=browser-threads-wasm",
    "src/wasm/browser/build",
    "-ms",
)


def build_runtime(toolchain, runtime, flavor, jobs):
    system = os.environ["SystemRoot"]
    # It brings its own SDK, and its scripts don't run when Windows is told not to look in the current folder.
    unwanted = ("DOTNET_ROOT", "NODEFAULTCURRENTDIRECTORYINEXEPATH")
    env = {name: value for name, value in os.environ.items() if name.upper() not in unwanted}
    path = [rf"{system}\System32", system, rf"{system}\System32\WindowsPowerShell\v1.0", env.pop("PATH")]
    env["PATH"] = os.pathsep.join(path)
    env["EMSDK_PATH"] = (toolchain / "emsdk-dotnet").as_posix() + "/"
    # Build servers that stay running would lock the files of the next build.
    env["MSBUILDDISABLENODEREUSE"] = "1"
    env["MSBUILDUSESERVER"] = env["DOTNET_CLI_USE_MSBUILD_SERVER"] = "0"
    env["CMAKE_BUILD_PARALLEL_LEVEL"] = str(jobs)
    # npm's global folder has to exist.
    env["APPDATA"] = str(toolchain / "runtime-appdata")
    (toolchain / "runtime-appdata" / "npm").mkdir(parents=True, exist_ok=True)
    # Emscripten prints a message on its first use, which the build would take for its version.
    run("cmd", "/c", "emsdk_env.cmd", "&&", "emcc", "--version", env=env, cwd=toolchain / "emsdk-dotnet")
    run("cmd", "/c", runtime / "build.cmd", "-os", "browser", "-c", "Release", "-subset", "clr+libs+host+packs",
        "/p:RuntimeFlavor=CoreCLR", flavor.build_option, env=env, cwd=runtime)  # fmt: skip


def install_sdk(toolchain, runtime, flavor):
    """Makes the SDK from the one the runtime was built with, which is a daily build with no other fixed source."""
    sdk = toolchain / f"dotnet12{flavor.suffix}"
    home = toolchain / f"dotnet12{flavor.suffix}-home"
    version = json.loads((runtime / "global.json").read_text(encoding="utf-8"))["tools"]["dotnet"]
    if not (sdk / "sdk" / version).exists():
        shutil.copytree(runtime / ".dotnet", sdk, dirs_exist_ok=True)

    # The Emscripten packages that build_dotnet_web.py put ours in, under the version this SDK asks for.
    manifest = next((sdk / "sdk-manifests").glob("12*/microsoft.net.workload.emscripten.current/*/WorkloadManifest.json"))
    packs = json.loads(manifest.read_text(encoding="utf-8"))["packs"]
    for name in ("Cache", "Node", "Python", "Sdk"):
        pack = f"Microsoft.NET.Runtime.Emscripten.{DOTNET_EMSCRIPTEN}.{name}.win-x64"
        # The manifest has no suffix for the system, its packs are aliases.
        pack_version = next(
            value["version"] for value in packs.values() if pack in (value.get("alias-to") or {}).values()
        )
        target = sdk / "packs" / pack / pack_version
        if not target.exists():
            shutil.copytree(toolchain / "dotnet11" / "packs" / pack / DOTNET_RUNTIME, target)

    shipping = runtime / "artifacts" / "packages" / "Release" / "Shipping"
    packages = toolchain / f"coreclr{flavor.suffix}-packages"
    packages.mkdir(exist_ok=True)
    for name in (flavor.runtime_pack, *PACKAGES):
        shutil.copyfile(shipping / f"{name}.{VERSION}.nupkg", packages / f"{name}.{VERSION}.nupkg")
        # The version is always the same, so NuGet would keep using a previous build.
        cached = home / ".nuget" / "packages" / name.lower() / VERSION
        if cached.exists():
            shutil.rmtree(cached)

    install_workload(sdk, runtime, shipping, flavor)
    if flavor is MICROSOFT:
        add_runtime_identifier(sdk / "sdk" / version)
    print(f"Installed the SDK in {sdk}. Export with this environment:")
    for name, value in (
        ("PATH", f"{sdk}{os.pathsep}%PATH%"),
        ("DOTNET_ROOT", sdk),
        ("DOTNET_CLI_HOME", home),
        ("DOTNET_MULTILEVEL_LOOKUP", 0),
        # Where Emscripten can build the system libraries it's missing, the SDK's own cache is read-only.
        # An SDK clears the cache that another one used last, which breaks exports that run at the same time.
        ("WasmCachePath", (toolchain / f"em-cache{flavor.suffix}").as_posix()),
        # The editor is built for an older .NET, and this SDK only has a preview of 12.
        ("DOTNET_ROLL_FORWARD", "LatestMajor"),
        ("DOTNET_ROLL_FORWARD_TO_PRERELEASE", 1),
        # Otherwise the export waits for the build servers it started, which stay running.
        ("MSBUILDDISABLENODEREUSE", 1),
        ("UseSharedCompilation", "false"),
    ):
        print(f"  {name}={value}")


def install_workload(sdk, runtime, shipping, flavor):
    """Installs the wasm-tools workload from our build, which links the games."""
    manifests = sdk / "sdk-manifests"
    manifest = next(manifests.glob("12*/microsoft.net.workload.mono.toolchain.current/*"))
    package = next(shipping.glob(f"Microsoft.NET.Workload.Mono.ToolChain.Current.Manifest*{VERSION}.nupkg"))
    with zipfile.ZipFile(package) as file:
        for name in file.namelist():
            if name.startswith("data/") and not name.endswith("/"):
                (manifest / Path(name).name).write_bytes(file.read(name))
    # Ours can ask for a newer manifest of Emscripten than this SDK has.
    path = manifest / "WorkloadManifest.json"
    content = json.loads(path.read_text(encoding="utf-8"))
    emscripten = next(manifests.glob("12*/microsoft.net.workload.emscripten.current/*")).name
    content["depends-on"] = {"Microsoft.NET.Workload.Emscripten.Current": emscripten}
    path.write_text(json.dumps(content, indent=2), encoding="utf-8")

    pack = sdk / "packs" / "Microsoft.NET.Runtime.WebAssembly.Sdk" / VERSION
    if pack.exists():
        shutil.rmtree(pack)
    with zipfile.ZipFile(shipping / f"Microsoft.NET.Runtime.WebAssembly.Sdk.{VERSION}.nupkg") as file:
        file.extractall(pack, [name for name in file.namelist() if name.split("/")[0] in ("Sdk", "tasks")])
    # An incremental build doesn't update that package, so take the targets from the source.
    for source in (runtime / flavor.targets).iterdir():
        if (pack / "Sdk" / source.name).exists():
            shutil.copyfile(source, pack / "Sdk" / source.name)

    installed = sdk / "metadata" / "workloads" / manifest.parents[1].name / "InstalledWorkloads"
    installed.mkdir(parents=True, exist_ok=True)
    (installed / "wasm-tools").touch()


def add_runtime_identifier(sdk):
    """Tells the SDK about browser-threads-wasm, which it doesn't know yet."""
    path = sdk / "Microsoft.NETCoreSdk.BundledVersions.props"
    content = path.read_text(encoding="utf-8")
    if "browser-threads-wasm" not in content:
        content = content.replace("browser-wasm", "browser-wasm;browser-threads-wasm")
        path.write_text(content, encoding="utf-8")
    for name in ("PortableRuntimeIdentifierGraph.json", "RuntimeIdentifierGraph.json"):
        path = sdk / name
        graph = json.loads(path.read_text(encoding="utf-8"))
        graph["runtimes"]["browser-threads-wasm"] = {"#import": ["browser"]}
        path.write_text(json.dumps(graph, indent=2), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--toolchain", type=Path, default=ROOT.parent / "al-dente-web-toolchain-dlink")
    parser.add_argument("--microsoft", action="store_true", help="use the version with Microsoft's threads")
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    parser.add_argument("--steps", nargs="+", choices=STEPS, default=STEPS)
    args = parser.parse_args()
    toolchain = args.toolchain.resolve()
    flavor = MICROSOFT if args.microsoft else COMMUNITY
    runtime = (args.runtime or ROOT.parent / flavor.checkout).resolve()

    if not (toolchain / "emsdk-dotnet").exists():
        sys.exit(f"{toolchain / 'emsdk-dotnet'} is missing: run build_dotnet_web.py first")
    if "runtime" in args.steps:
        build_runtime(toolchain, runtime, flavor, args.jobs)
    if "sdk" in args.steps:
        install_sdk(toolchain, runtime, flavor)


if __name__ == "__main__":
    main()
