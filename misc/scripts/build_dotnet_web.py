#!/usr/bin/env python3
"""Build everything a C# project needs to export for the web with this fork (Windows host).

Sets up its own Emscripten and .NET SDK in the toolchain folder, so nothing installed on the system changes,
builds our fork of the .NET browser runtime into that SDK, then builds the .NET editor, the C# packages and the
web export templates, and installs the templates.

    python misc/scripts/build_dotnet_web.py [--toolchain ../al-dente-web-toolchain-dlink]
        [--runtime ../dotnet-runtime-web] [--jobs 16] [--steps ...]

Godot is a side module, which .NET's main module loads, so both have to be built with the same Emscripten. Godot
needs a newer one for threads with dynamic linking than .NET comes with, hence the "runtime" step. It needs a
checkout of the dotnet-web-emscripten branch of our dotnet/runtime fork, made from the tag of DOTNET_RUNTIME.
"""

import argparse
import filecmp
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import version  # noqa: E402

EMSCRIPTEN = "6.0.12"
DOTNET_SDK = "11.0.101"
DOTNET_RUNTIME = "11.0.1"
# The names of .NET's own Emscripten packages have the version they came with.
DOTNET_EMSCRIPTEN = "6.0.2"
EMSCRIPTEN_CONFIG = """\
import os
emsdk_path = os.path.dirname(os.path.dirname(os.path.realpath(os.getenv('EM_CONFIG')).replace('\\\\', '/')))
LLVM_ROOT = emsdk_path + '/bin'
NODE_JS = emsdk_path + '/node/bin/node'
BINARYEN_ROOT = emsdk_path
"""
EMSDK_ENV = r"""@echo off
set EMSDK_PATH=%~dp0
set EMSDK_PYTHON=%EMSDK_PATH%python\python.exe
set DOTNET_EMSCRIPTEN_LLVM_ROOT=%EMSDK_PATH%bin\
set DOTNET_EMSCRIPTEN_NODE_JS=%EMSDK_PATH%node\bin\node.exe
set DOTNET_EMSCRIPTEN_BINARYEN_ROOT=%EMSDK_PATH%
"""
STEPS = ("toolchain", "runtime", "editor", "assemblies", "template_debug", "template_release")

EDITOR = ROOT / "bin" / "godot.windows.editor.x86_64.mono.console.exe"
VERSION = f"{version.major}.{version.minor}" + (f".{version.patch}" if version.patch else "")
TEMPLATES = Path(os.environ["APPDATA"]) / "Godot" / "export_templates" / f"{VERSION}.{version.status}.mono"


def run(*command, env=None, cwd=ROOT):
    print("+", " ".join(map(str, command)), flush=True)
    subprocess.run([str(c) for c in command], env=env, cwd=cwd, check=True)


def scons(jobs, env, *options):
    run(sys.executable, "-m", "SCons", *options, f"-j{jobs}", env=env)


def dotnet_env(toolchain):
    system = os.environ["SystemRoot"]
    dotnet = toolchain / "dotnet11"
    return {
        **os.environ,
        # Windows' own tar has to come before any other, both .NET installers use it.
        "PATH": os.pathsep.join([str(dotnet), rf"{system}\System32", os.environ["PATH"]]),
        "DOTNET_ROOT": str(dotnet),
        "DOTNET_CLI_HOME": str(toolchain / "dotnet-home"),
        "DOTNET_MULTILEVEL_LOOKUP": "0",
        "DOTNET_NOLOGO": "1",
    }


def emscripten_env(toolchain):
    emsdk = toolchain / "emsdk"
    return {
        **os.environ,
        "EM_CONFIG": str(emsdk / ".emscripten"),
        "PATH": os.pathsep.join([str(emsdk / "upstream" / "emscripten"), os.environ["PATH"]]),
    }


def emscripten_pack(toolchain, name):
    return (
        toolchain / "dotnet11" / "packs" / f"Microsoft.NET.Runtime.Emscripten.{DOTNET_EMSCRIPTEN}.{name}.win-x64"
        / DOTNET_RUNTIME / "tools"
    )  # fmt: skip


