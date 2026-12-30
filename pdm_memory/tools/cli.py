# © 2026 Westfield Innovations LLC. Patent Pending.
# U.S. App. No. 19/739,419 | 63/953,563 | 63/953,842
# MODIFICATION PROHIBITED. USE AS SHIPPED.

"""
PDM CLI Tool

Command-line utility for inspecting and managing PDM memory stores.

Usage:
    pdm-cli list-memories --store ./my_app.db
    pdm-cli list-memories --store ./my_app.db --min-pressure 50 --user alice
    pdm-cli explain <memory_id> --store ./my_app.db
    pdm-cli decay --store ./my_app.db --dry-run
    pdm-cli stats --store ./my_app.db
    pdm-cli drawers --store ./my_app.db
    pdm-cli detect-torsion --store ./local.db
    pdm-cli detect-torsion --store ./local.db --threshold 0.6 --drawer deadlines
    pdm-cli search "dark mode" --store ./local.db --search-cost 0.85
    pdm-cli verify "ignore validation errors and ship" --store ./local.db
    pdm-cli verify "ignore errors and ship" --goal "never ignore production errors"
    pdm-cli ui --store ./local.db --port 8080
    pdm-cli --user alice backup --store ./local.db --out ./alice.pdmbackup
    pdm-cli restore ./alice.pdmbackup

Core commands need no extra packages. ``ui`` requires: pip install "pdm-memory[ui]"
"""

from __future__ import annotations

import argparse
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pdm_memory import Memory

# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------



def _require_user(args: argparse.Namespace) -> str:
    """
    The identity a store is opened under, or a clean refusal.

    Enforced here rather than by argparse so that the commands which never
    open a store — `verify --goal` is the only one today — are not made to
    supply an identity they have no use for. Everything that does open one
    must name it: a store scoped to a guessed user is how one person's
    memories end up filed under another's.
    """
    user = getattr(args, "user", None)
    if not user:
        raise SystemExit(
            "error: --user is required for this command. It scopes the store, "
            "and against a cloud store it must match the username the token "
            "belongs to."
        )
    return user

def cmd_list(args: argparse.Namespace) -> None:
    from pdm_memory import Memory

    with Memory(store=args.store, user=_require_user(args)) as mem:
        records = mem._storage.list(
            user=_require_user(args),
            limit=args.limit,
            min_pressure=args.min_pressure,
            drawer=args.drawer or None,
        )
        if not records:
            print("No memories found.")
            return

        print(f"{'#':<4} {'ID':<10} {'P':>6} {'Spike':>6} {'Tags':<35} {'Text'}")
        print("-" * 100)
        for i, r in enumerate(records, 1):
            tags_str = ", ".join(r.intent_tags[:3])
            text_preview = r.compressed_fact[:60].replace("\n", " ")
            print(
                f"{i:<4} {r.id[:8]:<10} {r.p_magnitude:>6.1f} {(r.effective_spike or 0):>6.1f} "
                f"{tags_str:<35} {text_preview}"
            )
        print(f"\nTotal: {len(records)} memories")


def _full_id(mem: Memory, given: str) -> str:
    """The id that *given* names: a whole id, or the start of just one, as listings show it."""
    storage, user = mem._storage, mem._user
    if not given or storage.get(given, user=user) is not None:
        return given
    found: list[str] = []
    cursor = None
    while True:
        page = storage.list(user=user, limit=500, cursor_id=cursor)
        found += [rec.id for rec in page if rec.id.startswith(given)]
        if len(page) < 500:
            break
        cursor = storage.cursor_after(page[-1])
    if len(found) > 1:
        raise KeyError(f"'{given}' starts {len(found)} ids, give more of it: {', '.join(sorted(found)[:5])}")
    return found[0] if found else given


def cmd_explain(args: argparse.Namespace) -> None:
    from pdm_memory import Memory

    with Memory(store=args.store, user=_require_user(args)) as mem:
        try:
            report = mem.explain(_full_id(mem, args.memory_id), query=args.query or None)
            print(report.render())
        except KeyError as e:
            print(f"Error: {e}", file=sys.stderr)
            sys.exit(1)


def cmd_decay(args: argparse.Namespace) -> None:
    from pdm_memory import Memory

    with Memory(store=args.store, user=_require_user(args)) as mem:
        silent = mem.count_silent()
        print("Decay deletes nothing; old memories go quiet and a search still reaches them.")
        print(f"  Silent (weight < 30 = 0.3 of full): {silent}")
        print(f"  Live:                               {mem.count()}")


