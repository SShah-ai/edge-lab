"""Command-line entry point: `edgelab COMMAND [options]`."""

import argparse
from collections.abc import Sequence
from importlib.metadata import version as package_version

from edgelab import sim
from edgelab.allocator import placement
from edgelab.allocator import runtime as allocator_runtime
from edgelab.cloud import historian
from edgelab.cloud import meter as mqtt_meter
from edgelab.detector import runner as detector_runner
from edgelab.detector import vibration_runner
from edgelab.plant import grid_server
from edgelab.plant import server as plant_server
from edgelab.plant import vibration_device
from edgelab.vplc import runner as vplc_runner


def cmd_version(args: argparse.Namespace) -> int:
    """Print the installed package version."""
    print(f"edgelab {package_version('edgelab')}")
    return 0


def register_version(subparsers) -> None:
    parser = subparsers.add_parser("version", help="Show the installed edgelab version")
    parser.set_defaults(func=cmd_version)


def register_commands(subparsers) -> None:
    """Add every subcommand to the parser.

    Pattern: each feature module defines register(subparsers), which adds its own
    subcommand and options and sets func= to its handler. Feature modules keep heavy
    imports (numpy, paho-mqtt, kubernetes) inside the handler, so registering them
    here stays cheap and `edgelab --help` works without every library installed.
    """
    register_version(subparsers)
    sim.register(subparsers)
    plant_server.register(subparsers)
    grid_server.register(subparsers)
    vibration_device.register(subparsers)
    vplc_runner.register(subparsers)
    detector_runner.register(subparsers)
    vibration_runner.register(subparsers)
    historian.register(subparsers)
    mqtt_meter.register(subparsers)
    placement.register(subparsers)
    allocator_runtime.register(subparsers)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="edgelab",
        description="Edge and cloud testbed for the facility edge of a liquid-cooled AI data hall.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    register_commands(subparsers)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)
