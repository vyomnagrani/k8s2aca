"""Offline-first customer entry point."""

import argparse
import re
import sys
from pathlib import Path

from . import __version__
from .engine import convert
from .inputs import InputError, parse, read_manifests, read_options, render_chart
from .output import write_bundle


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        description="Assess Kubernetes or Helm workloads and generate reviewable ACA YAML and Bicep.")
    root.add_argument("--version", action="version", version=__version__)
    commands = root.add_subparsers(dest="command", required=True)
    for command in ("assess", "convert"):
        sub = commands.add_parser(command)
        source = sub.add_mutually_exclusive_group(required=True)
        source.add_argument("--manifests", type=Path, help="YAML/JSON file or directory of rendered manifests")
        source.add_argument("--chart", help="Local chart directory/archive or explicit Helm/OCI chart reference")
        sub.add_argument("--chart-version", help="Pinned version for a remote Helm/OCI chart reference")
        sub.add_argument("-f", "--values", action="append", default=[], help="Helm values file (repeatable)")
        sub.add_argument("--set-string", action="append", default=[], help="Helm string override (repeatable)")
        sub.add_argument("--release", default="migration", help="Helm release name")
        sub.add_argument("--namespace", default="default", help="Namespace for Helm and resources without one")
        sub.add_argument("--kube-version", help="Kubernetes version used by Helm capabilities")
        sub.add_argument("--api-version", action="append", default=[], help="Extra Helm API capability (repeatable)")
        sub.add_argument("--options", type=Path, help="JSON service transport decisions")
        sub.add_argument("-o", "--output", required=True, type=Path, help="New directory for the assessment/bundle")
        sub.add_argument("--strict", action="store_true", help="Return exit code 2 for warnings as well as blockers")
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.output.exists():
            raise InputError("Output already exists; choose a new directory.")
        if not re_valid_namespace(args.namespace):
            raise InputError("--namespace must be a Kubernetes DNS label (1-63 lowercase letters/digits/hyphens).")
        if args.chart:
            if args.chart.startswith("-") or args.release.startswith("-"):
                raise InputError("Chart and release names cannot begin with '-'.")
            rendered = render_chart(args.chart, args.values, args.set_string, args.release,
                                    args.namespace, args.kube_version, args.api_version, args.chart_version)
            resources = parse(rendered, args.namespace)
        else:
            if (args.values or args.set_string or args.kube_version or args.api_version
                    or args.chart_version or args.release != "migration"):
                raise InputError("Helm options require --chart.")
            resources = read_manifests(args.manifests, args.namespace)
        result = convert(resources, read_options(args.options))
        write_bundle(args.output, result, assess_only=args.command == "assess")
    except InputError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except (OSError, UnicodeError) as exc:
        print(f"Error: Cannot read input or write output ({type(exc).__name__}). Check paths and permissions.",
              file=sys.stderr)
        return 1
    summary = result.report()["summary"]
    print(f"{len(result.workloads)} workload(s), {summary['blocker']} blocker(s), "
          f"{summary['warning']} warning(s). Assessment: {args.output / 'assessment.md'}")
    if result.blocked:
        print("BLOCKED: generated artifacts, if requested, are under draft/. Resolve blockers before deployment.")
    else:
        print("Review required. No cloud changes were made.")
    return 2 if result.blocked or (args.strict and summary["warning"]) else 0


def re_valid_namespace(value: str) -> bool:
    return len(value) <= 63 and re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", value) is not None