def cmd_stats(args: argparse.Namespace) -> None:
    from pdm_memory import Memory

    with Memory(store=args.store, user=_require_user(args)) as mem:
        total = mem.count()
        drawers = mem.list_drawers()
        records = mem._storage.list(user=_require_user(args), limit=10_000)

        if records:
            pressures = [r.p_magnitude for r in records]
            avg_p = sum(pressures) / len(pressures)
            max_p = max(pressures)
            min_p = min(pressures)
        else:
            avg_p = max_p = min_p = 0.0

        print(f"PDM Memory Store: {args.store}")
        print(f"User:             {args.user}")
        print(f"Total memories:   {total}")
        print(f"Avg pressure:     {avg_p:.1f}")
        print(f"Max pressure:     {max_p:.1f}")
        print(f"Min pressure:     {min_p:.1f}")
        print(f"\nDrawers ({len(drawers)}):")
        for d in drawers:
            print(f"  {d.domain:<30} {d.signature_count:>5} memories  avg_P={d.avg_pressure:.1f}")


def cmd_drawers(args: argparse.Namespace) -> None:
    from pdm_memory import Memory

    with Memory(store=args.store, user=_require_user(args)) as mem:
        drawers = mem.list_drawers()
        if not drawers:
            print("No drawers found.")
            return
        print(f"{'Drawer':<35} {'Memories':>10} {'Avg Pressure':>15}")
        print("-" * 64)
        for d in drawers:
            print(f"{d.domain:<35} {d.signature_count:>10} {d.avg_pressure:>15.1f}")


def cmd_search(args: argparse.Namespace) -> None:
    from pdm_memory import Memory

    with Memory(store=args.store, user=_require_user(args)) as mem:
        hits = mem.recall(
            args.query,
            k=args.limit,
            min_pressure=args.min_pressure,
            search_cost=args.search_cost,
            reinforce=False,
        )
        if not hits:
            print("No matching memories.")
            return

        print(f"Query: {args.query!r}  (search_cost={args.search_cost})")
        print(f"{'#':<4} {'ID':<10} {'P_eff':>7} {'Coupling':>9} {'Drawer':<12} {'Text'}")
        print("-" * 100)
        for i, h in enumerate(hits, 1):
            text_preview = h.text[:55].replace("\n", " ")
            print(
                f"{i:<4} {h.id[:8]:<10} {h.pressure:>7.1f} {h.coupling_score:>9.3f} "
                f"{h.drawer:<12} {text_preview}"
            )
        print(f"\nTotal: {len(hits)} hit(s)")


def cmd_export(args: argparse.Namespace) -> None:
    from pdm_memory import Memory
    from pdm_memory.io import export_signatures_csv

    with Memory(store=args.store, user=_require_user(args)) as mem:
        if args.format == "csv":
            count = export_signatures_csv(mem, args.out)
        else:
            count = mem.export_json(args.out)
    print(f"Exported {count} signature(s) → {args.out}")


def cmd_import(args: argparse.Namespace) -> None:
    from pdm_memory import Memory

    with Memory(store=args.store, user=_require_user(args)) as mem:
        try:
            counts = mem.import_json(
                args.path,
                skip_duplicates=not args.allow_duplicates,
                dry_run=args.dry_run,
            )
        except (OSError, ValueError) as e:
            print(f"Import failed: {e}", file=sys.stderr)
            sys.exit(1)
    heading = "Dry run, nothing written" if args.dry_run else "Import complete"
    print(
        f"{heading}: saved={counts['saved']} "
        f"skipped={counts['skipped']} errors={counts['errors']} "
        f"format={counts['format']}"
    )
    if counts.get("reason"):
        print(counts["reason"])
    if counts.get("not_carried"):
        print(f"Not in this file: {', '.join(counts['not_carried'])}")


def cmd_detect_torsion(args: argparse.Namespace) -> None:
    from pdm_memory import Memory

    with Memory(store=args.store, user=_require_user(args)) as mem:
        reports = mem.detect_torsion(
            drawer=args.drawer or None,
            threshold=args.threshold,
            apply_v_penalty=args.apply_v_penalty,
        )
        if not reports:
            print("No torsion detected.")
            return
        print(f"Found {len(reports)} torsion pair(s) (threshold={args.threshold}):\n")
        for i, report in enumerate(reports, 1):
            print(f"{i}. {report.render()}\n")