def install_toolchain(toolchain):
    toolchain.mkdir(parents=True, exist_ok=True)
    emsdk = toolchain / "emsdk"
    if not emsdk.exists():
        run("git", "clone", "https://github.com/emscripten-core/emsdk.git", emsdk)
    run(sys.executable, "emsdk.py", "install", EMSCRIPTEN, cwd=emsdk)
    run(sys.executable, "emsdk.py", "activate", EMSCRIPTEN, cwd=emsdk)

    dotnet = toolchain / "dotnet11"
    if not (dotnet / "sdk" / DOTNET_SDK).exists():
        script = toolchain / "dotnet-install.ps1"
        run("curl", "-sSL", "https://dot.net/v1/dotnet-install.ps1", "-o", script)
        run("powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script,
            "-Version", DOTNET_SDK, "-InstallDir", dotnet, "-NoPath",
            env=dotnet_env(toolchain))  # fmt: skip
    # wasm-experimental has the multithreaded runtime.
    run(dotnet / "dotnet.exe", "workload", "install", "wasm-tools", "wasm-experimental",
        env=dotnet_env(toolchain), cwd=dotnet)  # fmt: skip
    replace_emscripten(toolchain)


def replace_emscripten(toolchain):
    """Puts our Emscripten in the SDK's package, which it links games with, and in the layout dotnet/runtime builds with."""
    upstream = toolchain / "emsdk" / "upstream"
    pack = emscripten_pack(toolchain, "Sdk")
    config = (pack / "emscripten" / ".emscripten").read_bytes()
    path_script = (pack / "emsdk_env.cmd").read_text()
    for folder in ("bin", "emscripten", "lib"):
        shutil.rmtree(pack / folder)
    shutil.copytree(upstream, pack, dirs_exist_ok=True)
    (pack / "emscripten" / ".emscripten").write_bytes(config)
    shutil.copytree(upstream / "emscripten" / "cache", toolchain / "em-cache", dirs_exist_ok=True)

    build = toolchain / "emsdk-dotnet"
    shutil.copytree(upstream, build, dirs_exist_ok=True)
    shutil.copytree(emscripten_pack(toolchain, "Python"), build / "python", dirs_exist_ok=True)
    # Not the SDK's own Node.js, which comes without npm.
    shutil.copytree(next((toolchain / "emsdk" / "node").iterdir()), build / "node" / "bin", dirs_exist_ok=True)
    (build / "emscripten" / ".emscripten").write_text(EMSCRIPTEN_CONFIG)
    (build / "emsdk_env.cmd").write_text(EMSDK_ENV + path_script)


