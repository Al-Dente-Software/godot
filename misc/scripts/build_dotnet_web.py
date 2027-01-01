#!/usr/bin/env python3
"""Build everything a C# project needs to export for the web with this fork (Windows host).

Sets up its own Emscripten and .NET SDK in the toolchain folder, so nothing installed on the system changes,
then builds the .NET editor, the C# packages and the web export templates, and installs the templates.

    python misc/scripts/build_dotnet_web.py [--toolchain ../al-dente-web-toolchain] [--jobs 16] [--steps ...]

Emscripten has to be the version the .NET SDK's own wasm-tools workload uses, because .NET links the engine
into the final binary. Change EMSCRIPTEN and DOTNET_SDK together.
"""

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
import version  # noqa: E402

EMSCRIPTEN = "6.0.2"
DOTNET_SDK = "11.0.101"
STEPS = ("toolchain", "editor", "assemblies", "template_debug", "template_release")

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
        # Windows' own tar has to come before any other, the workload installer uses it.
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
            "-Version", DOTNET_SDK, "-InstallDir", dotnet, "-NoPath")  # fmt: skip
    # wasm-experimental has the multithreaded runtime.
    run(dotnet / "dotnet.exe", "workload", "install", "wasm-tools", "wasm-experimental",
        env=dotnet_env(toolchain), cwd=dotnet)  # fmt: skip


def build_template(toolchain, target, jobs):
    scons(jobs, emscripten_env(toolchain), "platform=web", f"target={target}", "module_mono_enabled=yes",
          "library_type=static_library", "threads=yes", "proxy_to_pthread=yes", "lto=none",
          "disable_crash_handler=yes", "debug_symbols=no")  # fmt: skip
    TEMPLATES.mkdir(parents=True, exist_ok=True)
    name = target.replace("template_", "web_") + ".zip"
    shutil.copyfile(ROOT / "bin" / f"godot.web.{target}.wasm32.mono.zip", TEMPLATES / name)
    print(f"Installed {TEMPLATES / name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--toolchain", type=Path, default=ROOT.parent / "al-dente-web-toolchain")
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    parser.add_argument("--steps", nargs="+", choices=STEPS, default=STEPS)
    args = parser.parse_args()
    toolchain = args.toolchain.resolve()

    if "toolchain" in args.steps:
        install_toolchain(toolchain)
    if "editor" in args.steps:
        scons(args.jobs, None, "platform=windows", "target=editor", "module_mono_enabled=yes", "d3d12=no",
              "accesskit=no", "angle=no", "winrt=no", "debug_symbols=no")  # fmt: skip
    if "assemblies" in args.steps:
        env = dotnet_env(toolchain)
        run(EDITOR, "--headless", "--generate-mono-glue", "modules/mono/glue", env=env)
        run(sys.executable, "modules/mono/build_scripts/build_assemblies.py", "--godot-output-dir=bin",
            "--godot-platform=windows", env=env)  # fmt: skip
    for target in ("template_debug", "template_release"):
        if target in args.steps:
            build_template(toolchain, target, args.jobs)


if __name__ == "__main__":
    main()