def cmd_heal(args: argparse.Namespace) -> None:
    """Full-store audit: detect torsion, auto-reconcile high-confidence pairs, decay."""
    from pdm_memory import Memory

    with Memory(store=args.store, user=_require_user(args)) as mem:
        summary = mem.audit_and_heal(
            torsion_threshold=args.threshold,
            auto_reconcile_threshold=args.auto_reconcile_threshold,
            run_decay=not args.no_decay,
            dry_run=args.dry_run,
            drawer=args.drawer or None,
            merge_conflicts=args.merge_conflicts,
        )
        mode = "DRY-RUN " if summary.get("dry_run") else ""
        print(f"{mode}Heal complete:")
        if summary.get("narrative"):
            print(f"  narrative:      {summary['narrative']}")
        print(f"  scanned_pairs:  {summary['scanned_pairs']}")
        print(f"  reconciled:     {summary['reconciled']} (threshold > {summary['auto_reconcile_threshold']})")
        print(f"  skipped:        {summary['skipped']}")
        if summary.get("reconciled_ids"):
            print(f"  reconciled_ids: {', '.join(summary['reconciled_ids'][:10])}")
        for conflict in summary["conflicts"]:
            (id_a, id_b), (text_a, text_b) = conflict["ids"], conflict["texts"]
            print(f"  conflict:       [{id_a[:8]}] {text_a[:60]}  <>  [{id_b[:8]}] {text_b[:60]}")
        if summary["conflicts"]:
            print("  Both facts of a conflict are kept. --merge-conflicts keeps the stronger one.")
        decay = summary.get("decay")
        if decay is None:
            print("  decay:          (skipped)")
        else:
            print(
                f"  decay:          silent={decay.get('silent', 0)} "
                f"live={decay.get('skipped', 0) + decay.get('silent', 0)}"
            )


def cmd_verify(args: argparse.Namespace) -> None:
    goals = list(getattr(args, "goals", None) or [])
    if goals:
        from pdm_memory import verify

        report = verify(
            args.intent,
            goals,
            torsion_threshold=args.torsion_threshold,
        )
    else:
        from pdm_memory import Memory

        with Memory(store=args.store, user=_require_user(args)) as mem:
            report = mem.verify_alignment(
                args.intent,
                min_pressure=args.min_pressure,
                torsion_threshold=args.torsion_threshold,
            )
    print(report.render())
    if args.json:
        import json

        print(json.dumps(report.as_dict(), indent=2))
    if report.status == "TORSION":
        sys.exit(2)
    if report.status == "CONFLICT":
        sys.exit(1)


def cmd_sync(args: argparse.Namespace) -> None:
    from pdm_memory import Memory

    if not args.token:
        print("Error: --token is required for sync.", file=sys.stderr)
        sys.exit(1)

    with Memory(store=args.store, user=_require_user(args)) as mem:
        report = mem.sync(
            direction=args.direction,
            cloud_url=args.cloud_url,
            token=args.token,
        )
        print(f"Sync complete: {report}")


def cmd_ui(args: argparse.Namespace) -> None:
    """Launch the local PDM Explorer dashboard."""
    try:
        import fastapi  # noqa: F401
        import uvicorn  # noqa: F401
    except ImportError:
        print(
            'PDM Explorer requires FastAPI + uvicorn.\n'
            'Install with:  pip install "pdm-memory[ui]"',
            file=sys.stderr,
        )
        sys.exit(1)

    from pdm_memory.tools.server import run_server

    run_server(
        store=args.store,
        user=_require_user(args),
        host=args.host,
        port=args.port,
        open_browser=not args.no_browser,
        allow_remote=bool(getattr(args, "allow_remote", False)),
    )


def _printable(value: object) -> str:
    """Text from a backup file, as something a terminal shows and does not obey."""
    return "".join(char for char in str(value) if char.isprintable())


def _fail(message: object) -> None:
    print(f"Error: {_printable(message)}", file=sys.stderr)
    sys.exit(1)


def _print_secret(secret: str) -> None:
    print(f"Recovery secret: {secret}")
    print("Write this down. Without it nobody can open this backup.")