def build_runtime(toolchain, runtime):
    env = dotnet_env(toolchain)
    for name in ("DOTNET_ROOT", "DOTNET_CLI_HOME", "DOTNET_MULTILEVEL_LOOKUP"):
        del env[name]  # It brings its own SDK.
    env = {name: value for name, value in env.items() if name.upper() != "NODEFAULTCURRENTDIRECTORYINEXEPATH"}
    env["EMSDK_PATH"] = (toolchain / "emsdk-dotnet").as_posix() + "/"
    env["MSBUILDDISABLENODEREUSE"] = "1"
    # npm's global folder has to exist.
    env["APPDATA"] = str(toolchain / "runtime-appdata")
    (toolchain / "runtime-appdata" / "npm").mkdir(parents=True, exist_ok=True)
    # Emscripten prints a message on its first use, which the build would take for its version.
    run("cmd", "/c", "emsdk_env.cmd", "&&", "emcc", "--version", env=env, cwd=toolchain / "emsdk-dotnet")
    run("cmd", "/c", runtime / "build.cmd", "-os", "browser", "-c", "Release",
        "-subset", "mono.runtime+mono.corelib+libs.native+libs.sfx+mono.wasmruntime",
        "/p:WasmEnableThreads=true", "/p:RuntimeFlavor=Mono", "/p:MonoEnableAssertMessages=false",
        env=env, cwd=runtime)  # fmt: skip

    # Only the native and JavaScript files: the assemblies didn't change.
    built = runtime / "artifacts" / "bin"
    sources = (
        built / "microsoft.netcore.app.runtime.browser-wasm" / "Release" / "runtimes" / "browser-wasm" / "native",
        built / "mono" / "browser.wasm.Release",
    )
    pack = (
        toolchain / "dotnet11" / "packs" / "Microsoft.NETCore.App.Runtime.Mono.multithread.browser-wasm"
        / DOTNET_RUNTIME / "runtimes" / "browser-wasm" / "native"
    )  # fmt: skip
    replaced = 0
    for file in [path for path in pack.rglob("*") if path.is_file()]:
        name = file.relative_to(pack)
        source = next((folder / name for folder in sources if (folder / name).is_file()), None)
        if source is None:
            print(f"Kept .NET's own {name}")
        elif not filecmp.cmp(source, file, shallow=False):
            shutil.copyfile(source, file)
            replaced += 1
    print(f"Replaced {replaced} files in {pack}")

    # The ahead-of-time compiler, its output has to suit the newer Emscripten too.
    compiler = Path("mono-aot-cross.exe")
    packs = toolchain / "dotnet11" / "packs"
    shutil.copyfile(
        built / "mono" / "browser.wasm.Release" / "cross" / "browser-wasm" / compiler,
        packs / "Microsoft.NETCore.App.Runtime.AOT.win-x64.Cross.browser-wasm" / DOTNET_RUNTIME / "tools" / compiler,
    )


def build_template(toolchain, target, jobs):
    scons(jobs, emscripten_env(toolchain), "platform=web", f"target={target}", "module_mono_enabled=yes",
          "library_type=shared_library", "threads=yes", "proxy_to_pthread=yes", "lto=none",
          "disable_crash_handler=yes", "debug_symbols=no")  # fmt: skip
    TEMPLATES.mkdir(parents=True, exist_ok=True)
    name = target.replace("template_", "web_") + ".zip"
    shutil.copyfile(ROOT / "bin" / f"godot.web.{target}.wasm32.mono.zip", TEMPLATES / name)
    print(f"Installed {TEMPLATES / name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--toolchain", type=Path, default=ROOT.parent / "al-dente-web-toolchain-dlink")
    parser.add_argument("--runtime", type=Path, default=ROOT.parent / "dotnet-runtime-web")
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    parser.add_argument("--steps", nargs="+", choices=STEPS, default=STEPS)
    args = parser.parse_args()
    toolchain = args.toolchain.resolve()

    if "toolchain" in args.steps:
        install_toolchain(toolchain)
    if "runtime" in args.steps:
        build_runtime(toolchain, args.runtime.resolve())
    if "editor" in args.steps:
        scons(args.jobs, None, "platform=windows", "target=editor", "module_mono_enabled=yes", "d3d12=no",
              "accesskit=no", "angle=no", "winrt=no", "debug_symbols=no")  # fmt: skip
    if "assemblies" in args.steps:
        env = dotnet_env(toolchain)
        run(EDITOR, "--headless", "--generate-mono-glue", "modules/mono/glue", env=env)
        run(sys.executable, "modules/mono/build_scripts/build_assemblies.py", "--godot-output-dir=bin",
            "--godot-platform=windows", env=env)  # fmt: skip
        # A rebuild has the same version, so NuGet would keep using the previous packages. Each .NET SDK has its own.
        for package in toolchain.glob("dotnet*-home/.nuget/packages/godot*/*"):
            if package.name.startswith(f"{version.major}.{version.minor}."):
                shutil.rmtree(package)
    for target in ("template_debug", "template_release"):
        if target in args.steps:
            build_template(toolchain, target, args.jobs)


if __name__ == "__main__":
    main()
