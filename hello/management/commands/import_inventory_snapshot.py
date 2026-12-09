from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from hello.snapshot_import import SnapshotImportError, import_inventory_snapshot, read_snapshot_rows, parse_snapshot_filename


class Command(BaseCommand):
    help = "Import a Lingxing location inventory workbook as a historical snapshot."

    def add_arguments(self, parser):
        parser.add_argument("workbook", help="Path to the source .xlsx workbook")
        parser.add_argument("--source-system", default="LINGXING")
        parser.add_argument("--dry-run", action="store_true", help="Validate without database writes")

    def handle(self, *args, **options):
        path = Path(options["workbook"])
        try:
            if options["dry_run"]:
                if not path.is_file() or path.suffix.lower() != ".xlsx":
                    raise SnapshotImportError("Provide an existing .xlsx workbook.")
                snapshot_no, snapshot_at = parse_snapshot_filename(path.name)
                rows = read_snapshot_rows(path)
                self.stdout.write(self.style.WARNING("Dry run: no database changes made."))
                self.stdout.write(f"Snapshot: {snapshot_no}")
                self.stdout.write(f"Export time (UTC): {snapshot_at.isoformat()}")
                self.stdout.write(f"Rows validated: {len(rows)}")
                return
            snapshot, imported_count, already_imported = import_inventory_snapshot(
                path, source_system=options["source_system"]
            )
        except SnapshotImportError as error:
            raise CommandError(str(error)) from error

        if already_imported:
            self.stdout.write(self.style.WARNING(
                f"Already imported: snapshot {snapshot.snapshot_no} ({snapshot.rows.count()} rows)."
            ))
            return
        self.stdout.write(self.style.SUCCESS(
            f"Imported snapshot {snapshot.snapshot_no}: {imported_count} rows."
        ))