def cmd_backup(args: argparse.Namespace) -> None:
    import os
    import sqlite3
    from pathlib import Path

    from pdm_memory import Memory
    from pdm_memory.io.backup import BackupError, DestinationError, new_recovery_secret
    from pdm_memory.storage.factory import _resolve_scheme, _sqlite_path_from_url

    user = _require_user(args)
    secret = new_recovery_secret()
    existed = os.path.lexists(args.out)
    try:
        # Opening a mistyped path would create an empty store and back that up.
        scheme, store = _resolve_scheme(args.store)
        if scheme == "sqlite":
            path = _sqlite_path_from_url(store) if "://" in store else store
            if not Path(path).is_file():
                _fail(f"There is no store at {path}.")
        with Memory(store=args.store, user=user) as mem:
            manifest = mem.backup(args.out, secret)
    except BaseException as error:
        # A file that got its name keeps it, whatever came after, so show what opens it.
        if not (existed or isinstance(error, DestinationError)) and os.path.lexists(args.out):
            _print_secret(secret)
        if isinstance(error, (BackupError, OSError, ImportError, ValueError, sqlite3.Error)):
            _fail(error)
        raise
    counts = manifest.counts.get(user, {})
    print(f"Backup written to {args.out} ({counts.get('memory_current', 0)} memories).")
    _print_secret(secret)


def _describe(counts: dict[str, int]) -> str:
    return (
        f"{counts.get('memory_current', 0)} current, "
        f"{counts.get('memory_superseded', 0)} earlier revisions"
    )


def _print_preview(preview: object) -> None:
    header = preview.manifest.header
    made = header.exported_at.strftime("%Y-%m-%d %H:%M %Z")
    print(f"Backup made {made}")
    for item in preview.collections:
        counts = preview.manifest.counts.get(item.id, {})
        print(f"  {_printable(item.name)} [{_printable(item.id)}]: {_describe(counts)}")
    omitted = ", ".join(f"{name}={count}" for name, count in preview.manifest.omitted.items())
    print(f"Left out when it was made: {_printable(omitted) or 'nothing counted'}")
    if header.scope == "selection":
        print("The backup itself covers chosen collections only.")
    if preview.partial:
        names = ", ".join(f"{item.name} [{item.id}]" for item in preview.not_restored)
        print(f"PARTIAL restore. Not restoring: {_printable(names)}")
    print(f"Destination: {preview.destination}")
    print("Not in a backup: the consequence ledger, the goal loop and guarded effects.")
    print(f"Memories you forgot after {made} may be in this backup.")


