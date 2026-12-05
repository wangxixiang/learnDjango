from django.core.management.base import BaseCommand, CommandError
import re
from django.db.models import Count
from hello.models import Warehouse, WarehouseCodeReservation

class Command(BaseCommand):
    help = "Read-only pre-deployment check for manually completed legacy warehouse data."
    REQUIRED = ("code", "warehouse_type", "country", "postal_code", "city", "street_address")
    def handle(self, *args, **options):
        rows=list(Warehouse.objects.order_by("pk"))
        issues=[]
        seen={}
        for warehouse in rows:
            missing=[name for name in self.REQUIRED if not getattr(warehouse,name)]
            if warehouse.code:
                normalized=warehouse.code.strip().upper()
                if not re.fullmatch(r"[A-Za-z0-9-]+",warehouse.code.strip()):
                    issues.append(f"warehouse id={warehouse.pk} has invalid code format {warehouse.code!r}")
                if normalized != warehouse.code.strip():
                    issues.append(f"warehouse id={warehouse.pk} code must be normalized to uppercase without surrounding spaces")
                if normalized in seen:
                    issues.append(f"duplicate code {normalized!r}: warehouse ids {seen[normalized]} and {warehouse.pk}")
                seen[normalized]=warehouse.pk
                if warehouse.warehouse_type not in {"OWNED","THIRD_PARTY","FBA","RETURNS"}:
                    issues.append(f"warehouse id={warehouse.pk} has invalid warehouse_type {warehouse.warehouse_type!r}")
                reservation=WarehouseCodeReservation.objects.filter(warehouse=warehouse,code__iexact=warehouse.code,is_current=True).exists()
                if not reservation:
                    issues.append(f"warehouse id={warehouse.pk} code={warehouse.code!r} has no code reservation")
            if missing:
                issues.append(f"warehouse id={warehouse.pk} name={warehouse.name!r} missing manually verified fields: {', '.join(missing)}")
        if issues:
            for issue in issues: self.stderr.write(issue)
            raise CommandError(f"{len(issues)} warehouse data issue(s); complete manual verification before production release.")
        self.stdout.write(self.style.SUCCESS(f"Validated {len(rows)} warehouse record(s); no missing required information."))
