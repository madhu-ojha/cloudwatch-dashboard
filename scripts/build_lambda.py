"""Build build/lambda.zip with wheels that match the Lambda runtime.

Works on Linux, macOS and Windows without Docker because pip downloads prebuilt Linux
wheels. Example: python scripts/build_lambda.py --architecture arm64 --python-version 3.13
"""

import argparse
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.config import ConfigError, load_settings  # noqa: E402
from src.widget_loader import load_widgets  # noqa: E402

MACHINES = {"arm64": "aarch64", "x86_64": "x86_64"}
MAX_ZIPPED = 50 * 1024**2  # direct upload limit
MAX_UNZIPPED = 250 * 1024**2
IGNORED = shutil.ignore_patterns("__pycache__", "*.pyc")


def install_dependencies(target: Path, python_version: str, machine: str) -> None:
    subprocess.run(  # noqa: S603 - fixed command, no shell
        [
            sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
            "--requirement", str(ROOT / "requirements.txt"),
            "--target", str(target),
            "--implementation", "cp",
            "--python-version", python_version,
            "--platform", f"manylinux_2_28_{machine}",
            "--platform", f"manylinux2014_{machine}",
            "--only-binary=:all:",
        ],
        check=True,
    )  # fmt: skip


def copy_application(target: Path, source_dir: Path, config: Path | None) -> None:
    shutil.copytree(ROOT / "src", target / "src", ignore=IGNORED)
    shutil.copy(ROOT / "lambda_function.py", target)
    shutil.copytree(source_dir, target / "Source", ignore=IGNORED)
    if config:
        (target / "config").mkdir()
        shutil.copy(config, target / "config" / "config.yaml")


def write_zip(source: Path, destination: Path) -> int:
    """Zip in a fixed order with fixed dates, so unchanged input gives an unchanged file."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    unzipped = 0
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(p for p in source.rglob("*") if p.is_file()):
            if "__pycache__" in path.parts or path.parts[-2] == "bin":
                continue
            entry = zipfile.ZipInfo(path.relative_to(source).as_posix(), (1980, 1, 1, 0, 0, 0))
            entry.external_attr = 0o644 << 16  # Lambda needs world-readable files.
            entry.compress_type = zipfile.ZIP_DEFLATED
            content = path.read_bytes()
            unzipped += len(content)
            archive.writestr(entry, content)
    return unzipped


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--architecture", choices=MACHINES, default="arm64")
    parser.add_argument("--python-version", default="3.13", metavar="X.Y")
    parser.add_argument("--source-dir", type=Path, default=ROOT / "Source")
    parser.add_argument("--config", type=Path, help="default: config/config.yaml if it exists")
    parser.add_argument("--output", type=Path, default=ROOT / "build" / "lambda.zip")
    args = parser.parse_args()

    default_config = ROOT / "config" / "config.yaml"
    config = args.config or (default_config if default_config.is_file() else None)
    try:
        if config:
            load_settings(config, env={})
        widgets, invalid = load_widgets(args.source_dir)
    except ConfigError as error:
        parser.error(str(error))
    if invalid:
        parser.error("invalid widget files; run 'python main.py --validate' for details")
    ready = sum(1 for widget in widgets if not widget.placeholders)
    if not ready:
        print("WARNING: every widget still has a placeholder, so the function will fail.")

    with tempfile.TemporaryDirectory() as directory:
        target = Path(directory)
        install_dependencies(target, args.python_version, MACHINES[args.architecture])
        copy_application(target, args.source_dir, config)
        unzipped = write_zip(target, args.output)

    zipped = args.output.stat().st_size
    print(f"{args.output}: {zipped / 1024**2:.1f} MB zipped, {unzipped / 1024**2:.1f} MB unzipped")
    print(f"Python {args.python_version}, {args.architecture}, {ready} of {len(widgets)} widgets")
    print(f"Configuration file: {config or 'none (built-in defaults and environment variables)'}")
    if zipped > MAX_ZIPPED or unzipped > MAX_UNZIPPED:
        print("ERROR: the package exceeds the Lambda limits (50 MB zipped, 250 MB unzipped).")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