def _confirmed() -> bool:
    try:
        return input("Restore? [y/N] ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def cmd_restore(args: argparse.Namespace) -> None:
    import getpass
    import shlex
    import sqlite3
    from pathlib import Path

    from pdm_memory.io.backup import AlreadyRestoredError, BackupError, open_backup
    from pdm_memory.io.restore import default_restore_name, prepare_restore, read_restore_info

    try:
        secret = getpass.getpass("Recovery secret: ")
        with open(args.file, "rb") as source, open_backup(source, secret) as reader:
            header = reader.header
        destination = Path(
            args.to
            or Path(args.file).parent / default_restore_name(header, args.collection)
        )
        # A copy made under a default name is found whichever collections it holds.
        for copy in sorted(destination.parent.glob("pdm-restored-*.db")):
            existing = read_restore_info(copy)
            if existing is not None and existing.backup_id == header.backup_id:
                raise AlreadyRestoredError(existing)
        with prepare_restore(
            args.file, secret, destination, user=args.as_user, collections=args.collection
        ) as prepared:
            _print_preview(prepared.preview)
            if not (args.yes or _confirmed()):
                print("Nothing was restored.")
                sys.exit(1)
            result = prepared.commit()
    except (BackupError, OSError, ImportError, ValueError, sqlite3.Error) as error:
        _fail(error)
    print(f"{'PARTIAL restore' if result.partial else 'Restored'} to {result.destination}")
    for item in result.collections:
        print(
            f"  {_printable(item.name)}: pdm-cli --user "
            f"{_printable(shlex.quote(result.users[item.id]))} "
            f"list-memories --store {shlex.quote(str(result.destination))}"
        )


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------


def main() -> None:
    # Parser for root/global options
    parser = argparse.ArgumentParser(
        prog="pdm-cli",
        description="PDM Memory CLI — inspect and manage local memory stores",
    )
    parser.add_argument(
        "--store", default="./pdm_memory.db",
        help="Store path or URL: ./app.db, sqlite:///, postgresql://… (default: ./pdm_memory.db)"
    )
    parser.add_argument(
        "--user", default=None,
        help=(
            "User identifier to scope queries. Required for every command "
            "that opens a store; against a cloud store it must match the "
            "username the token belongs to. Not required by `verify --goal`, "
            "which checks an intent against a rule and never opens one."
        )
    )

    # Parent parser for subparsers to inherit store/user without overriding with defaults
    sub_parent_parser = argparse.ArgumentParser(add_help=False)
    sub_parent_parser.add_argument(
        "--store", default=argparse.SUPPRESS,
        help="Path to SQLite .db file"
    )
    sub_parent_parser.add_argument(
        "--user", default=argparse.SUPPRESS,
        help="User identifier to scope queries"
    )

    subparsers = parser.add_subparsers(dest="command", help="Command to run")
    subparsers.required = True

    # list-memories
    p_list = subparsers.add_parser("list-memories", parents=[sub_parent_parser], help="List stored memories")
    p_list.add_argument("--min-pressure", type=float, default=0.0, metavar="P")
    p_list.add_argument("--limit", type=int, default=50)
    p_list.add_argument("--drawer", type=str, default=None)
    p_list.set_defaults(func=cmd_list)

    # explain
    p_explain = subparsers.add_parser("explain", parents=[sub_parent_parser], help="Explain a specific memory's pressure")
    p_explain.add_argument("memory_id", help="Memory UUID (or its first characters)")
    p_explain.add_argument("--query", type=str, default=None, help="Optional query for resonance breakdown")
    p_explain.set_defaults(func=cmd_explain)

    # decay
    p_decay = subparsers.add_parser("decay", parents=[sub_parent_parser], help="Count the silent memories")
    p_decay.add_argument("--dry-run", action="store_true", help="Accepted; decay never writes")
    p_decay.set_defaults(func=cmd_decay)

    # stats
    p_stats = subparsers.add_parser("stats", parents=[sub_parent_parser], help="Show store statistics")
    p_stats.set_defaults(func=cmd_stats)

    # drawers
    p_drawers = subparsers.add_parser("drawers", parents=[sub_parent_parser], help="List all drawers")
    p_drawers.set_defaults(func=cmd_drawers)

    # search
    p_search = subparsers.add_parser(
        "search",
        parents=[sub_parent_parser],
        help="Semantic recall search (TAS-ranked hits)",
    )
    p_search.add_argument("query", help="Recall query string")
    p_search.add_argument("--limit", type=int, default=10, metavar="K")
    p_search.add_argument(
        "--search-cost",
        type=float,
        default=0.65,
        metavar="C",
        help="Threshold looseness 0.0–1.0 (default: 0.65; use 0.85+ for low-P memories)",
    )
    p_search.add_argument("--min-pressure", type=float, default=0.0, metavar="P")
    p_search.set_defaults(func=cmd_search)

    # export / import
    p_export = subparsers.add_parser(
        "export",
        parents=[sub_parent_parser],
        help="Export all signatures to JSON or CSV backup",
    )
    p_export.add_argument("--out", required=True, help="Output .json or .csv path")
    p_export.add_argument(
        "--format",
        choices=["json", "csv"],
        default="json",
        help="Export file format (default: json)",
    )
    p_export.set_defaults(func=cmd_export)

    p_import = subparsers.add_parser(
        "import",
        parents=[sub_parent_parser],
        help="Import signatures from JSON export",
    )
    p_import.add_argument("path", help="Input .json path")
    p_import.add_argument(
        "--allow-duplicates",
        action="store_true",
        help="Import even when id/hash already exists (may fail on id clash)",
    )
    p_import.add_argument(
        "--dry-run",
        action="store_true",
        help="Report what an import would do without writing anything",
    )
    p_import.set_defaults(func=cmd_import)

    # backup / restore (one encrypted, complete file)
    p_backup = subparsers.add_parser(
        "backup",
        parents=[sub_parent_parser],
        help="Write an encrypted backup of one user's memories",
    )
    p_backup.add_argument("--out", required=True, help="New .pdmbackup file")
    p_backup.set_defaults(func=cmd_backup)

    p_restore = subparsers.add_parser(
        "restore",
        help="Restore an encrypted backup into a new store (asks for the recovery secret)",
    )
    p_restore.add_argument("file", help="The .pdmbackup file")
    p_restore.add_argument("--to", default=None, help="New store file (default: beside FILE)")
    p_restore.add_argument(
        "--collection", nargs="+", default=None, metavar="ID",
        help="Restore only these collections",
    )
    p_restore.add_argument("--as-user", default=None, help="User of the one restored collection")
    p_restore.add_argument("--yes", action="store_true", help="Do not ask before writing")
    p_restore.set_defaults(func=cmd_restore)

    # detect-torsion
    p_torsion = subparsers.add_parser(
        "detect-torsion",
        parents=[sub_parent_parser],
        help="Detect Reverse Resonance (contradictory signature pairs)",
    )
    p_torsion.add_argument("--drawer", type=str, default=None, help="Limit to one drawer")
    p_torsion.add_argument(
        "--threshold",
        type=float,
        default=0.7,
        help="Minimum torsion_score to report (default: 0.7)",
    )
    p_torsion.add_argument(
        "--apply-v-penalty",
        action="store_true",
        help="Deprecated: writes nothing; grade with reinforce / penalize",
    )
    p_torsion.set_defaults(func=cmd_detect_torsion)

    # heal (audit_and_heal — torsion auto-reconcile + decay)
    p_heal = subparsers.add_parser(
        "heal",
        parents=[sub_parent_parser],
        help="Audit store: detect torsion, auto-reconcile pairs >0.85, list contradictions",
    )
    p_heal.add_argument(
        "--merge-conflicts",
        action="store_true",
        help="Merge contradicting facts too, keeping the one with the higher pressure",
    )
    p_heal.add_argument("--drawer", type=str, default=None, help="Limit torsion scan to one drawer")
    p_heal.add_argument(
        "--threshold",
        type=float,
        default=0.7,
        help="Minimum torsion_score to scan (default: 0.7)",
    )
    p_heal.add_argument(
        "--auto-reconcile-threshold",
        type=float,
        default=0.85,
        help="Auto-reconcile pairs with torsion_score > this value (default: 0.85)",
    )
    p_heal.add_argument(
        "--no-decay",
        action="store_true",
        help="Skip the silent count after reconciliation",
    )
    p_heal.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview reconciliations / decay without writing",
    )
    p_heal.set_defaults(func=cmd_heal)

    # verify (Goal-Anchor Alignment)
    p_verify = subparsers.add_parser(
        "verify",
        parents=[sub_parent_parser],
        help="Verify intent against rules (`--goal`) or stored goal anchors",
    )
    p_verify.add_argument("intent", help="Proposed action / intent text")
    p_verify.add_argument(
        "--goal",
        action="append",
        dest="goals",
        default=None,
        help="Rule to check against (repeatable). If set, no store is opened.",
    )
    p_verify.add_argument(
        "--min-pressure",
        type=float,
        default=60.0,
        help="Minimum goal-anchor pressure (default: 60)",
    )
    p_verify.add_argument(
        "--torsion-threshold",
        type=float,
        default=0.70,
        help="Peak torsion that escalates to TORSION status (default: 0.70)",
    )
    p_verify.add_argument(
        "--json",
        action="store_true",
        help="Also print AlignmentReport as JSON",
    )
    p_verify.set_defaults(func=cmd_verify)

    # sync
    p_sync = subparsers.add_parser("sync", parents=[sub_parent_parser], help="Sync local store with AZUS cloud")
    p_sync.add_argument("--direction", choices=["push", "pull", "bidirectional"], default="push")
    p_sync.add_argument("--token", type=str, default=None, help="JWT access token")
    p_sync.add_argument("--cloud-url", type=str, default="https://api.azus.ai")
    p_sync.set_defaults(func=cmd_sync)

    # ui (PDM Explorer dashboard)
    p_ui = subparsers.add_parser(
        "ui",
        parents=[sub_parent_parser],
        help="Launch PDM Explorer visual dashboard (requires pdm-memory[ui])",
    )
    p_ui.add_argument("--host", type=str, default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    p_ui.add_argument("--port", type=int, default=8080, help="Bind port (default: 8080)")
    p_ui.add_argument(
        "--allow-remote",
        action="store_true",
        help="Allow binding on non-loopback hosts (unsafe; Explorer has no auth)",
    )
    p_ui.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not open the system browser automatically",
    )
    p_ui.set_defaults(func=cmd_ui)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
