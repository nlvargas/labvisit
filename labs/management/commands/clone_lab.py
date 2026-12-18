import json
import re
from datetime import time
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from catalog.models import Coverage, Exam, Price, SampleContainer
from labs.models import FONTS, RESERVED_SLUGS, Lab, OpeningHours

# Settings copied from the source lab besides its catalog: fees, booking rules and how Fonasa prices are built.
COPIED = [
    "visit_base_fee_clp", "visit_fee_per_km_clp", "max_visit_km", "booking_days_ahead", "min_notice_hours",
    "service_base_min", "service_per_tube_min", "service_container_min", "travel_speed_kmh", "detour_factor",
    "fonasa_level", "fonasa_bonus_from_price", "show_online_payment",
]
CATALOGS = Path(__file__).resolve().parents[3] / "catalog" / "demo_catalogs"
HOURS = re.compile(r"^(\d)(?:-(\d))?=(\d\d):(\d\d)-(\d\d):(\d\d)$")


class Command(BaseCommand):
    help = ("Creates or updates a lab as a copy of another one (catalog, prices, coverages, opening hours), "
            "with its own name, look and location. Used to give a prospect a demo with their branding.")

    def add_arguments(self, parser):
        parser.add_argument("slug")
        parser.add_argument("--name", required=True)
        parser.add_argument("--source", default="demo", help="Lab whose catalog and settings are copied.")
        parser.add_argument("--color", required=True)
        parser.add_argument("--font", default="system", choices=list(FONTS))
        parser.add_argument("--corners", default=Lab.Corners.ROUNDED, choices=Lab.Corners.values)
        parser.add_argument("--logo-static", default="")
        parser.add_argument("--lat", type=float, required=True)
        parser.add_argument("--lng", type=float, required=True)
        parser.add_argument("--phone", default="")
        parser.add_argument("--address", default="")
        parser.add_argument("--website", default="")
        parser.add_argument("--business", default=None, choices=Lab.Business.values,
                            help="Defaults to the source lab's.")
        parser.add_argument("--center", action="store_true",
                            help="Patients come to the center: no address, routes or visit fee.")
        parser.add_argument("--catalog", default="",
                            help="Services, prices and settings from catalog/demo_catalogs/<name>.json instead of "
                                 "the source lab's catalog.")
        parser.add_argument("--hours", nargs="+", default=[],
                            help="Opening hours instead of the source lab's, e.g. 0-4=09:00-19:00 5=09:00-14:00 "
                                 "(0 is Monday).")

    @transaction.atomic
    def handle(self, *args, slug, name, source, color, font, corners, logo_static, lat, lng, phone, address,
               website, business=None, center=False, catalog="", hours=(), **options):
        src = Lab.objects.filter(slug=source).first()
        if src is None:
            raise CommandError(f"No lab '{source}'")
        if slug == source:
            raise CommandError("The copy needs its own slug")
        if slug in RESERVED_SLUGS:
            raise CommandError(f"'{slug}' is reserved for the itinera.compile.cl site or the app")
        lab, created = Lab.objects.update_or_create(slug=slug, defaults={
            "name": name, "brand_color": color, "font": font, "corners": corners, "logo_static": logo_static,
            "latitude": lat, "longitude": lng, "phone": phone, "address_line": address, "website_url": website,
            "is_active": True, **{field: getattr(src, field) for field in COPIED},
            "business": business or src.business, "home_visits": src.home_visits and not center,
        })
        lab.opening_hours.all().delete()
        OpeningHours.objects.bulk_create(_parse_hours(lab, hours) if hours else
                                         (OpeningHours(lab=lab, weekday=h.weekday, opens=h.opens, closes=h.closes)
                                          for h in src.opening_hours.all()))
        if catalog:
            exams, coverages = _load_catalog(lab, catalog)
            self.stdout.write(self.style.SUCCESS(
                f"Lab '{slug}' {'created' if created else 'updated'} with catalog '{catalog}': {exams} services, "
                f"{coverages} coverages, {lab.opening_hours.count()} opening days. {lab.public_url}"))
            return
        coverages = {}
        for cov in Coverage.objects.filter(lab=src):
            coverages[cov.pk], _ = Coverage.objects.update_or_create(
                lab=lab, name=cov.name, defaults={"kind": cov.kind, "position": cov.position, "active": cov.active})
        containers = {}
        for box in SampleContainer.objects.filter(lab=src):
            fields = {f.name: getattr(box, f.name) for f in SampleContainer._meta.concrete_fields
                      if f.name not in ("id", "lab", "name")}
            containers[box.pk], _ = SampleContainer.objects.update_or_create(lab=lab, name=box.name, defaults=fields)
        exams = 0
        for exam in Exam.objects.filter(lab=src, active=True):
            copy, _ = Exam.objects.update_or_create(lab=lab, name=exam.name, defaults={
                "synonyms": exam.synonyms, "sample_type": exam.sample_type, "fasting_hours": exam.fasting_hours,
                "prep_text": exam.prep_text, "fonasa_code": exam.fonasa_code, "active": True,
                "container": containers.get(exam.container_id),
            })
            for price in Price.objects.filter(exam=exam):
                Price.objects.update_or_create(exam=copy, coverage=coverages[price.coverage_id],
                                               defaults={"amount_clp": price.amount_clp})
            exams += 1
        Exam.objects.filter(lab=lab).exclude(name__in=Exam.objects.filter(lab=src, active=True).values("name")).update(active=False)
        self.stdout.write(self.style.SUCCESS(
            f"Lab '{slug}' {'created' if created else 'updated'} from '{source}': {exams} exams, "
            f"{len(coverages)} coverages, {lab.opening_hours.count()} opening days. {lab.public_url}"))


def _parse_hours(lab, specs):
    blocks = []
    for spec in specs:
        match = HOURS.match(spec)
        if not match:
            raise CommandError(f"Bad hours '{spec}', expected like 0-4=09:00-19:00")
        first, last, oh, om, ch, cm = match.groups()
        for weekday in range(int(first), int(last or first) + 1):
            blocks.append(OpeningHours(lab=lab, weekday=weekday, opens=time(int(oh), int(om)),
                                       closes=time(int(ch), int(cm))))
    return blocks


def _load_catalog(lab, name):
    path = CATALOGS / f"{name}.json"
    if not path.exists():
        raise CommandError(f"No catalog {path}")
    data = json.loads(path.read_text())
    for field, value in data.get("settings", {}).items():
        setattr(lab, field, value)
    lab.save()
    coverages = {}
    for position, cov in enumerate(data["coverages"]):
        coverages[cov["name"]], _ = Coverage.objects.update_or_create(
            lab=lab, name=cov["name"], defaults={"kind": cov["kind"], "position": position, "active": True,
                                                 "hint": cov.get("hint", "")})
    Coverage.objects.filter(lab=lab).exclude(name__in=coverages).update(active=False)
    for item in data["services"]:
        exam, _ = Exam.objects.update_or_create(lab=lab, name=item["name"], defaults={
            "synonyms": "\n".join(item.get("synonyms", [])), "sample_type": item.get("sample_type", "other"),
            "fasting_hours": item.get("fasting_hours", 0), "prep_text": item.get("prep_text", ""),
            "fonasa_code": "", "container": None, "active": True, "duration_min": item.get("duration_min"),
            "category": item.get("category", ""), "description": item.get("description", ""),
        })
        for coverage, amount in item["prices"].items():
            Price.objects.update_or_create(exam=exam, coverage=coverages[coverage], defaults={"amount_clp": amount})
    Exam.objects.filter(lab=lab).exclude(name__in=[item["name"] for item in data["services"]]).update(active=False)
    return len(data["services"]), len(coverages)
